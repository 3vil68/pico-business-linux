//! SteamVR integration for the original PICO Business 1.2 TCP client.
use crate::vr::session::Haptic;
use crate::vr::{
    session::VrTrackingHub,
    steamvr_bridge::spawn_steamvr_driver_bridge,
    steamvr_install::{write_driver_config, write_headset_model},
};
use anyhow::{Result, ensure};
use std::net::Ipv4Addr;
use std::sync::Arc;
use tokio::{
    sync::{broadcast, watch},
    time::{Duration, timeout},
};

// Neo3 Business 1.2.10 quality levels 1..4. The first size is recommended
// to SteamVR. The second is the size of one encoded eye in the stream.
fn display_profile(render: Option<&str>, refresh: Option<&str>) -> Result<(u32, u32, u32)> {
    let (render, encoded) = match render.unwrap_or("1920") {
        "1664" => (1664, 1120),
        "1920" => (1920, 1280),
        "2160" => (2160, 1440),
        "2560" => (2560, 1696),
        _ => anyhow::bail!("PBS_RENDER_SIZE must be 1664, 1920, 2160 or 2560"),
    };
    let hz = match refresh.unwrap_or("72") {
        "72" => 72,
        "90" => 90,
        _ => anyhow::bail!("PBS_REFRESH must be 72 or 90"),
    };
    Ok((render, encoded, hz))
}

fn haptics(ev: &Haptic) -> Option<[u8; 23]> {
    let index = u32::from(!ev.left);
    if ![ev.duration, ev.frequency, ev.amplitude]
        .iter()
        .all(|v| v.is_finite())
    {
        return None;
    }
    let mut packet = [0u8; 23];
    packet[0..2].copy_from_slice(&[0x12, 0x14]);
    packet[2] = 1;
    packet[6..10].copy_from_slice(&index.to_le_bytes());
    packet[10..14].copy_from_slice(&ev.duration.clamp(0.0, 2.0).to_le_bytes());
    packet[14..18].copy_from_slice(&ev.frequency.clamp(0.0, 1000.0).to_le_bytes());
    packet[18..22].copy_from_slice(&ev.amplitude.clamp(0.0, 1.0).to_le_bytes());
    packet[22] = 0xee;
    Some(packet)
}

// A loopback test must never become an endpoint for the physical headset.
pub(crate) fn bind_ip(peer: Ipv4Addr) -> Ipv4Addr {
    if peer.is_loopback() {
        Ipv4Addr::LOCALHOST
    } else {
        Ipv4Addr::UNSPECIFIED
    }
}

pub async fn start(peer: Ipv4Addr, bitrate: u32, hevc: bool) -> Result<()> {
    ensure!(
        peer.is_private() || peer.is_loopback(),
        "Expected an approved local headset"
    );
    ensure!((8_000..=100_000).contains(&bitrate), "Invalid bitrate");
    let (render, encoded, hz) = display_profile(
        std::env::var("PBS_RENDER_SIZE").ok().as_deref(),
        std::env::var("PBS_REFRESH").ok().as_deref(),
    )?;
    let enable_haptics = std::env::var("PBS_HAPTICS").as_deref() != Ok("0");
    let mut term = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())?;
    if let Some(value) = std::env::var_os("PBS_PARENT_PID") {
        let parent = value.to_string_lossy().parse::<libc::pid_t>()?;
        ensure!(parent > 0, "Invalid PBS_PARENT_PID");
        // Use the normal shutdown path if business1.py dies unexpectedly.
        // Check after arming since Linux cannot signal an earlier parent exit.
        if unsafe { libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGTERM, 0, 0, 0) } != 0 {
            return Err(std::io::Error::last_os_error().into());
        }
        ensure!(
            unsafe { libc::getppid() } == parent,
            "Business launcher is gone"
        );
    }
    println!(
        "PBS_LEGACY PROFILE render={render} encoded={encoded} hz={hz} haptics={enable_haptics}"
    );
    let hub = VrTrackingHub::new(render, hz, bitrate);
    write_headset_model("PICO Neo 3")?;
    write_driver_config(render, hz)?;
    let (stop, rx) = watch::channel(false);
    let (haptic_tx, mut feedback) = broadcast::channel(64);
    let (driver, mut linked) = watch::channel(false);
    spawn_steamvr_driver_bridge(Arc::clone(&hub), haptic_tx, driver, rx.clone());
    let sock = tokio::net::UdpSocket::bind((bind_ip(peer), 0)).await?;
    let mut transport = tokio::spawn(crate::legacy::run(
        hub.clone(),
        peer,
        encoded,
        bitrate,
        hevc,
        rx.clone(),
    ));
    let mut audio = tokio::spawn(crate::legacy_audio::run(peer, rx.clone()));
    let mut audio_up = true;
    crate::business::launch_once();
    let result = loop {
        tokio::select! {
            _=term.recv()=>break Ok(()),
            _=tokio::signal::ctrl_c()=>break Ok(()),
            done=&mut transport=>break done?,
            aud=&mut audio, if audio_up => {
                audio_up=false;
                if let Err(e)=aud? {tracing::warn!("Business audio: {e}");}
            },
            state=linked.changed()=>{
                if state.is_err(){break Err(anyhow::anyhow!("OpenVR bridge closed"))}
                let available=*linked.borrow_and_update();
                println!("PBS_LEGACY DRIVER {}", available as u8);
                let _=sock.send_to(&[0x12,0x18,available as u8,0xee],(peer,29722)).await;
            },
            msg=feedback.recv(), if enable_haptics => match msg {
                Ok(ev)=>if let Some(packet)=haptics(&ev) {
                   let _=sock.send_to(&packet,(peer,29722)).await;
                },
                Err(broadcast::error::RecvError::Lagged(_))=>{},
                Err(_)=>break Err(anyhow::anyhow!("SteamVR feedback closed")),
            }
        }
    };
    let _ = stop.send(true);
    hub.reset_tracking_inputs();
    if !transport.is_finished()
        && timeout(Duration::from_secs(2), &mut transport)
            .await
            .is_err()
    {
        transport.abort();
    }
    if audio_up
        && !audio.is_finished()
        && timeout(Duration::from_millis(500), &mut audio)
            .await
            .is_err()
    {
        audio.abort();
    }
    result
}

#[test]
fn legacy_loopback_isolation() {
    assert_eq!(bind_ip(Ipv4Addr::LOCALHOST), Ipv4Addr::LOCALHOST);
    assert_eq!(bind_ip(Ipv4Addr::new(127, 0, 0, 2)), Ipv4Addr::LOCALHOST);
    assert_eq!(bind_ip(Ipv4Addr::new(10, 0, 0, 2)), Ipv4Addr::UNSPECIFIED);
}

#[test]
fn legacy_neo3_profiles() {
    assert_eq!(display_profile(None, None).unwrap(), (1920, 1280, 72));
    for (render, encoded) in [(1664, 1120), (1920, 1280), (2160, 1440), (2560, 1696)] {
        for hz in [72, 90] {
            let profile = display_profile(Some(&render.to_string()), Some(&hz.to_string()));
            assert_eq!(profile.unwrap(), (render, encoded, hz));
        }
    }
    assert!(display_profile(Some("1600"), None).is_err());
    assert!(display_profile(None, Some("120")).is_err());
}

#[test]
fn legacy_haptic_packet() {
    let mut ev = Haptic {
        left: false,
        amplitude: 0.6,
        duration: 0.03,
        frequency: 120.0,
    };
    let msg = haptics(&ev).unwrap();
    assert_eq!(&msg[..2], &[0x12, 0x14]);
    assert_eq!(msg[6], 1);
    assert_eq!(&msg[10..14], &0.03f32.to_le_bytes());
    assert_eq!(&msg[18..22], &0.6f32.to_le_bytes());
    assert_eq!(msg[22], 0xee);
    ev.frequency = f32::NAN;
    assert!(haptics(&ev).is_none());
}

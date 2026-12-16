//! PICO Business 1.2 full-duplex audio over the headset's TCP connection.
//! The optional microphone exists only while the connection is open.

const AUDIO_SAMPLE_RATE: u32 = 48_000;
const AUDIO_FRAME_BYTES: usize = 1920; // 10 ms of stereo signed 16-bit PCM
use anyhow::{Context, Result, bail, ensure};
use std::{net::Ipv4Addr, process::Stdio, time::Duration};
use tokio::{
    io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt},
    net::{TcpListener, TcpStream},
    process::Command,
    sync::watch,
    time::timeout,
};
use tracing::{info, warn};

const PORT: u16 = 29714;
const HEADER_BYTES: usize = 9;
// PICO Business 1.2.10 sends 240 frames of stereo S16LE every 5 ms.
const MIC_BYTES: usize = 960;
const MIC_HEADER: [u8; HEADER_BYTES] = [0x13, 0xc0, 3, 0, 0, 0x80, 0xbb, 0, 0];
// No policy-driven links, even when PipeWire has no other sources.
// Always consume stdin so opening an app later cannot replay old speech.
const MIC_PROPERTIES: &str = concat!(
    "media.class=Audio/Source node.name=pico_neo3_mic node.description=\"PICO Neo3 Mic\" ",
    "node.virtual=true node.autoconnect=false node.dont-reconnect=true priority.session=1 ",
    "node.always-process=true adapter.auto-port-config = { mode=dsp monitor=false position=preserve }"
);

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct AudioOptions {
    mic: bool,
    volume: u8,
}

impl AudioOptions {
    fn parse(mic: Option<&str>, volume: Option<&str>) -> Self {
        Self {
            mic: mic == Some("1"),
            volume: volume
                .and_then(|v| v.parse::<i32>().ok())
                .unwrap_or(100)
                .clamp(0, 100) as u8,
        }
    }
}

pub async fn run(peer: Ipv4Addr, mut stop: watch::Receiver<bool>) -> Result<()> {
    let options = AudioOptions::parse(
        std::env::var("PBS_MIC").ok().as_deref(),
        std::env::var("PBS_VOLUME").ok().as_deref(),
    );
    // Dropping serve closes the listener and current socket and kills both children,
    // including while it waits on a suspended PipeWire sink.
    tokio::select! {
        biased;
        _ = stop.wait_for(|done| *done) => Ok(()),
        result = serve(peer, options) => result,
    }
}

async fn serve(peer: Ipv4Addr, options: AudioOptions) -> Result<()> {
    let listener = TcpListener::bind((crate::legacy_host::bind_ip(peer), PORT))
        .await
        .context("bind PICO Business 1.2 audio TCP 29714")?;
    info!(%peer, port = PORT, "waiting for PICO Business 1.2 playback connection");
    loop {
        let (socket, addr) = listener.accept().await?;
        if addr.ip() != peer {
            continue;
        }
        if let Err(e) = stream(socket, options).await {
            warn!(%peer, "PICO Business 1.2 audio interrupted: {e:#}");
        }
    }
}

async fn stream(mut socket: TcpStream, options: AudioOptions) -> Result<()> {
    socket.set_nodelay(true)?;
    // Bound the amount of old audio queued during brief Wi-Fi stalls.
    socket2::SockRef::from(&socket).set_send_buffer_size(AUDIO_FRAME_BYTES * 8)?;
    let mut child = Command::new("pw-cat")
        .args([
            "--record",
            "--raw",
            "--format=s16",
            "--rate=48000",
            "--channels=2",
            "--latency=10ms",
            "-P",
            "stream.capture.sink=true",
            "-",
        ])
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .kill_on_drop(true)
        .spawn()
        .context("start pw-cat on the default output monitor")?;
    let stdout = child.stdout.take().context("missing pw-cat stdout")?;
    let (input, output) = socket.split();
    info!(
        volume = options.volume,
        microphone = options.mic,
        "PICO Business 1.2 audio connected"
    );
    tokio::select! {
        result = receive_pcm(input, options.mic) => result,
        result = send_pcm(stdout, output, options.volume) => result,
    }
}

async fn receive_pcm(mut input: impl AsyncRead + Unpin, mic: bool) -> Result<()> {
    if mic {
        match expose_mic(&mut input).await {
            Ok(()) => return Ok(()),
            Err(e) => warn!("PICO Neo3 Mic unavailable, dropping reverse audio: {e:#}"),
        }
    }
    // Drain even unsolicited data and notice a disconnect during PC silence.
    // If the virtual source fails, never retry as a regular playback stream.
    tokio::io::copy(&mut input, &mut tokio::io::sink()).await?;
    Ok(())
}

async fn expose_mic(input: &mut (impl AsyncRead + Unpin)) -> Result<()> {
    // --playback means that pw-cat reads PCM from stdin. --target=0 disables
    // automatic linking. The node only exposes two capture ports to apps.
    let mut child = Command::new("pw-cat")
        .args([
            "--playback",
            "--target=0",
            "--raw",
            "--format=s16",
            "--rate=48000",
            "--channels=2",
            "--latency=10ms",
            "-P",
            MIC_PROPERTIES,
            "-",
        ])
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .kill_on_drop(true)
        .spawn()
        .context("start PipeWire virtual microphone")?;
    let stdin = child
        .stdin
        .take()
        .context("missing pw-cat microphone stdin")?;
    tokio::select! {
        result = forward_mic(input, stdin) => result,
        status = child.wait() => bail!("PipeWire virtual microphone exited: {}", status?),
    }
}

async fn forward_mic(
    mut input: impl AsyncRead + Unpin,
    mut mic: impl AsyncWrite + Unpin,
) -> Result<()> {
    let mut header = [0; HEADER_BYTES];
    let mut pcm = [0; MIC_BYTES];
    loop {
        if input.read(&mut header[..1]).await? == 0 {
            return Ok(());
        }
        input.read_exact(&mut header[1..]).await?;
        ensure!(
            header == MIC_HEADER,
            "unexpected PICO microphone packet format"
        );
        input.read_exact(&mut pcm).await?;
        timeout(Duration::from_millis(250), mic.write_all(&pcm))
            .await
            .context("PipeWire microphone stalled")??;
    }
}

fn scale_stereo(pcm: &mut [u8], volume: u8) {
    match volume {
        100 => return,
        0 => return pcm.fill(0),
        _ => {}
    }
    for pair in pcm.chunks_exact_mut(2) {
        let value = i32::from(i16::from_le_bytes([pair[0], pair[1]]));
        let scaled = (value * i32::from(volume) / 100) as i16;
        pair.copy_from_slice(&scaled.to_le_bytes());
    }
}

async fn send_pcm(
    mut pcm: impl AsyncRead + Unpin,
    mut tx: impl AsyncWrite + Unpin,
    volume: u8,
) -> Result<()> {
    // driver_pico sends a packed type, PCM byte count and sample rate,
    // followed by interleaved stereo PCM16LE. One block is 10 ms.
    let mut frame = [0u8; HEADER_BYTES + AUDIO_FRAME_BYTES];
    frame[0] = 0x12;
    frame[1..5].copy_from_slice(&(AUDIO_FRAME_BYTES as u32).to_le_bytes());
    frame[5..9].copy_from_slice(&AUDIO_SAMPLE_RATE.to_le_bytes());
    loop {
        pcm.read_exact(&mut frame[HEADER_BYTES..])
            .await
            .context("pw-cat output ended")?;
        scale_stereo(&mut frame[HEADER_BYTES..], volume);
        // Never skip the rest of a partially written TCP frame. On timeout
        // close the entire connection and await a fresh headset connection.
        timeout(Duration::from_millis(500), tx.write_all(&frame))
            .await
            .context("PICO audio socket stalled")??;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn microphone_requires_explicit_opt_in_and_volume_is_bounded() {
        assert_eq!(
            AudioOptions::parse(None, None),
            AudioOptions {
                mic: false,
                volume: 100
            }
        );
        assert_eq!(
            AudioOptions::parse(Some("1"), Some("35")),
            AudioOptions {
                mic: true,
                volume: 35
            }
        );
        for mic in ["", "0", "true", "01", " 1"] {
            assert!(!AudioOptions::parse(Some(mic), None).mic);
        }
        assert_eq!(AudioOptions::parse(None, Some("-2")).volume, 0);
        assert_eq!(AudioOptions::parse(None, Some("101")).volume, 100);
        assert_eq!(AudioOptions::parse(None, Some("invalid")).volume, 100);
    }

    #[tokio::test]
    async fn microphone_off_drains_the_entire_reverse_stream() {
        let data = [0x13; 20_000];
        let mut input = data.as_slice();
        receive_pcm(&mut input, false).await.unwrap();
        assert!(input.is_empty());
    }

    #[tokio::test]
    async fn microphone_preserves_pcm_across_fragmented_tcp_frames() {
        let header = [0x13, 0xc0, 3, 0, 0, 0x80, 0xbb, 0, 0];
        let pcm: Vec<u8> = (0..1920).map(|i| (i * 3) as u8).collect();
        let (mut writer, reader) = tokio::io::duplex(7);
        let mut output = Vec::new();
        let write = async {
            for block in pcm.chunks_exact(960) {
                writer.write_all(&header).await.unwrap();
                writer.write_all(block).await.unwrap();
            }
            writer.shutdown().await.unwrap();
        };
        let (_, result) = tokio::join!(write, forward_mic(reader, &mut output));
        result.unwrap();
        assert_eq!(output, pcm);
    }

    #[tokio::test]
    async fn microphone_rejects_bad_type_size_rate_and_partial_frames() {
        let mut frame = MIC_HEADER.to_vec();
        frame.resize(HEADER_BYTES + MIC_BYTES, 0x7f);
        for idx in [0, 1, 4, 5, 8] {
            let mut damaged = frame.clone();
            damaged[idx] ^= 1;
            let mut out = Vec::new();
            assert!(forward_mic(damaged.as_slice(), &mut out).await.is_err());
            assert!(out.is_empty());
        }
        for n in [1, HEADER_BYTES - 1, HEADER_BYTES, frame.len() - 1] {
            let mut out = Vec::new();
            assert!(forward_mic(&frame[..n], &mut out).await.is_err());
            assert!(out.is_empty());
        }
    }

    #[tokio::test]
    async fn playback_volume_scales_both_channels_without_changing_the_header() {
        let stereo = [0, 0x80, 0xff, 0x7f];
        let pcm = stereo.repeat(480);
        for (volume, expected) in [(0, [0; 4]), (50, [0, 0xc0, 0xff, 0x3f]), (100, stereo)] {
            let mut wire = Vec::new();
            send_pcm(pcm.as_slice(), &mut wire, volume)
                .await
                .unwrap_err();
            assert_eq!(&wire[..9], &[0x12, 0x80, 7, 0, 0, 0x80, 0xbb, 0, 0]);
            assert_eq!(&wire[9..], expected.repeat(480));
        }
    }

    #[tokio::test]
    async fn legacy_audio_packs_only_complete_pcm_blocks() {
        let pcm: Vec<u8> = (0..(2 * 1920 + 1)).map(|i| i as u8).collect();
        let mut wire = Vec::<u8>::new();
        let err = send_pcm(pcm.as_slice(), &mut wire, 100).await.unwrap_err();
        assert_eq!(
            err.downcast_ref::<std::io::Error>().unwrap().kind(),
            std::io::ErrorKind::UnexpectedEof
        );
        assert_eq!(wire.len(), 2 * 1929);
        for (i, frame) in wire.chunks_exact(1929).enumerate() {
            assert_eq!(&frame[..9], &[0x12, 0x80, 7, 0, 0, 0x80, 0xbb, 0, 0]);
            assert_eq!(&frame[9..], &pcm[i * 1920..(i + 1) * 1920]);
        }
    }
}

//! Native Business Streaming 1.2 TCP media transport.
//!
//! The launcher negotiates the headset and starts OpenVR. This module accepts
//! only that peer's sensor connection and sends the direct-mode driver's images
//! to the receiver. No discovery, UDP broadcast, or synthetic frame source.
mod sensor;
mod video;

use anyhow::{Context, Result, ensure};
use bytes::Bytes;
use std::net::{IpAddr, Ipv4Addr};
use std::sync::{
    Arc,
    atomic::{AtomicBool, AtomicU64, Ordering},
};
use std::time::{Duration, Instant};
use tokio::io::AsyncWriteExt;
use tokio::net::{TcpListener, TcpStream};
use tokio::sync::{Notify, mpsc, watch};
use tokio::time::{sleep, timeout};

use crate::media::encoder::{Codec, VideoEncoderConfig, spawn_ordered_frame_encoder};
use crate::vr::session::VrTrackingHub;
use crate::vr::steamvr_bridge::SteamVrShmReader;
use video::{Frame, Layout, pack_sbs, packetize};

const PRIMARY: u16 = 29702;
const SECONDARY: u16 = 29704;
fn refresh(value: Option<&str>) -> Result<u32> {
    match value {
        None | Some("72") => Ok(72),
        Some("90") => Ok(90),
        Some(value) => anyhow::bail!("invalid PBS_REFRESH {value}, expected 72 or 90"),
    }
}

#[derive(Clone, Copy)]
struct Config {
    peer: Ipv4Addr,
    size: u32,
    bitrate_kbps: u32,
    hevc: bool,
    layout: Layout,
    fps: u32,
}

pub async fn run(
    hub: Arc<VrTrackingHub>,
    peer: Ipv4Addr,
    size: u32,
    bitrate_kbps: u32,
    hevc: bool,
    mut stop: watch::Receiver<bool>,
) -> Result<()> {
    ensure!(
        !peer.is_unspecified() && !peer.is_multicast() && !peer.is_broadcast(),
        "invalid headset IPv4 address"
    );
    ensure!(
        (320..=4096).contains(&size) && size % 2 == 0,
        "invalid encoded eye dimension {size}"
    );
    ensure!(
        (1000..=500_000).contains(&bitrate_kbps),
        "invalid bitrate {bitrate_kbps} kbps"
    );
    if *stop.borrow() {
        return Ok(());
    }
    let cfg = Config {
        peer,
        size,
        bitrate_kbps,
        hevc,
        layout: Layout::configured()?,
        fps: refresh(std::env::var("PBS_REFRESH").ok().as_deref())?,
    };
    // On a direct retry PICO is still inside its native streaming activity.
    // The local launcher has already checked the first tracking packet. Clone
    // stdin to own the socket in Tokio, then replace the original on fd 0
    // so EOF and a subsequent connection are handled exactly like accept().
    let resumed = if std::env::var("PBS_RESUME_TRACKING").as_deref() == Ok("1") {
        use std::os::fd::AsFd;
        let incoming = std::net::TcpStream::from(std::io::stdin().as_fd().try_clone_to_owned()?);
        ensure!(
            incoming.peer_addr()?.ip() == IpAddr::V4(peer)
                && incoming.local_addr()?.port() == sensor::PORT,
            "wrong tracking connection"
        );
        incoming.set_nonblocking(true)?;
        let closed_stdin = std::fs::File::open("/dev/null")?;
        use std::os::fd::AsRawFd;
        // SAFETY: Repoint our own unused standard input, retaining the cloned
        // descriptor above. This path is exclusive to the dedicated WLAN host.
        if unsafe { libc::dup2(closed_stdin.as_raw_fd(), libc::STDIN_FILENO) } < 0 {
            return Err(std::io::Error::last_os_error().into());
        }
        Some(TcpStream::from_std(incoming)?)
    } else {
        None
    };
    let listener = TcpListener::bind((crate::legacy_host::bind_ip(peer), sensor::PORT))
        .await
        .context("bind TCP tracking port 29724")?;
    println!(
        "PBS_LEGACY READY peer={peer} sensor={} size={size} layout={:?} fps={}",
        sensor::PORT,
        cfg.layout,
        cfg.fps
    );
    let result = tokio::select! {
        _=stop.wait_for(|v|*v)=>Ok(()),
        result=connections(listener,hub.clone(),cfg,resumed)=>result,
    };
    hub.reset_tracking_inputs();
    println!("PBS_LEGACY STOPPED");
    result
}

async fn connections(
    listener: TcpListener,
    hub: Arc<VrTrackingHub>,
    cfg: Config,
    mut resumed: Option<TcpStream>,
) -> Result<()> {
    let confirm = std::env::var("PBS_CONFIRM").as_deref() == Ok("1");
    loop {
        let (mut socket, address) = if let Some(incoming) = resumed.take() {
            let addr = incoming.peer_addr()?;
            (incoming, addr)
        } else {
            listener.accept().await.context("accept tracking socket")?
        };
        if address.ip() != IpAddr::V4(cfg.peer) {
            continue;
        }
        socket.set_nodelay(true)?;
        println!("PBS_LEGACY SENSOR_CONNECTED peer={}", cfg.peer);
        let ready = Notify::new();
        let idr = Notify::new();
        // Keep accepting tracking at the headset's rate, including while video
        // is connecting or waiting for the encoder and the SteamVR compositor.
        let result = tokio::select! {
            result=track(&mut socket,&hub,&ready,&idr)=>result,
            result=stream(hub.clone(),cfg,&ready,&idr)=>result,
        };
        hub.reset_tracking_inputs();
        if let Err(e) = result {
            println!("PBS_LEGACY DISCONNECTED reason={e:#}");
        }
        // A PC approval covers one active tracking session. Drop the
        // listener before a second connection can reuse that approval.
        // Initial probes with no valid tracking sample may still retry.
        if confirm && hub.snapshot().hmd.active {
            return Ok(());
        }
    }
}

// Non-consuming shortcut. All input is still forwarded to SteamVR.
// Never count time without recent controller samples toward a hold.
#[derive(Default)]
struct DashboardHold {
    press: Option<Instant>,
    last: Option<Instant>,
    fired: bool,
}
impl DashboardHold {
    fn update(&mut self, down: bool, now: Instant) -> bool {
        if !down {
            *self = Self::default();
            return false;
        }
        if self.fired {
            return false;
        }
        if self
            .last
            .is_none_or(|old| now.duration_since(old) > Duration::from_millis(220))
        {
            self.press = Some(now);
        }
        self.last = Some(now);
        if self
            .press
            .is_some_and(|t| now.duration_since(t) >= Duration::from_secs(2))
        {
            self.fired = true;
            return true;
        }
        false
    }
}

async fn track(
    socket: &mut TcpStream,
    hub: &VrTrackingHub,
    ready: &Notify,
    idr: &Notify,
) -> Result<()> {
    socket.write_all(&sensor::HELLO).await?;
    let mut ipd = hub.snapshot().ipd;
    let mut first = true;
    let mut valid_at = Instant::now();
    let mut last_idr: Option<Instant> = None;
    let mut feedback = Vec::with_capacity(512);
    let mut shortcut = DashboardHold::default();
    let mut report_at = Instant::now();
    loop {
        let sample = timeout(Duration::from_secs(8), sensor::receive(socket))
            .await
            .context("tracking timeout")??;
        if shortcut.update(sample.both_sticks(), Instant::now()) {
            println!("PBS_LEGACY DASHBOARD");
        }
        if let Some(ms) = sample.transport_ms
            && feedback.len() < 1024
        {
            feedback.push(ms);
        }
        if report_at.elapsed() >= Duration::from_secs(5) {
            if !feedback.is_empty() {
                feedback.sort_unstable();
                println!(
                    "PBS_LEGACY FEEDBACK median_ms={} p95_ms={}",
                    feedback[feedback.len() / 2],
                    feedback[feedback.len() * 95 / 100]
                );
                feedback.clear();
            }
            report_at = Instant::now();
        }
        if sample.publish(hub, &mut ipd) {
            valid_at = Instant::now();
            if first {
                println!("PBS_LEGACY TRACKING");
                ready.notify_one();
                first = false;
            } else if sample.requests_idr()
                && last_idr.is_none_or(|t| t.elapsed() >= Duration::from_millis(500))
            {
                last_idr = Some(Instant::now());
                idr.notify_one();
            }
        } else {
            ensure!(
                valid_at.elapsed() < Duration::from_secs(8),
                "no valid HMD pose"
            );
        }
    }
}

async fn connect(peer: Ipv4Addr, port: u16) -> Result<TcpStream> {
    let mut attempt = 0;
    loop {
        let result = timeout(Duration::from_secs(2), TcpStream::connect((peer, port))).await;
        if let Ok(Ok(stream)) = result {
            stream.set_nodelay(true)?;
            // Prevent the OS from buffering seconds of stale frames on a busy WLAN.
            socket2::SockRef::from(&stream).set_send_buffer_size(96 * 1024)?;
            println!("PBS_LEGACY VIDEO_CONNECTED port={port}");
            return Ok(stream);
        }
        attempt += 1;
        if attempt == 1 || attempt % 20 == 0 {
            println!("PBS_LEGACY VIDEO_WAIT port={port}");
        }
        sleep(Duration::from_millis(250)).await;
    }
}

async fn stream(hub: Arc<VrTrackingHub>, cfg: Config, ready: &Notify, idr: &Notify) -> Result<()> {
    let mut cfg = cfg;
    let mut index = if cfg.layout == Layout::Alternate {
        2u64
    } else {
        1u64
    };
    let mut started = false;
    let mut budget = Budget::new(cfg.bitrate_kbps, cfg.fps);
    loop {
        let mut primary = connect(cfg.peer, PRIMARY).await?;
        let mut secondary = if cfg.layout == Layout::Alternate {
            match timeout(Duration::from_millis(1250), connect(cfg.peer, SECONDARY)).await {
                Ok(s) => Some(s?),
                Err(_) => {
                    cfg.layout = Layout::Sbs;
                    println!("PBS_LEGACY SINGLE_CHANNEL");
                    None
                }
            }
        } else if cfg.layout == Layout::Dual {
            Some(connect(cfg.peer, SECONDARY).await?)
        } else {
            None
        };
        if !started {
            ready.notified().await;
            // A running compositor can still have submitted frames from a
            // previous connection. Give its pose history time to refresh.
            sleep(Duration::from_millis(80)).await;
            started = true;
        }
        let mut bootstrap = true;
        loop {
            let reader = SteamVrShmReader::open_or_create().context("open SteamVR stereo SHM")?;
            // Restart the encoder(s) together at an access unit boundary. Keep
            // the TCP sockets and the HMD's frame index across an IDR request.
            if let Err(e) = send_video(
                hub.clone(),
                cfg,
                reader,
                &mut primary,
                secondary.as_mut(),
                &mut index,
                idr,
                &mut bootstrap,
                &mut budget,
            )
            .await
            {
                budget.reduce(true);
                println!("PBS_LEGACY VIDEO_RETRY reason={e:#}");
                break;
            }
        }
        // A new connection gets a fresh sequence of codec parameter sets and
        // an IDR. Never resume mid-GOP after a partial TCP write.
        sleep(Duration::from_millis(400)).await;
    }
}

type Raw = mpsc::Sender<(Vec<u8>, Frame)>;
type Encoded = mpsc::Receiver<(Bytes, Option<Frame>)>;

fn encoder(cfg: Config, rate: u32, stop: watch::Receiver<bool>) -> (Raw, Encoded) {
    let (tx, rx) = mpsc::channel(1);
    let (out, encoded) = mpsc::channel(2);
    let fps = cfg.fps
        / if cfg.layout == Layout::Alternate {
            2
        } else {
            1
        };
    let settings = VideoEncoderConfig {
        width: if cfg.layout.packed() {
            2 * cfg.size
        } else {
            cfg.size
        },
        height: cfg.size,
        codec: if cfg.hevc { Codec::Hevc } else { Codec::H264 },
        fps,
        bitrate_kbps: rate,
    };
    spawn_ordered_frame_encoder(settings, rx, out, stop);
    (tx, encoded)
}

// Count complete stereo pictures between SHM and the TCP writer. Backpressure
// must reach capture *before* copying the frame: encoded pictures cannot be
// discarded without invalidating the rest of the GOP.
struct Flight {
    start: u64,
    lanes: u64,
    submitted: AtomicU64,
    retired: AtomicU64,
    holding: AtomicBool,
    raw_blocked: AtomicBool,
    peak: AtomicU64,
    skipped: AtomicU64,
    stale: AtomicU64,
}

impl Flight {
    fn new(start: u64, alternate: bool) -> Self {
        Self {
            start,
            lanes: if alternate { 2 } else { 1 },
            submitted: AtomicU64::new(start),
            retired: AtomicU64::new(start),
            holding: AtomicBool::new(false),
            raw_blocked: AtomicBool::new(false),
            peak: AtomicU64::new(0),
            skipped: AtomicU64::new(0),
            stale: AtomicU64::new(0),
        }
    }

    fn queued(&self) -> u64 {
        self.submitted
            .load(Ordering::Acquire)
            .saturating_sub(self.retired.load(Ordering::Acquire))
    }

    fn can_capture(&self, startup: Duration) -> bool {
        if self.holding.load(Ordering::Acquire) {
            return false;
        }
        // A sized encoder needs only one input to produce its first IDR.
        // On older FFmpeg, allow more input for Annex-B lookahead and for
        // frames consumed by a failed hardware/software backend transition.
        let per_lane = if self.retired.load(Ordering::Acquire) != self.start {
            2
        } else {
            1 + (startup.as_millis() / 120).min(5) as u64
        };
        self.queued() < self.lanes * per_lane
    }

    fn submit(&self, index: u64) {
        self.submitted.store(index + 1, Ordering::Release);
        self.peak.fetch_max(self.queued(), Ordering::Relaxed);
    }

    fn awaiting_encoder(&self) -> bool {
        let queued = self.queued();
        // One frame per lane can be held by the fallback Annex-B splitter
        // indefinitely while the compositor is paused. This is not a hang.
        queued >= 2 * self.lanes || (queued > 0 && self.raw_blocked.load(Ordering::Acquire))
    }
}

fn missed_frames(prev: u64, seq: u64) -> u64 {
    // Committed seqlock values are even. A writer reset can lower the count.
    (seq.saturating_sub(prev) / 2).saturating_sub(1)
}

fn capture(
    mut reader: SteamVrShmReader,
    hub: Arc<VrTrackingHub>,
    size: usize,
    left: Raw,
    right: Option<Raw>,
    alternate: bool,
    mut index: u64,
    bootstrap: bool,
    flight: Arc<Flight>,
    stop: watch::Receiver<bool>,
) {
    // SHM carries only the most recent committed stereo frame. Reserve the
    // complete pair before copying, so a busy encoder cannot build a raw queue.
    let mut report = Instant::now();
    let mut captured = 0u32;
    let mut first_input = None;
    let mut last_sequence = None;
    // At the first SHM sequence after a reattach, SteamVR can still have
    // old layers in flight with a new pose timestamp. Drain two submissions
    // before assigning a picture number. Keep both encoder lanes aligned.
    let mut discard = if bootstrap { 2 } else { 0 };
    // A compositor left running across reconnects can still publish frames
    // for the previous client until the tracking bridge has reattached.
    let first_ts = hub.snapshot().hmd.timestamp_ns;
    while !*stop.borrow() && stop.has_changed().is_ok() && !left.is_closed() {
        if let Some(tx) = right.as_ref()
            && tx.is_closed()
        {
            break;
        }
        if report.elapsed() >= Duration::from_secs(5) {
            println!(
                "PBS_LEGACY CAPTURE frames={captured} elapsed_ms={} queued={} skipped={} stale={}",
                report.elapsed().as_millis(),
                flight.queued(),
                flight.skipped.load(Ordering::Relaxed),
                flight.stale.load(Ordering::Relaxed)
            );
            report = Instant::now();
            captured = 0;
        }
        let startup = first_input
            .as_ref()
            .map(Instant::elapsed)
            .unwrap_or_default();
        if !flight.can_capture(startup) {
            std::thread::sleep(Duration::from_micros(700));
            continue;
        }
        // Alternating mode consumes one complete stereo image per encoder
        // turn. Never enqueue a half image or a dependent frame on both.
        let (first, second) = match right.as_ref() {
            Some(r) if alternate && index & 1 != 0 => (r, None),
            _ if alternate => (&left, None),
            r => (&left, r),
        };
        let permits = first.try_reserve().ok().and_then(|lp| {
            second
                .map(|tx| tx.try_reserve())
                .transpose()
                .ok()
                .map(|rp| (lp, rp))
        });
        flight
            .raw_blocked
            .store(permits.is_none(), Ordering::Release);
        if let Some((lp, rp)) = permits
            && let Some((l, r, _, pose)) = reader.read_stereo_rgba(size, size, second.is_none())
        {
            let seq = reader.last_sequence();
            if flight.retired.load(Ordering::Acquire) > flight.start
                && let Some(previous) = last_sequence.replace(seq)
            {
                flight
                    .skipped
                    .fetch_add(missed_frames(previous, seq), Ordering::Relaxed);
            }
            let state = hub.snapshot();
            let Some(pose) =
                pose.filter(|p| (first_ts..=state.hmd.timestamp_ns).contains(&p.timestamp_ns))
            else {
                flight.stale.fetch_add(1, Ordering::Relaxed);
                continue;
            };
            if discard > 0 {
                discard -= 1;
                continue;
            }
            let meta = Frame {
                index,
                pose,
                captured: Instant::now(),
            };
            first_input.get_or_insert(meta.captured);
            flight.submit(index);
            if let Some(rp) = rp {
                lp.send((l, meta));
                rp.send((r, meta));
            } else if r.is_empty() {
                lp.send((l, meta));
            } else {
                lp.send((pack_sbs(l, r, size), meta));
            }
            index = index.wrapping_add(1).max(1);
            captured += 1;
        }
        std::thread::sleep(Duration::from_micros(700));
    }
}

// A missing output while raw frames are waiting is recoverable: the caller
// can restart both encoders on an AU boundary, retaining sockets and index.
// A paused compositor by itself must never cause a restart.
async fn next_frame(rx: &mut Encoded, flight: &Flight) -> Result<Option<(Bytes, Frame)>> {
    let mut waiting = false;
    loop {
        if let Ok(frame) = timeout(Duration::from_millis(600), rx.recv()).await {
            let (au, meta) = frame.context("FFmpeg encoder ended")?;
            return Ok(Some((
                au,
                meta.context("missing render pose at encoder output")?,
            )));
        }
        let backed_up = flight.awaiting_encoder();
        if waiting && backed_up {
            println!(
                "PBS_LEGACY IDR reason=encoder_stall queued={}",
                flight.queued()
            );
            return Ok(None);
        }
        waiting = backed_up;
    }
}

async fn send_video(
    hub: Arc<VrTrackingHub>,
    cfg: Config,
    reader: SteamVrShmReader,
    a: &mut TcpStream,
    mut b: Option<&mut TcpStream>,
    next_index: &mut u64,
    idr: &Notify,
    bootstrap: &mut bool,
    budget: &mut Budget,
) -> Result<()> {
    // When this future is cancelled, dropping the only sender stops both
    // FFmpeg tasks and the SHM reader. The children also use kill_on_drop.
    let (_stop, stopping) = watch::channel(false);
    let packed = cfg.layout.packed();
    let alternate = cfg.layout == Layout::Alternate;
    let single = cfg.layout == Layout::Sbs;
    let mut cfg = cfg;
    cfg.bitrate_kbps = budget.current;
    println!("PBS_LEGACY RATE kbps={}", budget.current);
    let prime = *bootstrap && packed;
    let flight = Arc::new(Flight::new(*next_index, alternate));
    let gated = flight.clone();
    let rate = if single {
        cfg.bitrate_kbps
    } else {
        cfg.bitrate_kbps / 2
    };
    // The 1.2.10 performance panel doubles this field, also with a single
    // SBS encoder. The actual encoder budget remains the full rate for SBS.
    let header_rate = cfg.bitrate_kbps / 2;
    let (left_tx, mut left_rx) = encoder(cfg, rate, stopping.clone());
    let (right_tx, mut right_rx) = if single {
        (None, None)
    } else {
        let (tx, rx) = encoder(cfg, rate, stopping.clone());
        (Some(tx), Some(rx))
    };
    let start = *next_index;
    let mut producer = tokio::task::spawn_blocking(move || {
        capture(
            reader,
            hub,
            cfg.size as usize,
            left_tx,
            right_tx,
            alternate,
            start,
            prime,
            gated,
            stopping,
        );
    });
    let mut left = Vec::new();
    let mut right = Vec::new();
    let mut report = Instant::now();
    let mut sent = 0u32;
    let mut bytes = 0u64;
    let mut expected = None;
    let mut since_idr: Option<Instant> = None;
    let mut interval = Instant::now();
    let mut n = 0u32;
    let mut blocked = Duration::ZERO;
    let mut ages = Vec::with_capacity(512);
    let mut gaps = Vec::with_capacity(512);
    let mut writes = Vec::with_capacity(512);
    let mut last_write = None;
    loop {
        // Prime both Android codecs together. After that send each picture
        // as soon as its turn comes up, without waiting to form a pair.
        let first_is_b = alternate && *next_index & 1 != 0;
        let pair = alternate && *bootstrap;
        let (first_rx, second_rx) = match right_rx.as_mut() {
            Some(other) if first_is_b => (other, Some(&mut left_rx)),
            other => (&mut left_rx, other),
        };
        let first = tokio::select! {
            _=idr.notified(), if since_idr.is_some()=>{
                if since_idr.is_none_or(|t|t.elapsed()<Duration::from_millis(650)) {continue;}
                println!("PBS_LEGACY IDR reason=headset");
                return Ok(());
            }
            result=next_frame(first_rx, &flight)=>result?,
            _=&mut producer=>anyhow::bail!("SteamVR frame reader ended"),
        };
        let Some((au, mut meta)) = first else {
            return Ok(());
        };
        // A hardware encoder may fall back before producing its first frame.
        // Number only the pictures actually sent. If an AU was dropped after
        // the first picture, emit new parameter sets before the next picture.
        let captured = meta.index;
        if expected.is_some_and(|index| index != captured) {
            println!("PBS_LEGACY IDR reason=backpressure");
            return Ok(());
        }
        meta.index = *next_index;
        let mux = cfg.layout == Layout::Mux;
        packetize(
            &mut left,
            &au,
            meta,
            cfg.hevc,
            if mux { 0 } else { 255 },
            header_rate,
        )?;
        right.clear();
        if let Some(rx) = second_rx.filter(|_| !alternate || pair) {
            let Some((au, mut other)) = next_frame(rx, &flight).await? else {
                return Ok(());
            };
            if other.index != captured + u64::from(pair) {
                println!("PBS_LEGACY IDR reason=stereo_desync");
                return Ok(());
            }
            other.index = *next_index + u64::from(pair);
            packetize(
                &mut right,
                &au,
                other,
                cfg.hevc,
                if mux { 1 } else { 255 },
                header_rate,
            )?;
            if first_is_b {
                std::mem::swap(&mut left, &mut right);
            }
        }
        // The 1.2.10 receiver selects its Android codec from the first six
        // bytes. It discards complete NALs while the codec is starting.
        // Split the real first packet at its header, without duplicating data.
        let mut offset = 0;
        if *bootstrap && packed {
            flight.holding.store(true, Ordering::Release);
            ensure!(left.len() > 78, "incomplete initial packet");
            timeout(Duration::from_secs(2), async {
                if pair {
                    ensure!(right.len() > 78, "incomplete second initial packet");
                    let s = b.as_mut().context("missing secondary video socket")?;
                    tokio::try_join!(a.write_all(&left[..78]), s.write_all(&right[..78]))?;
                } else {
                    a.write_all(&left[..78]).await?;
                }
                Ok::<_, anyhow::Error>(())
            })
            .await??;
            println!(
                "PBS_LEGACY PRIMING first_nal={}",
                if cfg.hevc {
                    left[78] >> 1 & 63
                } else {
                    left[78] & 31
                }
            );
            sleep(Duration::from_millis(180)).await;
            offset = 78;
            *bootstrap = false;
        }
        let write_at = Instant::now();
        if offset == 0 {
            ages.push(meta.captured.elapsed().as_micros() as u64);
        }
        timeout(Duration::from_secs(2), async {
            if alternate && !pair && first_is_b {
                b.as_mut().unwrap().write_all(&left).await?;
            } else if let Some(s) = b.as_mut().filter(|_| !alternate || pair) {
                tokio::try_join!(a.write_all(&left[offset..]), s.write_all(&right[offset..]))?;
            } else {
                a.write_all(&left[offset..]).await?;
                if mux {
                    a.write_all(&right).await?;
                }
            }
            Ok::<_, std::io::Error>(())
        })
        .await
        .context("video write timeout")??;
        let now = Instant::now();
        let step = if pair { 2 } else { 1 };
        flight.retired.store(captured + step, Ordering::Release);
        flight.holding.store(false, Ordering::Release);
        if let Some(last) = last_write.replace(now) {
            gaps.push(now.duration_since(last).as_micros() as u64);
            writes.push(now.duration_since(write_at).as_micros() as u64);
        }
        if since_idr.is_none() {
            since_idr = Some(Instant::now());
            interval = Instant::now();
            report = Instant::now();
        } else {
            blocked += now.duration_since(write_at);
            n += 1;
        }
        *next_index = meta.index.wrapping_add(step).max(1);
        sent += step as u32;
        bytes += (left.len() + right.len()) as u64;
        if expected.is_none() {
            let width = if packed { cfg.size * 2 } else { cfg.size };
            println!(
                "PBS_LEGACY STREAMING width={width} height={} index={} bytes={bytes}",
                cfg.size, meta.index
            );
        }
        expected = Some(captured.wrapping_add(step).max(1));
        if interval.elapsed() >= Duration::from_millis(850) {
            let elapsed = interval.elapsed();
            let ratio = blocked.as_secs_f64() / elapsed.as_secs_f64();
            let fps = n as f64 / elapsed.as_secs_f64();
            if budget.update(ratio, fps, elapsed) {
                println!(
                    "PBS_LEGACY ADAPT kbps={} fps={:.1} blocked_pct={:.1}",
                    budget.current,
                    fps,
                    100.0 * ratio
                );
                return Ok(());
            }
            interval = Instant::now();
            n = 0;
            blocked = Duration::ZERO;
        }
        if report.elapsed() >= Duration::from_secs(5) {
            ages.sort_unstable();
            let p50 = ages.get(ages.len() / 2).copied().unwrap_or_default();
            let p95 = ages.get(ages.len() * 95 / 100).copied().unwrap_or_default();
            gaps.sort_unstable();
            writes.sort_unstable();
            let elapsed = report.elapsed();
            let blocked_pct =
                writes.iter().sum::<u64>() as f64 * 100.0 / elapsed.as_micros() as f64;
            let skipped = flight.skipped.swap(0, Ordering::Relaxed);
            let longest_gap = gaps.last().copied().unwrap_or_default();
            println!(
                "PBS_LEGACY STATS frames={sent} bytes={bytes} elapsed_ms={} packet_median_us={p50} packet_p95_us={p95} skipped={} stale={} queue_peak={} gap_p95_us={} gap_max_us={} write_p95_us={} blocked_pct={blocked_pct:.1}",
                elapsed.as_millis(),
                skipped,
                flight.stale.swap(0, Ordering::Relaxed),
                flight.peak.swap(flight.queued(), Ordering::Relaxed),
                gaps.get(gaps.len() * 95 / 100).copied().unwrap_or_default(),
                longest_gap,
                writes
                    .get(writes.len() * 95 / 100)
                    .copied()
                    .unwrap_or_default()
            );
            if budget.observe_bursts(skipped, longest_gap, blocked_pct) {
                println!(
                    "PBS_LEGACY ADAPT kbps={} reason=wifi_bursts skipped={skipped} gap_max_us={longest_gap} blocked_pct={blocked_pct:.1}",
                    budget.current,
                );
                return Ok(());
            }
            ages.clear();
            gaps.clear();
            writes.clear();
            sent = 0;
            bytes = 0;
            report = Instant::now();
        }
    }
}

// Adjust on sustained TCP blocking, not on low GPU frame rate. A rate
// change starts a fresh GOP on the same connection at the next frame index.
struct Budget {
    current: u32,
    limit: u32,
    fps: u32,
    first_window: bool,
    early_probe: bool,
    healthy: Duration,
    constrained: u8,
    bursts: u8,
    pacing_limit: bool,
}

impl Budget {
    fn new(limit: u32, fps: u32) -> Self {
        // Starting at the requested rate avoids two extra encoder restarts on
        // a healthy link. Only lower it when writes actually block the stream.
        Self {
            current: limit,
            limit,
            fps,
            first_window: true,
            early_probe: false,
            healthy: Duration::ZERO,
            constrained: 0,
            bursts: 0,
            pacing_limit: false,
        }
    }
    fn reduce(&mut self, severe: bool) -> bool {
        let target = if severe {
            self.current / 2
        } else {
            self.current * 3 / 4
        };
        self.reduce_to(target)
    }
    fn reduce_to(&mut self, target: u32) -> bool {
        let next = target.max(2_000).min(self.limit);
        self.first_window = false;
        self.early_probe = false;
        self.healthy = Duration::ZERO;
        self.constrained = 0;
        self.bursts = 0;
        if next >= self.current {
            return false;
        }
        self.current = next;
        true
    }
    // Five-second windows catch short network stalls hidden by the mean
    // frame rate. A slow compositor by itself must not reduce image quality.
    fn observe_bursts(&mut self, skipped: u64, gap_us: u64, blocked_pct: f64) -> bool {
        let missed_periods = gap_us.saturating_mul(self.fps as u64) >= 3_000_000;
        if skipped > 0 || missed_periods || blocked_pct >= 1.0 {
            self.early_probe = false;
        }
        if skipped == 0 || !missed_periods || blocked_pct < 6.0 {
            self.bursts = 0;
            return false;
        }
        self.healthy = Duration::ZERO;
        self.bursts += 1;
        if self.bursts < 2 {
            return false;
        }
        self.bursts = 0;
        // Reserve larger reductions for sustained congestion in update().
        let next = (self.current * 4 / 5).max(12_000);
        if next >= self.current {
            return false;
        }
        self.current = next;
        self.pacing_limit = true;
        self.constrained = 0;
        true
    }
    fn update(&mut self, ratio: f64, fps: f64, elapsed: Duration) -> bool {
        let delivery = fps / f64::from(self.fps);
        // Only the first measurement of a connection, never a new GOP after
        // an IDR or rate change. On a saturated link, estimate the sustainable
        // fraction from delivered frames, reserving a third for bursts. Bound
        // the cut to three halvings even if a single large IDR blocked TCP.
        if std::mem::take(&mut self.first_window) && ratio >= 0.85 && delivery <= 0.25 {
            let fraction = (delivery * (2.0 / 3.0)).max(0.125);
            let changed = self.reduce_to((f64::from(self.current) * fraction) as u32);
            self.early_probe = changed;
            return changed;
        }
        if ratio > 0.42 && delivery < 0.90 {
            return self.reduce(true);
        }
        if ratio > 0.24 && delivery < 0.94 {
            self.constrained += 1;
            if self.constrained >= 2 {
                return self.reduce(false);
            }
        } else {
            self.constrained = 0;
        }
        // Give a congested link time to recover. Each change forces a new
        // GOP, so avoid oscillating on isolated stalls or slow rendering.
        let room = if self.pacing_limit { 0.04 } else { 0.08 };
        if self.current < self.limit && ratio < room && delivery >= 0.93 {
            self.healthy += elapsed;
        } else {
            self.healthy = Duration::ZERO;
        }
        // A single small probe after a deep startup cut and three clean
        // five-second reports. Any hiccup disarms it for this connection.
        if ratio >= 0.02 || delivery < 0.97 {
            self.early_probe = false;
        }
        let hold_secs = if self.early_probe { 16 } else { 35 };
        if self.healthy >= Duration::from_secs(hold_secs) {
            let next = if self.early_probe {
                self.early_probe = false;
                self.current * 6 / 5
            } else if self.pacing_limit {
                self.current * 11 / 10
            } else {
                self.current * 3 / 2
            };
            self.current = next.min(self.limit);
            if self.current == self.limit {
                self.pacing_limit = false;
            }
            self.healthy = Duration::ZERO;
            return true;
        }
        false
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn neo3_saturated_wifi_starts_skip_intermediate_restarts() {
        // Two observed 45 Mbit/s, 72 Hz starts previously reached 5625 kbps
        // through 22500 and 11250, with an encoder restart at every step.
        let window = Duration::from_millis(850);
        for (blocked, fps) in [(0.969, 13.1), (0.975, 9.4)] {
            let mut b = Budget::new(45_000, 72);
            assert!(b.update(blocked, fps, window));
            assert_eq!(b.current, 5_625);
            assert!(!b.update(0.001, 72.0, window));
            assert!(b.update(blocked, fps, window));
            assert_eq!(b.current, 2_812);
        }
    }

    #[test]
    fn fast_cut_is_limited_to_extreme_startup_pressure() {
        let sec = Duration::from_secs(1);
        for hz in [72, 90] {
            let quarter = f64::from(hz) / 4.0;
            let mut b = Budget::new(45_000, hz);
            assert!(!b.update(0.001, f64::from(hz), sec));
            assert!(b.update(0.99, 5.0, sec));
            assert_eq!(b.current, 22_500);
            for (ratio, fps, expected) in [
                (0.85, quarter, 7_500),
                (0.849, quarter, 22_500),
                (0.99, quarter + 0.1, 22_500),
            ] {
                let mut b = Budget::new(45_000, hz);
                assert!(b.update(ratio, fps, sec));
                assert_eq!(b.current, expected);
            }
            let mut low = Budget::new(8_000, hz);
            assert!(low.update(1.0, 1.0, sec));
            assert_eq!(low.current, 2_000);
            assert!(!low.update(1.0, 1.0, sec));
        }
    }

    #[test]
    fn early_probe_requires_clean_start_and_is_never_repeated() {
        let sec = Duration::from_secs(1);
        for gap in [16_602, 64_175] {
            let mut b = Budget::new(45_000, 72);
            assert!(b.update(0.969, 13.1, sec));
            for longest in [15_581, 18_177, gap] {
                assert!(!b.update(0.001, 72.0, sec * 5));
                assert!(!b.observe_bursts(0, longest, 0.1));
            }
            let stable = gap == 16_602;
            assert_eq!(b.update(0.001, 72.0, sec), stable);
            assert_eq!(b.current, if stable { 6_750 } else { 5_625 });
            assert!(!b.update(0.001, 72.0, sec * 16));
        }
    }

    #[test]
    fn desktop_shortcut_is_latched_and_resets_after_packet_gaps() {
        let mut gesture = DashboardHold::default();
        let base = Instant::now();
        let mut sample = |down, n| gesture.update(down, base + Duration::from_millis(n * 100u64));
        assert!(!sample(true, 0u64));
        for n in 30u64..=60 {
            assert_eq!(sample(true, n), n == 50);
        }
        assert!(!sample(false, 61));
        for n in 62u64..=90 {
            assert_eq!(sample(true, n), n == 82);
        }
    }

    #[test]
    fn neo3_wifi_trace_trims_bitrate_only_after_repeated_delays() {
        let mut b = Budget::new(45_000, 72);
        // Short intervals recorded at the PC. The stable section and a single
        // spike must not change bitrate. IDs and sensor data are not used.
        for (missed, us, pct) in [
            (0, 42610, 5.4),
            (0, 46585, 4.5),
            (0, 36532, 4.2),
            (0, 32173, 3.6),
            (0, 53188, 4.7),
            (3, 76638, 8.9),
        ] {
            assert!(!b.observe_bursts(missed, us, pct));
        }
        assert!(b.observe_bursts(1, 45082, 6.8));
        assert_eq!(b.current, 36_000);
        assert!(!b.update(0.055, 72., Duration::from_secs(45)));
        assert!(b.update(0.012, 72., Duration::from_secs(35)));
        assert_eq!(b.current, 39_600);
    }

    #[test]
    fn burst_guard_ignores_rendering_gaps_and_keeps_user_ceiling() {
        for fps in [72, 90] {
            for limit in [8000, 12000, 45000] {
                let mut b = Budget::new(limit, fps);
                for _ in 0..5 {
                    assert!(!b.observe_bursts(3, 67000, 1.0));
                    assert!(!b.observe_bursts(3, 24500, 9.0));
                    assert!(!b.observe_bursts(0, 69000, 9.0));
                    assert!(!b.observe_bursts(1, 87000, 10.0));
                }
                assert_eq!(b.current, limit);
                for _ in 0..40 {
                    b.observe_bursts(1, 67000, 9.0);
                }
                assert_eq!(b.current, limit.min(12000));
            }
        }
    }

    #[test]
    fn refresh_accepts_only_headset_rates() {
        assert_eq!(refresh(None).unwrap(), 72);
        assert_eq!(refresh(Some("72")).unwrap(), 72);
        assert_eq!(refresh(Some("90")).unwrap(), 90);
        assert!(refresh(Some("120")).is_err());
    }

    #[test]
    fn legacy_tcp_pressure_is_distinct_from_slow_rendering() {
        let mut rate = Budget::new(30000, 72);
        let sec = Duration::from_secs(1);
        assert_eq!(rate.current, 30000);
        assert!(!rate.update(0.01, 30., sec));
        assert!(!rate.update(0.01, 72., sec * 45));
        assert!(rate.update(0.7, 30., sec));
        assert_eq!(rate.current, 15000);
        assert!(!rate.update(0.01, 72., sec * 34));
        assert!(rate.update(0.01, 72., sec));
        assert_eq!(rate.current, 22500);
        assert!(rate.update(0.01, 72., sec * 35));
        assert_eq!(rate.current, 30000);
        for _ in 0..5 {
            rate.update(0.85, 10., sec);
        }
        assert!(!rate.update(0.85, 10., sec));
        assert_eq!(rate.current, 2000);
    }

    #[test]
    fn moderate_congestion_must_persist_and_scales_with_refresh() {
        let mut rate = Budget::new(40000, 90);
        let sec = Duration::from_secs(1);
        assert!(!rate.update(0.28, 73., sec));
        assert!(!rate.update(0.01, 40., sec));
        assert!(!rate.update(0.28, 73., sec));
        assert!(rate.update(0.28, 73., sec));
        assert_eq!(rate.current, 30000);
        assert!(!rate.update(0.01, 72., sec * 35));
        assert!(rate.update(0.01, 90., sec * 35));
        assert_eq!(rate.current, 40000);
    }

    #[test]
    fn backpressure_and_fallback_lookahead_are_bounded() {
        for alternate in [false, true] {
            let flight = Flight::new(18, alternate);
            let lanes = flight.lanes;
            for i in 0..lanes {
                assert!(flight.can_capture(Duration::ZERO));
                flight.submit(18 + i);
            }
            assert!(!flight.can_capture(Duration::ZERO));
            assert!(!flight.awaiting_encoder());
            assert!(flight.can_capture(Duration::from_millis(130)));
            flight.holding.store(true, Ordering::Release);
            assert!(!flight.can_capture(Duration::from_secs(1)));
            flight.retired.store(18 + lanes, Ordering::Release);
            flight.holding.store(false, Ordering::Release);
            for i in 0..lanes * 2 {
                assert!(flight.can_capture(Duration::from_secs(1)));
                flight.submit(18 + lanes + i);
            }
            assert!(flight.awaiting_encoder());
            assert!(!flight.can_capture(Duration::from_secs(1)));
            assert_eq!(flight.peak.load(Ordering::Relaxed), 2 * lanes);
            flight.retired.store(18 + lanes * 3, Ordering::Release);
            assert_eq!(flight.queued(), 0);
            assert!(!flight.awaiting_encoder());
        }
    }

    #[test]
    fn skipped_counts_only_missed_commits() {
        assert_eq!(missed_frames(2, 4), 0);
        assert_eq!(missed_frames(4, 12), 3);
        assert_eq!(missed_frames(1000, 2), 0);
    }

    #[tokio::test]
    async fn watchdog_only_restarts_a_blocked_encoder() {
        let idle = Flight::new(1, false);
        let full = Flight::new(1, false);
        full.submit(1);
        full.submit(2);
        let (_tx, mut rx) = mpsc::channel(1);
        let (_tx2, mut rx2) = mpsc::channel(1);
        let restart = timeout(Duration::from_secs(3), next_frame(&mut rx, &full));
        let paused = timeout(Duration::from_millis(1400), next_frame(&mut rx2, &idle));
        let (r, p) = tokio::join!(restart, paused);
        assert!(r.unwrap().unwrap().is_none());
        assert!(p.is_err());
    }
}

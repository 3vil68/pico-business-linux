//! Ordered Neo3 H.264 / HEVC video pipeline. AGPL-3.0-or-later.
use std::collections::VecDeque;
use std::process::Stdio;

use bytes::{Bytes, BytesMut};
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::process::Command;
use tokio::sync::{mpsc, watch};
use tracing::{debug, info, warn};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Codec {
    H264,
    Hevc,
}

pub struct VideoEncoderConfig {
    pub width: u32,
    pub height: u32,
    pub fps: u32,
    pub bitrate_kbps: u32,
    pub codec: Codec,
}

// Keep the original CPU fallback when hardware encoding fails at startup.
// Hardware uses a 125 ms reservoir to limit bursts from the two streams.
fn ffmpeg_args(
    cfg: &VideoEncoderConfig,
    hardware: bool,
    sized: bool,
) -> (&'static str, Vec<String>) {
    let (encoder, flags): (&str, &[&str]) = match (cfg.codec, hardware) {
        (Codec::H264, true) => (
            "h264_vaapi",
            &["-rc_mode", "CBR", "-bf", "0", "-async_depth", "1"],
        ),
        (Codec::Hevc, true) => (
            "hevc_vaapi",
            &["-rc_mode", "CBR", "-bf", "0", "-async_depth", "1"],
        ),
        (Codec::Hevc, false) => (
            "libx265",
            &[
                "-preset",
                "ultrafast",
                "-tune",
                "zerolatency",
                "-x265-params",
                "repeat-headers=1:bframes=0",
            ],
        ),
        (Codec::H264, false) => (
            "libx264",
            &[
                "-preset",
                "ultrafast",
                "-tune",
                "zerolatency",
                "-profile:v",
                "baseline",
                "-x264-params",
                "repeat-headers=1:bframes=0:scenecut=0",
            ],
        ),
    };
    let mut args = vec![
        "-hide_banner".to_owned(),
        "-loglevel".into(),
        "warning".into(),
    ];
    if hardware {
        args.extend([
            "-vaapi_device".into(),
            std::env::var("PBS_VAAPI").unwrap_or_else(|_| "/dev/dri/renderD128".into()),
        ]);
    }
    let size = format!("{}x{}", cfg.width, cfg.height);
    let fps = cfg.fps.to_string();
    let rate = format!("{}k", cfg.bitrate_kbps.max(500));
    let buf = format!(
        "{}k",
        (cfg.bitrate_kbps / if hardware { 8 } else { 2 }).max(1000)
    );
    let out = if cfg.codec == Codec::Hevc {
        "hevc"
    } else {
        "h264"
    };
    let mut add = |options: &[&str]| args.extend(options.iter().map(|x| x.to_string()));
    add(&[
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb0",
        "-video_size",
        &size,
        "-framerate",
        &fps,
        "-i",
        "pipe:0",
    ]);
    if sized {
        add(&[
            "-stats_mux_pre",
            "pipe:1",
            "-stats_mux_pre_fmt",
            "PBS {n} {size}",
            "-flush_packets",
            "1",
        ]);
    }
    if hardware {
        add(&["-vf", "format=nv12,hwupload"]);
    } else {
        add(&["-pix_fmt", "yuv420p"]);
    }
    add(&[
        "-c:v", encoder, "-b:v", &rate, "-maxrate", &rate, "-bufsize", &buf, "-g", &fps,
    ]);
    add(flags);
    add(&["-f", out, "pipe:1"]);
    (encoder, args)
}

/// Spawn a lightweight background task draining FFmpeg's stderr pipe so it can never deadlock.
pub fn spawn_stderr_drain(stderr: tokio::process::ChildStderr, label: &'static str) {
    tokio::spawn(async move {
        let mut lines = BufReader::new(stderr).lines();
        while let Ok(Some(line)) = lines.next_line().await {
            if !line.trim().is_empty() {
                warn!(source = label, "subprocess stderr: {line}");
            }
        }
    });
}

/// Incremental Annex-B Access Unit splitter for H.264 and H.265 (with multi-slice support).
pub struct AnnexBAuSplitter {
    codec: Codec,
    buf: BytesMut,
    pending_au: BytesMut,
    has_vcl_in_pending: bool,
}

impl AnnexBAuSplitter {
    pub fn new(codec: Codec) -> Self {
        Self {
            codec,
            buf: BytesMut::with_capacity(512 * 1024),
            pending_au: BytesMut::with_capacity(256 * 1024),
            has_vcl_in_pending: false,
        }
    }

    pub fn push(&mut self, data: &[u8]) -> Vec<Bytes> {
        self.buf.extend_from_slice(data);
        let mut out = Vec::new();
        let min_peek = if self.codec == Codec::Hevc { 3 } else { 2 };

        while let Some((first_pos, first_len)) = find_start_code(&self.buf, 0) {
            if first_pos > 0 {
                let _ = self.buf.split_to(first_pos);
            }
            let Some((next_pos, next_sc_len)) = find_start_code(&self.buf, first_len) else {
                if self.has_vcl_in_pending && self.buf.len() >= first_len + min_peek {
                    let b0 = self.buf[first_len];
                    let b1 = self.buf[first_len + 1];
                    let b2 = self.buf.get(first_len + 2).copied();
                    let (starts_new_au, _) = self.classify_nal(b0, b1, b2);
                    if starts_new_au && !self.pending_au.is_empty() {
                        out.push(self.pending_au.split().freeze());
                        self.has_vcl_in_pending = false;
                    }
                }
                break;
            };

            let nal = self.buf.split_to(next_pos);
            let sc_len = if nal.len() >= 4 && nal[0..4] == [0, 0, 0, 1] {
                4
            } else {
                3
            };
            if nal.len() <= sc_len + 1 {
                continue;
            }
            let (starts_new_au, is_vcl) =
                self.classify_nal(nal[sc_len], nal[sc_len + 1], nal.get(sc_len + 2).copied());

            if self.has_vcl_in_pending && starts_new_au && !self.pending_au.is_empty() {
                out.push(self.pending_au.split().freeze());
                self.has_vcl_in_pending = false;
            }

            self.pending_au.extend_from_slice(&nal);
            if is_vcl {
                self.has_vcl_in_pending = true;
            }

            if self.has_vcl_in_pending && self.buf.len() >= next_sc_len + min_peek {
                let (next_starts, _) = self.classify_nal(
                    self.buf[next_sc_len],
                    self.buf[next_sc_len + 1],
                    self.buf.get(next_sc_len + 2).copied(),
                );
                if next_starts && !self.pending_au.is_empty() {
                    out.push(self.pending_au.split().freeze());
                    self.has_vcl_in_pending = false;
                }
            }
        }

        out
    }

    /// Returns `(starts_new_au, is_vcl)`.
    fn classify_nal(&self, b0: u8, b1: u8, b2: Option<u8>) -> (bool, bool) {
        match self.codec {
            Codec::Hevc => {
                // HEVC NAL header is 2 bytes; byte after header (b2) has `first_slice_segment_in_pic_flag` in MSB (0x80)
                let nal_type = (b0 >> 1) & 0x3F;
                let is_vcl = nal_type <= 31;
                let starts_new_au = if is_vcl {
                    b2.map(|x| (x & 0x80) != 0).unwrap_or(true)
                } else {
                    matches!(nal_type, 32..=35 | 39) // VPS, SPS, PPS, AUD, prefix SEI
                };
                (starts_new_au, is_vcl)
            }
            _ => {
                // H.264 NAL header is 1 byte; byte b1 MSB (0x80) == 1 indicates first_mb_in_slice == 0
                let nal_type = b0 & 0x1F;
                let is_vcl = matches!(nal_type, 1..=5);
                let first_mb_zero = (b1 & 0x80) != 0;
                let starts_new_au = match nal_type {
                    6..=9 => true, // SEI, SPS, PPS, AUD
                    1..=5 => first_mb_zero,
                    _ => false,
                };
                (starts_new_au, is_vcl)
            }
        }
    }
}

fn find_start_code(buf: &[u8], from: usize) -> Option<(usize, usize)> {
    let mut i = from;
    while i + 3 <= buf.len() {
        if buf[i] == 0 && buf[i + 1] == 0 {
            if buf[i + 2] == 1 {
                return Some((i, 3));
            }
            if i + 4 <= buf.len() && buf[i + 2] == 0 && buf[i + 3] == 1 {
                return Some((i, 4));
            }
        }
        i += 1;
    }
    None
}

/// One H.264/HEVC track, no B frames, and a raw muxer. FFmpeg writes the
/// stats line immediately before each packet to the same stdout pipe. Thus
/// no later picture is needed to identify the end of the last slice.
#[derive(Default)]
struct SizedPackets {
    buf: BytesMut,
    size: Option<usize>,
    index: u64,
}

impl SizedPackets {
    fn push(&mut self, data: &[u8]) -> anyhow::Result<Vec<Bytes>> {
        use anyhow::{Context, ensure};
        self.buf.extend_from_slice(data);
        let mut frames = Vec::new();
        loop {
            if self.size.is_none() {
                let Some(end) = self.buf.iter().take(64).position(|&b| b == b'\n') else {
                    ensure!(self.buf.len() < 64, "missing FFmpeg packet header");
                    break;
                };
                let line = self.buf.split_to(end + 1);
                let text = std::str::from_utf8(&line[..end])?;
                let (idx, size) = text
                    .strip_prefix("PBS ")
                    .and_then(|s| s.split_once(' '))
                    .context("invalid FFmpeg packet header")?;
                ensure!(
                    idx.parse::<u64>()? == self.index,
                    "out-of-order FFmpeg packet"
                );
                let len = size.parse::<usize>()?;
                ensure!(
                    (4..=16 * 1024 * 1024).contains(&len),
                    "invalid FFmpeg packet length"
                );
                self.size = Some(len);
            }
            let len = self.size.unwrap();
            if self.buf.len() < len {
                break;
            }
            let packet = self.buf.split_to(len).freeze();
            ensure!(
                packet.starts_with(&[0, 0, 1]) || packet.starts_with(&[0, 0, 0, 1]),
                "expected an Annex-B access unit"
            );
            frames.push(packet);
            self.size = None;
            self.index += 1;
        }
        Ok(frames)
    }
}

/// Preserve input order so the metadata always belongs to the encoded image.
pub fn spawn_ordered_frame_encoder<M: Send + Sync + 'static>(
    cfg: VideoEncoderConfig,
    mut raw_rx: mpsc::Receiver<(Vec<u8>, M)>,
    encoded_tx: mpsc::Sender<(Bytes, Option<M>)>,
    mut stop_rx: watch::Receiver<bool>,
) {
    tokio::spawn(async move {
        let mut hardware = true;
        let mut allow_sized = std::env::var_os("PBS_LEGACY_ANNEXB").is_none();

        loop {
            if *stop_rx.borrow() {
                break;
            }

            let sized = hardware && allow_sized;
            let (enc_name, args) = ffmpeg_args(&cfg, hardware, sized);
            info!(
                encoder = enc_name,
                sized,
                width = cfg.width,
                height = cfg.height,
                fps = cfg.fps,
                bitrate_kbps = cfg.bitrate_kbps,
                "spawning raw-frame FFmpeg encoder"
            );

            let mut child = match Command::new("ffmpeg")
                .args(&args)
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .stderr(Stdio::piped())
                .kill_on_drop(true)
                .spawn()
            {
                Ok(c) => c,
                Err(e) => {
                    warn!("failed to spawn ffmpeg ({e}); check the FFmpeg installation");
                    return;
                }
            };

            let mut stdin = child.stdin.take().unwrap();
            let mut stdout = child.stdout.take().unwrap();
            if let Some(stderr) = child.stderr.take() {
                spawn_stderr_drain(stderr, enc_name);
            }

            let mut packets = SizedPackets::default();
            let mut splitter = (!sized).then(|| AnnexBAuSplitter::new(cfg.codec));
            let mut buf = vec![0u8; 64 * 1024];
            let mut frames_emitted: u64 = 0;
            let mut input_closed = false;
            let mut pending_write: Option<(Vec<u8>, usize, Option<M>)> = None;
            let mut inflight_meta: VecDeque<M> = VecDeque::with_capacity(16);

            loop {
                tokio::select! {
                    res = stop_rx.changed() => {
                        if res.is_err() || *stop_rx.borrow() {
                            let _ = child.kill().await;
                            let _ = child.wait().await;
                            return;
                        }
                    }
                    frame = raw_rx.recv(), if pending_write.is_none() && (!sized || inflight_meta.len() < 3) => {
                        match frame {
                            Some((rgb, meta)) => {
                                if !rgb.is_empty() {
                                    pending_write = Some((rgb, 0, Some(meta)));
                                }
                            }
                            None => {
                                input_closed = true;
                                break;
                            }
                        }
                    }
                    res = async {
                        let (data, off, _) = pending_write.as_ref().unwrap();
                        stdin.write(&data[*off..]).await
                    }, if pending_write.is_some() => {
                        match res {
                            Ok(0) | Err(_) => break,
                            Ok(n) => {
                                let finished = if let Some((data, off, _)) = pending_write.as_mut() {
                                    *off += n;
                                    *off >= data.len()
                                } else {
                                    false
                                };
                                if finished
                                    && let Some((_, _, Some(meta))) = pending_write.take() {
                                        if inflight_meta.len() >= 16 {
                                            inflight_meta.pop_front();
                                        }
                                        inflight_meta.push_back(meta);
                                    }
                            }
                        }
                    }
                    res = stdout.read(&mut buf) => {
                        match res {
                            Ok(0) => break,
                            Ok(n) => {
                                let frames = if let Some(raw) = &mut splitter {
                                    raw.push(&buf[..n])
                                } else {
                                    match packets.push(&buf[..n]) {
                                        Ok(frames) => frames,
                                        Err(e) => {
                                            warn!(encoder = enc_name, "FFmpeg packet framing failed: {e}");
                                            break;
                                        }
                                    }
                                };
                                for au in frames {
                                    frames_emitted += 1;
                                    let meta = inflight_meta.pop_front();
                                    // Never drop a reference frame on backpressure.
                                    if encoded_tx.send((au,meta)).await.is_err(){return;}
                                }
                            }
                            Err(e) => {
                                debug!("ffmpeg stdout read ended: {e}");
                                break;
                            }
                        }
                    }
                }
            }

            let _ = child.kill().await;
            let _ = child.wait().await;

            if input_closed || *stop_rx.borrow() || encoded_tx.is_closed() {
                break;
            }
            if sized && frames_emitted == 0 {
                // Older FFmpeg builds may lack -stats_mux_pre. Keep the
                // hardware encoder and retry with the ordinary Annex-B path.
                warn!(encoder = enc_name, "retrying without packet lengths");
                allow_sized = false;
                continue;
            }
            if frames_emitted == 0 && hardware {
                warn!(
                    failed_encoder = enc_name,
                    "hardware encoder exited with 0 frames; falling back to Software encoder"
                );
                hardware = false;
                continue;
            }
            break;
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ordered_packet_needs_no_next_picture() {
        let mut s = SizedPackets::default();
        let mut large = vec![0x34; 180_000];
        large[..4].copy_from_slice(&[0, 0, 0, 1]);
        let mut data = b"PBS 0 180000\n".to_vec();
        data.extend_from_slice(&large);
        let mut frames = vec![];
        for chunk in data.chunks(7) {
            frames.extend(s.push(chunk).unwrap());
        }
        assert_eq!(frames.len(), 1);
        assert_eq!(frames[0].as_ref(), large);
        assert_eq!(
            s.push(b"PBS 1 4\n\0\0\x01\x21PBS 2 4\n\0\0\x01\x35")
                .unwrap()
                .len(),
            2
        );
        for raw in [
            b"PBS 3 0\n".as_slice(),
            b"PBS 0 40000000\n",
            b"PBS 0 4\nxyz!",
            &[0; 64],
        ] {
            assert!(SizedPackets::default().push(raw).is_err());
        }
    }

    #[test]
    fn neo3_ordered_rate_and_pixel_format() {
        for codec in [Codec::H264, Codec::Hevc] {
            let config = VideoEncoderConfig {
                width: 2880,
                height: 1440,
                fps: 36,
                bitrate_kbps: 22500,
                codec,
            };
            let (encoder, args) = ffmpeg_args(&config, true, true);
            assert!(encoder.ends_with("_vaapi"));
            for pair in [
                ["-pix_fmt", "rgb0"],
                ["-video_size", "2880x1440"],
                ["-bufsize", "2812k"],
                ["-async_depth", "1"],
                ["-g", "36"],
                ["-stats_mux_pre_fmt", "PBS {n} {size}"],
            ] {
                assert!(args.windows(2).any(|w| w == pair));
            }
            assert!(
                !ffmpeg_args(&config, true, false)
                    .1
                    .iter()
                    .any(|a| a == "-stats_mux_pre")
            );
        }
    }

    #[test]
    fn vaapi_prefix_sei_starts_the_next_access_unit() {
        let first = [0, 0, 0, 1, 0x65, 0x80, 0x37];
        let second = [
            0, 0, 0, 1, 0x06, 1, 4, 0, 0, 0x8a, 0, 0x80, 0, 0, 1, 0x41, 0x80, 0x44,
        ];
        let next = [0, 0, 0, 1, 0x06, 1, 4, 0, 0, 0x8c, 0, 0x80];
        let input = [&first[..], &second[..], &next[..]].concat();
        for n in 1..=input.len() {
            let mut parser = AnnexBAuSplitter::new(Codec::H264);
            let frames: Vec<_> = input.chunks(n).flat_map(|b| parser.push(b)).collect();
            assert_eq!(frames.len(), 2);
            assert_eq!(frames[0].as_ref(), &first);
            assert_eq!(frames[1].as_ref(), &second);
        }
    }

    #[test]
    fn splits_h264_annexb_access_units() {
        let mut s = AnnexBAuSplitter::new(Codec::H264);
        let mut stream = Vec::new();
        stream.extend_from_slice(&[0, 0, 0, 1, 0x67, 0x42, 0x00, 0x1E]);
        stream.extend_from_slice(&[0, 0, 0, 1, 0x68, 0xCE, 0x3C, 0x80]);
        stream.extend_from_slice(&[0, 0, 0, 1, 0x65, 0x88, 0x84, 0x21]);
        stream.extend_from_slice(&[0, 0, 0, 1, 0x41, 0x9A, 0x01, 0x02]);
        stream.extend_from_slice(&[0, 0, 0, 1, 0x41, 0x9B, 0x03, 0x04]);

        let aus = s.push(&stream);
        assert_eq!(aus.len(), 2);
        assert!(aus[0].starts_with(&[0, 0, 0, 1, 0x67]));
        assert!(aus[1].starts_with(&[0, 0, 0, 1, 0x41, 0x9A]));
    }

    #[test]
    fn merges_hevc_multislice_frame() {
        let mut s = AnnexBAuSplitter::new(Codec::Hevc);
        let mut stream = Vec::new();
        // VPS (nal_type 32 -> b0 = 32<<1 = 0x40)
        stream.extend_from_slice(&[0, 0, 0, 1, 0x40, 0x01, 0x0C]);
        // Slice 1 of IDR (nal_type 19 -> b0 = 19<<1 = 0x26, b2 = 0x80 first_slice=1)
        stream.extend_from_slice(&[0, 0, 0, 1, 0x26, 0x01, 0xAF, 0x11]);
        // Slice 2 of same IDR (nal_type 19 -> b2 = 0x00 first_slice=0 -> MUST NOT split!)
        stream.extend_from_slice(&[0, 0, 0, 1, 0x26, 0x01, 0x20, 0x22]);
        // Next frame TRAIL_R (nal_type 1 -> b0 = 0x02, b2 = 0x80 first_slice=1 -> splits here!)
        stream.extend_from_slice(&[0, 0, 0, 1, 0x02, 0x01, 0xD0, 0x33]);

        let aus = s.push(&stream);
        assert_eq!(aus.len(), 1);
        // Must contain VPS + both IDR slices together
        assert!(aus[0].starts_with(&[0, 0, 0, 1, 0x40]));
        assert!(aus[0].windows(4).any(|w| w == [0x26, 0x01, 0x20, 0x22]));
    }
}

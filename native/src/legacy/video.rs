//! Business 1.2 TCP video. The receiver inserts the Annex-B prefix itself.
use crate::vr::steamvr_bridge::ShmRenderPose;
use anyhow::{Result, ensure};
use std::time::Instant;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Layout {
    /// One packed image, stereo textures side by side.
    Sbs,
    /// Two independent SBS encoders. Even frames use 29702, odd frames 29704.
    Alternate,
    /// Two separately encoded views, one TCP connection per view.
    Dual,
    /// Two separately encoded views interleaved on one TCP connection.
    Mux,
}

impl Layout {
    pub(super) fn configured() -> Result<Self> {
        match std::env::var("PBS_LEGACY_LAYOUT").as_deref() {
            Ok("sbs") | Err(_) => Ok(Self::Sbs),
            Ok("alternate") => Ok(Self::Alternate),
            Ok("dual") => Ok(Self::Dual),
            Ok("mux") => Ok(Self::Mux),
            Ok(other) => {
                anyhow::bail!(
                    "unknown PBS_LEGACY_LAYOUT {other}, expected sbs, alternate, dual or mux"
                )
            }
        }
    }

    pub(super) fn packed(self) -> bool {
        matches!(self, Self::Sbs | Self::Alternate)
    }
}

pub(super) fn pack_sbs(left: Vec<u8>, right: Vec<u8>, size: usize) -> Vec<u8> {
    let stride = size * 4;
    let mut packed = Vec::with_capacity(left.len() + right.len());
    for (l, r) in left.chunks_exact(stride).zip(right.chunks_exact(stride)) {
        packed.extend_from_slice(l);
        packed.extend_from_slice(r);
    }
    packed
}

#[derive(Clone, Copy)]
pub(super) struct Frame {
    pub index: u64,
    pub pose: ShmRenderPose,
    pub captured: Instant,
}

const HEADER: usize = 78;

fn header(meta: Frame, hevc: bool, eye: u8, rate: u32) -> [u8; HEADER] {
    let mut h = [0; HEADER];
    // Bytes 0..4 hold the individual NAL size. Bytes 6..78 contain the
    // naturally aligned 72-byte legacy pose record, including its padding.
    h[4] = if hevc { 0x62 } else { 0x60 };
    h[5] = eye;
    for (i, v) in meta
        .pose
        .orientation
        .into_iter()
        .chain(meta.pose.position)
        .enumerate()
    {
        // The 1.2.10 layer submission negates quaternion XYZ and position.
        // Our SteamVR capture carries the original SDK pose, so compensate
        // exactly once on the way back. Quaternion W stays unchanged.
        let wire = if i == 3 { v } else { -v };
        h[6 + 4 * i..10 + 4 * i].copy_from_slice(&wire.to_le_bytes());
    }
    h[38..46].copy_from_slice(&meta.index.to_le_bytes());
    // SetPoseDepth, not the physical lens separation from the sensor record.
    // 200 m is the PC driver's default when no scene-depth estimate exists.
    h[46..50].copy_from_slice(&200.0f32.to_le_bytes());
    h[54..62].copy_from_slice(&meta.pose.timestamp_ns.to_le_bytes());
    // Render time and adaptive rate flag remain zero. Encode elapsed time
    // includes transfer to FFmpeg, in nanoseconds like the legacy host.
    let elapsed = meta.captured.elapsed().as_nanos().min(u32::MAX as u128) as u32;
    h[66..70].copy_from_slice(&elapsed.to_le_bytes());
    h[74..78].copy_from_slice(&rate.saturating_mul(1000).to_le_bytes());
    h
}

fn start(data: &[u8], mut from: usize) -> Option<(usize, usize)> {
    while from + 3 <= data.len() {
        if data[from] == 0 && data[from + 1] == 0 {
            if data[from + 2] == 1 {
                return Some((from, from + 3));
            }
            if data.get(from + 2..from + 4) == Some(&[0, 1]) {
                return Some((from, from + 4));
            }
        }
        from += 1;
    }
    None
}

pub(super) fn packetize(
    output: &mut Vec<u8>,
    au: &[u8],
    meta: Frame,
    hevc: bool,
    eye: u8,
    rate: u32,
) -> Result<()> {
    let mut h = header(meta, hevc, eye, rate);
    output.clear();
    let (_, mut from) =
        start(au, 0).ok_or_else(|| anyhow::anyhow!("missing Annex-B start code"))?;
    loop {
        let next = start(au, from);
        let end = next.map(|p| p.0).unwrap_or(au.len());
        let nal = &au[from..end];
        if let Some(&first) = nal.first() {
            // Access unit delimiters and codec metadata from the local encoder
            // can precede VPS/SPS. The headset needs the parameter sets first.
            let keep = if hevc {
                ((first >> 1) & 63) <= 34
            } else {
                matches!(first & 31, 1..=5 | 7 | 8)
            };
            if keep {
                ensure!(nal.len() <= 16 * 1024 * 1024 - 4, "NAL exceeds HMD buffer");
                h[..4].copy_from_slice(&(nal.len() as u32).to_le_bytes());
                output.extend_from_slice(&h);
                output.extend_from_slice(nal);
            }
        }
        match next {
            Some((_, n)) => from = n,
            None => break,
        }
    }
    ensure!(!output.is_empty(), "empty legacy video access unit");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    fn frame() -> Frame {
        Frame {
            index: 0x100000002,
            pose: ShmRenderPose {
                timestamp_ns: 456789,
                orientation: [0., 0., 0., 1.],
                position: [1., 2., 3.],
            },
            captured: Instant::now(),
        }
    }
    #[test]
    fn legacy_header_reconstructs_sdk_pose_on_submission() {
        let mut f = frame();
        f.pose.orientation = [0.1, -0.4, 0.2, 0.79f32.sqrt()];
        f.pose.position = [-0.1, 1.63, 0.3];
        let h = header(f, true, 255, 30000);
        let wire: Vec<f32> = h[6..34]
            .chunks_exact(4)
            .map(|p| f32::from_le_bytes(p.try_into().unwrap()))
            .collect();
        let recovered = [
            -wire[0], -wire[1], -wire[2], wire[3], -wire[4], -wire[5], -wire[6],
        ];
        assert_eq!(recovered[..4], f.pose.orientation);
        assert_eq!(recovered[4..], f.pose.position);
    }
    #[test]
    fn legacy_hevc_with_both_annex_b_prefixes() {
        let mut out = vec![];
        // AUD, VPS, SPS, PPS, IDR.
        let au = [
            0, 0, 1, 70, 1, 0, 0, 0, 1, 64, 1, 0, 0, 1, 66, 2, 0, 0, 1, 68, 3, 0, 0, 0, 1, 38, 5, 7,
        ];
        packetize(&mut out, &au, frame(), true, 255, 45_000).unwrap();
        assert_eq!(out.len(), 4 * 78 + 9);
        assert_eq!(out[..6], [2, 0, 0, 0, 0x62, 255]);
        assert_eq!(out[18..22], 1f32.to_le_bytes());
        assert_eq!(out[22..26], (-1f32).to_le_bytes());
        assert_eq!(out[38..46], 0x100000002u64.to_le_bytes());
        assert_eq!(out[46..50], 200.0f32.to_le_bytes());
        assert_eq!(out[54..62], 456789i64.to_le_bytes());
        assert_eq!(out[74..78], 45_000_000u32.to_le_bytes());
        assert_eq!(out[78..80], [64, 1]);
        assert_eq!(out[158..160], [66, 2]);
        assert_eq!(out[238..240], [68, 3]);
        assert_eq!(out[240..246], [3, 0, 0, 0, 0x62, 255]);
        assert_eq!(out[318..], [38, 5, 7]);
    }
    #[test]
    fn legacy_avc_uses_explicit_eye_on_shared_socket() {
        let mut out = vec![];
        let au = [0, 0, 1, 0x67, 1, 0, 0, 0, 1, 0x65, 42];
        packetize(&mut out, &au, frame(), false, 1, 20_000).unwrap();
        assert_eq!(out.len(), 160);
        assert_eq!(out[..6], [2, 0, 0, 0, 0x60, 1]);
        assert_eq!(out[78..80], [0x67, 1]);
        assert_eq!(out[158..], [0x65, 42]);
        assert!(packetize(&mut out, &[], frame(), false, 1, 20_000).is_err());
    }
    #[test]
    fn sbs_preserves_row_order() {
        let l: Vec<u8> = (0..16).collect();
        let r: Vec<u8> = (16..32).collect();
        let packed = pack_sbs(l, r, 2);
        let expected: Vec<u8> = (0..8).chain(16..24).chain(8..16).chain(24..32).collect();
        assert_eq!(packed, expected);
    }
}

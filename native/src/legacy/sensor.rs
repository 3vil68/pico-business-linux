//! Business 1.2 TCP tracking. The HMD clock is carried through unchanged.
use crate::vr::session::{Buttons, Pose, VrTrackingHub};
use anyhow::{Result, ensure};
use tokio::io::{AsyncRead, AsyncReadExt};

pub(super) const PORT: u16 = 29724;
pub(super) const HELLO: [u8; 256] = {
    let mut hello = [0; 256];
    let mut i = 0;
    while i < 9 {
        hello[i] = b"picovr go"[i];
        i += 1;
    }
    hello
};

fn u32_at(src: &[u8], offset: usize) -> u32 {
    u32::from_le_bytes(src[offset..offset + 4].try_into().unwrap())
}
fn i64_at(src: &[u8], offset: usize) -> i64 {
    i64::from_le_bytes(src[offset..offset + 8].try_into().unwrap())
}
fn f32_at(src: &[u8], offset: usize) -> f32 {
    f32::from_bits(u32_at(src, offset))
}
fn axis(src: &[u8], offset: usize, min: f32, max: f32) -> f32 {
    let x = f32_at(src, offset);
    if x.is_finite() {
        x.clamp(min, max)
    } else {
        0.0
    }
}
fn vector(src: &[u8], offset: usize) -> Option<[f32; 3]> {
    let xyz = [0, 4, 8].map(|i| f32_at(src, offset + i));
    xyz.into_iter().all(|v| v.abs() < 10_000.).then_some(xyz)
}
fn pose(src: &[u8], controller: bool, hmd_ts: i64) -> Pose {
    let rotation = [0, 4, 8, 12].map(|i| f32_at(src, i));
    let norm = rotation.iter().map(|x| x * x).sum::<f32>();
    let pos = vector(src, 16);
    let valid = (0.90..=1.10).contains(&norm) && pos.is_some();
    let (active, timestamp_ns, vel, acc, ang) = if controller {
        let ts = i64_at(src, 56);
        (
            valid && u32_at(src, 136) == 2,
            if ts > 0 { ts } else { hmd_ts },
            140,
            40,
            28,
        )
    } else {
        (valid && hmd_ts > 0, hmd_ts, 56, 68, 80)
    };
    if !active {
        return Pose {
            timestamp_ns,
            orientation: [0., 0., 0., 1.],
            ..Pose::default()
        };
    }
    Pose {
        active,
        timestamp_ns,
        position: pos.unwrap(),
        orientation: rotation,
        linear_velocity: vector(src, vel).unwrap_or_default(),
        angular_velocity: vector(src, ang).unwrap_or_default(),
        linear_acceleration: vector(src, acc).unwrap_or_default(),
    }
}

fn buttons(data: &[u8], active: bool) -> Buttons {
    if !active {
        return Buttons::default();
    }
    let bits = u32_at(data, 64);
    let x = axis(data, 68, -1., 1.);
    let y = axis(data, 72, -1., 1.);
    let trigger = axis(data, 100, 0., 1.);
    let grip = axis(data, 104, 0., 1.);
    let has = |n: u32| bits & (1u32 << n) != 0;
    let flags = [
        has(0),
        has(2),
        has(1),
        has(3),
        has(4) || x.abs() > 0.003 || y.abs() > 0.003,
        has(15),
        has(13),
        has(5),
        has(9),
        grip > 0.99 || has(12),
        grip > 0.0001 || has(6),
        false,
        has(8),
        has(7),
    ];
    let state = flags
        .iter()
        .enumerate()
        .fold(0u32, |mask, (i, &v)| mask | ((v as u32) << i));
    Buttons {
        state,
        // The APK negates both SDK axes before writing the 1.2 wire record.
        joystick_x: -x,
        joystick_y: -y,
        trigger,
        grip,
    }
}

pub(super) struct Sample {
    poses: [Pose; 3],
    buttons: [Buttons; 2],
    ipd: f32,
    pub(super) transport_ms: Option<u32>,
}
impl Sample {
    pub(super) fn both_sticks(&self) -> bool {
        self.poses[0].active && self.buttons.iter().all(|b| b.state & (1 << 5) != 0)
    }

    // The TCP parser signals missing parameter sets or a decoder discontinuity
    // by replacing the IPD in a single tracking record with this sentinel.
    pub(super) fn requests_idr(&self) -> bool {
        self.ipd == -2000.0
    }

    pub(super) fn publish(&self, hub: &VrTrackingHub, previous_ipd: &mut f32) -> bool {
        if !self.poses[0].active {
            return false;
        }
        if (0.04..=0.09).contains(&self.ipd) && (*previous_ipd - self.ipd).abs() > 1e-5 {
            *previous_ipd = self.ipd;
        }
        hub.publish(self.poses, self.buttons, *previous_ipd);
        true
    }
}

fn decode(data: &[u8]) -> Result<Sample> {
    ensure!(
        matches!(data.len(), 440 | 456),
        "unexpected RVR sensor payload size"
    );
    let timestamp_ns = i64_at(data, 32);
    let head = pose(&data[..104], false, timestamp_ns);
    let l = &data[104..272];
    let r = &data[272..440];
    let left = pose(l, true, timestamp_ns);
    let right = pose(r, true, timestamp_ns);
    Ok(Sample {
        poses: [head, left, right],
        buttons: [buttons(l, left.active), buttons(r, right.active)],
        ipd: f32_at(data, 40),
        // Optional PICO feedback. Includes render time, not display scanout.
        transport_ms: (data.len() == 456)
            .then(|| u32_at(data, 440))
            .filter(|n| (1..=1000).contains(n)),
    })
}

pub(super) async fn receive(reader: &mut (impl AsyncRead + Unpin)) -> Result<Sample> {
    let mut header = [0; 5];
    reader.read_exact(&mut header).await?;
    ensure!(header[0] == 0x11, "invalid RVR tracking message type");
    let len = u32_at(&header, 1) as usize;
    ensure!(
        matches!(len, 440 | 456),
        "invalid RVR tracking length {len}"
    );
    let mut buf = [0; 456];
    reader.read_exact(&mut buf[..len]).await?;
    decode(&buf[..len])
}

#[cfg(test)]
mod tests {
    use super::*;
    fn packet(len: usize) -> Vec<u8> {
        let mut v = vec![0; len + 5];
        v[0] = 0x11;
        v[1..5].copy_from_slice(&(len as u32).to_le_bytes());
        let d = &mut v[5..];
        d[12..16].copy_from_slice(&1f32.to_le_bytes());
        d[32..40].copy_from_slice(&456_777_888i64.to_le_bytes());
        d[40..44].copy_from_slice(&0.063f32.to_le_bytes());
        d[56..60].copy_from_slice(&1.25f32.to_le_bytes());
        let l = &mut d[104..272];
        l[12..16].copy_from_slice(&1f32.to_le_bytes());
        l[136..140].copy_from_slice(&2u32.to_le_bytes());
        l[64..68].copy_from_slice(&((1u32 << 13) | 1).to_le_bytes());
        l[68..72].copy_from_slice(&(-0.5f32).to_le_bytes());
        v
    }

    #[test]
    fn only_two_actual_stick_clicks_request_the_dashboard() {
        let mut p = packet(440);
        assert!(!decode(&p[5..]).unwrap().both_sticks());
        for off in [104, 272] {
            p[5 + off + 12..5 + off + 16].copy_from_slice(&1f32.to_le_bytes());
            p[5 + off + 136..5 + off + 140].copy_from_slice(&2u32.to_le_bytes());
            p[5 + off + 64..5 + off + 68].copy_from_slice(&(1u32 << 15).to_le_bytes());
            assert_eq!(decode(&p[5..]).unwrap().both_sticks(), off == 272);
        }
        p[5 + 272 + 64..5 + 272 + 68].copy_from_slice(&(1u32 << 4).to_le_bytes());
        assert!(!decode(&p[5..]).unwrap().both_sticks());
    }

    #[tokio::test]
    async fn fragmented_then_consecutive_frames() {
        use tokio::io::AsyncWriteExt;
        let (mut client, mut receiver) = tokio::io::duplex(3);
        let write = async {
            for len in [440, 456] {
                client.write_all(&packet(len)).await.unwrap();
            }
        };
        let read = async {
            for _ in 0..2 {
                let s = receive(&mut receiver).await.unwrap();
                assert_eq!(s.poses[0].timestamp_ns, 456_777_888);
                assert_eq!(s.poses[0].linear_velocity[0], 1.25);
                assert_eq!(s.ipd, 0.063);
                assert!(s.poses[1].active);
                assert!(!s.poses[2].active);
                assert_eq!(s.buttons[0].state, 1 | (1 << 4) | (1 << 6));
                assert_eq!(s.buttons[0].joystick_x, 0.5);
            }
        };
        tokio::join!(write, read);
    }
    #[test]
    fn optional_delay_is_bounded() {
        let mut p = packet(456);
        assert!(decode(&p[5..445]).unwrap().transport_ms.is_none());
        for v in [0u32, 33, 999, 1001, u32::MAX] {
            p[445..449].copy_from_slice(&v.to_le_bytes());
            assert_eq!(
                decode(&p[5..]).unwrap().transport_ms,
                (1..=1000).contains(&v).then_some(v)
            );
        }
    }
    #[test]
    fn idr_request_preserves_last_ipd_and_pose() {
        let mut p = packet(440);
        assert!(!decode(&p[5..]).unwrap().requests_idr());
        p[45..49].copy_from_slice(&(-2000f32).to_le_bytes());
        let sample = decode(&p[5..]).unwrap();
        assert!(sample.requests_idr());
        let hub = VrTrackingHub::new(1920, 72, 45000);
        let mut ipd = 0.063;
        assert!(sample.publish(&hub, &mut ipd));
        assert_eq!(ipd, 0.063);
        assert_eq!(hub.snapshot().hmd.timestamp_ns, 456_777_888);
    }

    #[test]
    fn stick_click_and_touch_are_distinct() {
        let mut p = packet(440);
        let left = &mut p[5 + 104..5 + 272];
        left[64..68].copy_from_slice(&(1u32 << 15).to_le_bytes());
        left[68..72].copy_from_slice(&0f32.to_le_bytes());
        assert_eq!(decode(&p[5..]).unwrap().buttons[0].state, 1 << 5);
    }
    #[tokio::test]
    async fn rejects_invalid_prefix_and_short_payload() {
        for raw in [
            [0x10, 0xb8, 1, 0, 0],
            [0x11, 255, 255, 255, 255],
            [0x11, 0xc8, 1, 0, 0],
        ] {
            assert!(receive(&mut &raw[..]).await.is_err());
        }
        let mut p = packet(456);
        p[5..9].copy_from_slice(&f32::NAN.to_le_bytes());
        assert!(!decode(&p[5..]).unwrap().poses[0].active);
        assert_eq!(&HELLO[..9], b"picovr go");
        assert!(HELLO[9..].iter().all(|v| *v == 0));
    }
}

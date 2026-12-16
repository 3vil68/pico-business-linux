//! Convert the Neo3 grip sensor pose to the SteamVR controller origin.
//! XYZ positions are metres. Rotation is [x,y,z,w] in the bridge.
// SPDX-License-Identifier: AGPL-3.0-or-later
type Quat = [f64; 4]; // w, x, y, z

fn mul(a: Quat, b: Quat) -> Quat {
    [
        a[0] * b[0] - a[1] * b[1] - a[2] * b[2] - a[3] * b[3],
        a[0] * b[1] + a[1] * b[0] + a[2] * b[3] - a[3] * b[2],
        a[0] * b[2] - a[1] * b[3] + a[2] * b[0] + a[3] * b[1],
        a[0] * b[3] + a[1] * b[2] - a[2] * b[1] + a[3] * b[0],
    ]
}

fn rotate(q: Quat, v: [f64; 3]) -> [f64; 3] {
    let r = mul(mul(q, [0.0, v[0], v[1], v[2]]), [q[0], -q[1], -q[2], -q[3]]);
    [r[1], r[2], r[3]]
}

pub fn apply(left: bool, pos: &mut [f32; 3], rot: &mut [f32; 4]) {
    // Grip tilts +28 degrees around its local X axis.
    let (sin, cos) = 14f64.to_radians().sin_cos();
    let q = mul(
        [rot[3], rot[0], rot[1], rot[2]].map(f64::from),
        [cos, sin, 0., 0.],
    );
    let offset = rotate(q, [if left { -0.006 } else { 0.006 }, 0.007, -0.077]);
    for (p, d) in pos.iter_mut().zip(offset) {
        *p = (f64::from(*p) + d) as f32;
    }
    *rot = [q[1], q[2], q[3], q[0]].map(|x| x as f32);
}

#[test]
fn neo3_grip_is_mirrored_in_local_space() {
    for left in [true, false] {
        let mut p = [0.; 3];
        let mut q = [0., 0., 0., 1.];
        apply(left, &mut p, &mut q);
        assert_eq!(p[0], if left { -0.006 } else { 0.006 });
        assert!((p[1] - 0.04233).abs() < 0.0001 && (p[2] + 0.06471).abs() < 0.0001);
        assert!((q[0] - 0.241922).abs() < 1e-5 && (q[3] - 0.970296).abs() < 1e-5);
    }
}

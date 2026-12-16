//! A single Business 1.2.10 tracking record feeds both video and the OpenVR bridge.
// SPDX-License-Identifier: AGPL-3.0-or-later
use std::sync::{Arc, RwLock};
use std::time::{Duration, Instant};
use tokio::sync::Notify;

#[derive(Clone, Copy, Debug, Default)]
pub struct Pose {
    pub active: bool,
    pub timestamp_ns: i64,
    pub position: [f32; 3],
    pub orientation: [f32; 4], // x,y,z,w
    pub linear_velocity: [f32; 3],
    pub angular_velocity: [f32; 3],
    pub linear_acceleration: [f32; 3],
}

#[derive(Clone, Copy, Debug, Default)]
pub struct Buttons {
    pub state: u32,
    pub joystick_x: f32,
    pub joystick_y: f32,
    pub trigger: f32,
    pub grip: f32,
}

#[derive(Clone, Copy, Debug)]
pub struct Haptic {
    pub left: bool,
    pub duration: f32,
    pub frequency: f32,
    pub amplitude: f32,
}

#[derive(Clone, Copy)]
pub struct Snapshot {
    pub hmd: Pose,
    pub controllers: [Pose; 2],
    pub buttons: [Buttons; 2],
    pub ipd: f32,
    pub render: u32,
    pub hz: u32,
    pub bitrate: u32,
    updated: Instant,
}

impl Snapshot {
    fn release(&mut self) {
        for c in &mut self.controllers {
            c.active = false;
        }
        self.buttons = [Buttons::default(); 2];
    }
}

pub struct VrTrackingHub {
    state: RwLock<Snapshot>,
    pub notify: Notify,
}

impl VrTrackingHub {
    pub fn new(render: u32, hz: u32, bitrate: u32) -> Arc<Self> {
        Arc::new(Self {
            state: RwLock::new(Snapshot {
                hmd: Pose {
                    orientation: [0., 0., 0., 1.],
                    position: [0., 1.6, 0.],
                    ..Pose::default()
                },
                controllers: [Pose::default(); 2],
                buttons: [Buttons::default(); 2],
                ipd: 0.064,
                render,
                hz,
                bitrate,
                updated: Instant::now(),
            }),
            notify: Notify::new(),
        })
    }

    pub fn snapshot(&self) -> Snapshot {
        let mut frame = *self.state.read().unwrap();
        if frame.updated.elapsed() > Duration::from_millis(500) {
            frame.release();
        }
        frame
    }

    pub fn publish(&self, poses: [Pose; 3], buttons: [Buttons; 2], ipd: f32) {
        let [head, left, right] = poses;
        let mut frame = self.state.write().unwrap();
        frame.hmd = head;
        frame.controllers = [left, right];
        frame.buttons = buttons;
        frame.ipd = ipd;
        frame.updated = Instant::now();
        drop(frame);
        self.notify.notify_one();
    }

    pub fn reset_tracking_inputs(&self) {
        self.state.write().unwrap().release();
        self.notify.notify_one();
    }
}

#[test]
fn disconnected_and_stale_buttons_are_released() {
    let hub = VrTrackingHub::new(1920, 72, 45000);
    hub.publish(
        [Pose {
            active: true,
            ..Pose::default()
        }; 3],
        [Buttons {
            state: 3,
            ..Buttons::default()
        }; 2],
        0.063,
    );
    assert_eq!(hub.snapshot().buttons[0].state, 3);
    hub.state.write().unwrap().updated -= Duration::from_millis(501);
    let expired = hub.snapshot();
    assert!(expired.hmd.active && !expired.controllers[1].active);
    assert_eq!(expired.buttons[0].state, 0);
    hub.reset_tracking_inputs();
    assert_eq!(hub.state.read().unwrap().buttons[0].state, 0);
}

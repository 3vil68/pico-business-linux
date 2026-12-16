//! IPC bridge to the native SteamVR Linux OpenVR Direct Mode driver.
//!
//! Uses `$HOME/.local/share/pico-connect-linux/` so both NixOS host processes and Steam's
//! bubblewrap FHS / `uu-netns` sandbox share the exact same path sockets and shared memory files:
//! - `vr-bridge.sock`: binary datagram/framed Unix path socket for 6DoF poses, controller inputs,
//!   FOV/IPD -> `vrserver`, and haptic vibrations <- `vrserver`.
//! - `vr-frames.shm`: a single stereo frame and its render pose, published together
//!   by the direct-mode driver using a sequence counter for VA-API / FFmpeg.

use std::fs::OpenOptions;
use std::os::unix::fs::MetadataExt;
use std::path::PathBuf;
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Duration;

use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::UnixListener;
use tokio::sync::{broadcast, watch};
use tracing::{debug, info, warn};

use crate::vr::session::{Haptic, VrTrackingHub};
pub const BRIDGE_MAGIC: u32 = 0x5049_434F; // "PICO"
pub const BRIDGE_VERSION: u32 = 10;
pub const SHM_MAGIC: u32 = 0x5056_4B46; // "PVKF" (PICO Vulkan Frame)
const SHM_RENDER_POSE_VERSION: u32 = 2;
/// 256 MiB stereo RGBA8 frame slot (supports up to 5792x5792 per eye raw, plus GPU blit-downscale
/// inside `driver_pico_linux.so` for even higher 6xxx/8xxx SteamVR supersampled swapchains).
pub const SHM_SLOT_CAPACITY: usize = 256 * 1024 * 1024;
pub const SHM_HEADER_SIZE: usize = 128;
pub const SHM_TOTAL_SIZE: usize = SHM_HEADER_SIZE + SHM_SLOT_CAPACITY;

/// Shared data directory accessible from both NixOS host and SteamVR's bubblewrap container.
pub fn pico_data_dir() -> PathBuf {
    let home = std::env::var("HOME").unwrap_or_else(|_| "/tmp".to_string());
    let dir = PathBuf::from(home).join(".local/share/pico-connect-linux");
    let _ = std::fs::create_dir_all(&dir);
    dir
}

pub fn bridge_socket_path() -> PathBuf {
    pico_data_dir().join("vr-bridge.sock")
}

pub fn shm_frame_path() -> PathBuf {
    pico_data_dir().join("vr-frames.shm")
}

/// Binary tracking packet sent from Rust server -> C++ `driver_pico_linux.so` over `vr-bridge.sock` (2032 bytes).
#[repr(C)]
#[derive(Debug, Clone, Copy)]
pub struct BridgeTrackingPacket {
    pub magic: u32,
    pub version: u32,
    pub timestamp_ns: i64,
    // HMD pose
    pub hmd_active: u32,
    pub hmd_pos: [f32; 3],
    pub hmd_rot: [f32; 4], // x, y, z, w
    pub hmd_lin_vel: [f32; 3],
    pub hmd_ang_vel: [f32; 3],
    // Display & optics
    pub ipd: f32,
    pub refresh_rate: f32,
    pub eye_width: u32,
    pub eye_height: u32,
    pub reserved_display: [u32; 2],
    // Driver ABI value 5 selects Business Streaming 1.2.10.
    pub enc_codec: u32,
    pub enc_bitrate_kbps: u32,
    pub enc_force_idr_seq: u32,
    pub reserved_control: u32,
    pub centre: [f32; 4],
    pub left_fov: [f32; 4],  // left, right, up, down (tan or rad)
    pub right_fov: [f32; 4], // left, right, up, down
    // Left controller
    pub left_active: u32,
    pub left_pos: [f32; 3],
    pub left_rot: [f32; 4],
    pub left_lin_vel: [f32; 3],
    pub left_ang_vel: [f32; 3],
    pub left_buttons: u32,
    pub left_joy_x: f32,
    pub left_joy_y: f32,
    pub left_trigger: f32,
    pub left_grip: f32,
    // Right controller
    pub right_active: u32,
    pub right_pos: [f32; 3],
    pub right_rot: [f32; 4],
    pub right_lin_vel: [f32; 3],
    pub right_ang_vel: [f32; 3],
    pub right_buttons: u32,
    pub right_joy_x: f32,
    pub right_joy_y: f32,
    pub right_trigger: f32,
    pub right_grip: f32,
    // Driver ABI v10 has unused extension space before the battery fields.
    pub reserved_extension: [u8; 1648],
    // Battery levels in [0.0, 1.0] for the headset and the controllers.
    pub hmd_battery: f32,
    pub left_battery: f32,
    pub right_battery: f32,
    pub battery_pad: u32,
    // Controller linear acceleration (m/s^2), filled into the SteamVR pose like the official driver.
    pub left_lin_acc: [f32; 3],
    pub right_lin_acc: [f32; 3],
    pub reserved_direction: [u32; 4],
    pub hmd_lin_acc: [f32; 3],
    pub reserved: u32,
}

const _: () = assert!(std::mem::size_of::<BridgeTrackingPacket>() == 2032);
const _: () = assert!(std::mem::offset_of!(BridgeTrackingPacket, hmd_lin_acc) == 2016);
const _: () = assert!(std::mem::offset_of!(BridgeTrackingPacket, hmd_battery) == 1960);

/// Binary haptic feedback packet sent from C++ `driver_pico_linux.so` -> Rust server.
#[repr(C)]
#[derive(Debug, Clone, Copy, Default)]
pub struct BridgeHapticPacket {
    pub magic: u32,
    pub side: u32, // 1 = Left, 2 = Right
    pub amplitude: f32,
    pub duration: f32,
    pub frequency: f32,
}

/// Shared memory header at offset 0 of `vr-frames.shm` (128 bytes, matches `driver_pico_linux.cpp`).
#[repr(C)]
pub struct ShmFrameHeader {
    pub magic: u32,
    pub version: u32,
    pub seq: AtomicU64, // Even = stable, Odd = writer in progress (seqlock)
    pub width: u32,
    pub height: u32,
    pub stride: u32,
    pub format: u32, // 1 = RGBA8, 2 = BGRA8
    pub timestamp_ns: i64,
    pub reserved_center: [f32; 4],
    pub pose_ts_ns: i64,
    pub orientation: [f32; 4],
    pub position: [f32; 3],
    pub _reserved: [u8; 36],
}

const _: () = assert!(std::mem::size_of::<ShmFrameHeader>() == SHM_HEADER_SIZE);
const _: () = assert!(std::mem::offset_of!(ShmFrameHeader, pose_ts_ns) == 56);
const _: () = assert!(std::mem::offset_of!(ShmFrameHeader, orientation) == 64);
const _: () = assert!(std::mem::offset_of!(ShmFrameHeader, position) == 80);

/// Render pose for both eyes of one SHM frame. The timestamp is in the HMD
/// clock domain and must never be replaced with the host's capture timestamp.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ShmRenderPose {
    pub timestamp_ns: i64,
    pub orientation: [f32; 4],
    pub position: [f32; 3],
}

impl ShmRenderPose {
    fn is_valid(self) -> bool {
        let norm_sq: f32 = self.orientation.iter().map(|x| x * x).sum();
        self.timestamp_ns > 0
            && (0.95..=1.05).contains(&norm_sq)
            && self.position.iter().all(|x| x.is_finite())
    }
}

/// Spawn the binary Unix socket bridge server talking to `driver_pico_linux.so` inside `vrserver`.
pub fn spawn_steamvr_driver_bridge(
    hub: Arc<VrTrackingHub>,
    haptic_tx: broadcast::Sender<Haptic>,
    driver_connected_tx: watch::Sender<bool>,
    mut stop_rx: watch::Receiver<bool>,
) {
    tokio::spawn(async move {
        let sock_path = bridge_socket_path();
        let _ = std::fs::remove_file(&sock_path);
        let listener = match UnixListener::bind(&sock_path) {
            Ok(l) => l,
            Err(e) => {
                warn!(path = %sock_path.display(), "failed to bind SteamVR driver bridge socket: {e}");
                return;
            }
        };
        let bound_id = std::fs::metadata(&sock_path)
            .ok()
            .map(|m| (m.dev(), m.ino()));
        info!(path = %sock_path.display(), "SteamVR OpenVR driver bridge socket listening");

        let conn_gen = Arc::new(AtomicU64::new(0));

        loop {
            tokio::select! {
                res = stop_rx.changed() => {
                    if res.is_err() || *stop_rx.borrow() {
                        break;
                    }
                }
                accept_res = listener.accept() => {
                    match accept_res {
                        Ok((stream, _)) => {
                            let my_gen = conn_gen.fetch_add(1, Ordering::AcqRel) + 1;
                            info!(gen = my_gen, "SteamVR driver_pico_linux.so connected!");
                            let _ = driver_connected_tx.send(true);
                            let hub_c = Arc::clone(&hub);
                            let hap_c = haptic_tx.clone();
                            let conn_tx = driver_connected_tx.clone();
                            let gen_c = Arc::clone(&conn_gen);
                            let mut conn_stop = stop_rx.clone();

                            tokio::spawn(async move {
                                let (mut reader, mut writer) = stream.into_split();
                                // Reader task: receive haptic vibration commands from SteamVR
                                let h_reader = tokio::spawn(async move {
                                    let mut buf = [0u8; std::mem::size_of::<BridgeHapticPacket>()];
                                    while reader.read_exact(&mut buf).await.is_ok() {
                                        let pkt: BridgeHapticPacket =
                                            unsafe { std::ptr::read_unaligned(buf.as_ptr() as *const _) };
                                        if pkt.magic == BRIDGE_MAGIC && matches!(pkt.side,1|2) {
                                            let _ = hap_c.send(Haptic {
                                                left:pkt.side==1,
                                                amplitude: pkt.amplitude,
                                                duration: pkt.duration,
                                                frequency: pkt.frequency,
                                            });
                                        }
                                    }
                                });

                                // Writer task: event-driven zero-delay push on every HMD pose /
                                // controller / FOV / IDR update (50ms keepalive when idle).
                                // Eliminates 120Hz/90Hz async polling beat-frequency jitter!
                                let notify=&hub_c.notify;
                                let mut first_send = true;
                                loop {
                                    if !first_send {
                                        tokio::select! {
                                            res = conn_stop.changed() => {
                                                if res.is_err() || *conn_stop.borrow() {
                                                    break;
                                                }
                                            }
                                            _ = notify.notified() => {}
                                            _ = tokio::time::sleep(Duration::from_millis(50)) => {}
                                        }
                                    } else {
                                        first_send = false;
                                    }
                                    {
                                        let snap = hub_c.snapshot();
                                        // The official driver's controller origin (render models and bindings expect it).
                                        let (mut left_pos, mut left_rot) = (snap.controllers[0].position, snap.controllers[0].orientation);
                                        let (mut right_pos, mut right_rot) = (snap.controllers[1].position, snap.controllers[1].orientation);
                                        crate::vr::controller_offset::apply(true, &mut left_pos, &mut left_rot);
                                        crate::vr::controller_offset::apply(false, &mut right_pos, &mut right_rot);
                                        let half=47.5f32.to_radians();
                                        let pkt = BridgeTrackingPacket {
                                            magic: BRIDGE_MAGIC,
                                            version: BRIDGE_VERSION,
                                            timestamp_ns: snap.hmd.timestamp_ns,
                                            hmd_active: u32::from(snap.hmd.active),
                                            hmd_pos: snap.hmd.position,
                                            hmd_rot: snap.hmd.orientation,
                                            hmd_lin_vel: snap.hmd.linear_velocity,
                                            hmd_ang_vel: snap.hmd.angular_velocity,
                                            ipd: snap.ipd,
                                            refresh_rate: snap.hz as f32,
                                            eye_width: snap.render,
                                            eye_height: snap.render,
                                            reserved_display:[0;2],
                                            enc_codec:5,
                                            enc_bitrate_kbps:snap.bitrate/2,
                                            enc_force_idr_seq:1,
                                            reserved_control:0,
                                            centre:[0.5;4],
                                            left_fov:[-half,half,half,-half],
                                            right_fov:[-half,half,half,-half],
                                            left_active: u32::from(snap.controllers[0].active),
                                            left_pos,
                                            left_rot,
                                            left_lin_vel: snap.controllers[0].linear_velocity,
                                            left_ang_vel: snap.controllers[0].angular_velocity,
                                            left_buttons: snap.buttons[0].state,
                                            left_joy_x: snap.buttons[0].joystick_x,
                                            left_joy_y: snap.buttons[0].joystick_y,
                                            left_trigger: snap.buttons[0].trigger,
                                            left_grip: snap.buttons[0].grip,
                                            right_active: u32::from(snap.controllers[1].active),
                                            right_pos,
                                            right_rot,
                                            right_lin_vel: snap.controllers[1].linear_velocity,
                                            right_ang_vel: snap.controllers[1].angular_velocity,
                                            right_buttons: snap.buttons[1].state,
                                            right_joy_x: snap.buttons[1].joystick_x,
                                            right_joy_y: snap.buttons[1].joystick_y,
                                            right_trigger: snap.buttons[1].trigger,
                                            right_grip: snap.buttons[1].grip,
                                            reserved_extension:[0;1648],
                                            // Battery status is received by the GUI separately.
                                            hmd_battery: f32::NAN,
                                            left_battery:f32::NAN,
                                            right_battery:f32::NAN,
                                            battery_pad: 0,
                                            left_lin_acc: snap.controllers[0].linear_acceleration,
                                            right_lin_acc: snap.controllers[1].linear_acceleration,
                                            hmd_lin_acc: snap.hmd.linear_acceleration,
                                            reserved: 0,
                                            reserved_direction:[0;4],
                                        };
                                        let bytes = unsafe {
                                            std::slice::from_raw_parts(
                                                (&pkt as *const BridgeTrackingPacket) as *const u8,
                                                std::mem::size_of::<BridgeTrackingPacket>(),
                                            )
                                        };
                                        if writer.write_all(bytes).await.is_err() {
                                            break;
                                        }
                                    }
                                }

                                h_reader.abort();
                                if gen_c.load(Ordering::Acquire) == my_gen {
                                    let _ = conn_tx.send(false);
                                }
                                info!(gen = my_gen, "SteamVR driver_pico_linux.so disconnected");
                            });
                        }
                        Err(e) => {
                            debug!("SteamVR bridge accept error: {e}");
                            break;
                        }
                    }
                }
            }
        }
        let _ = driver_connected_tx.send(false);
        if let Some(id) = bound_id
            && std::fs::metadata(&sock_path)
                .ok()
                .map(|m| (m.dev(), m.ino()))
                == Some(id)
        {
            let _ = std::fs::remove_file(&sock_path);
        }
        debug!("SteamVR driver bridge stopped");
    });
}

/// Memory-mapped reader for Vulkan captured SteamVR stereo frames (`vr-frames.shm`).
pub struct SteamVrShmReader {
    ptr: *mut u8,
    len: usize,
    last_seq: u64,
}

unsafe impl Send for SteamVrShmReader {}

/// Stereo RGBA, host capture time and optionally the original render pose.
pub type StereoRgba = (Vec<u8>, Vec<u8>, i64, Option<ShmRenderPose>);

impl SteamVrShmReader {
    /// Sequence observed at attach or at the last successful frame read.
    pub(crate) fn last_sequence(&self) -> u64 {
        self.last_seq
    }

    pub fn open_or_create() -> anyhow::Result<Self> {
        let path = shm_frame_path();
        let file = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .open(&path)?;
        file.set_len(SHM_TOTAL_SIZE as u64)?;
        use std::os::fd::AsRawFd;
        let ptr = unsafe {
            libc::mmap(
                std::ptr::null_mut(),
                SHM_TOTAL_SIZE,
                libc::PROT_READ | libc::PROT_WRITE,
                libc::MAP_SHARED,
                file.as_raw_fd(),
                0,
            )
        };
        if ptr == libc::MAP_FAILED {
            return Err(std::io::Error::last_os_error().into());
        }
        Ok(unsafe { Self::from_mapping(ptr.cast()) })
    }

    /// Takes ownership of a valid SHM_TOTAL_SIZE-byte mmap allocation.
    unsafe fn from_mapping(ptr: *mut u8) -> Self {
        // The file persists across sessions. A pre-existing stable sequence
        // must never be delivered as the first frame of a new connection.
        let last_seq = unsafe { (*ptr.cast::<ShmFrameHeader>()).seq.load(Ordering::Acquire) };
        Self {
            ptr,
            len: SHM_TOTAL_SIZE,
            last_seq,
        }
    }

    #[cfg(test)]
    pub fn try_read_stereo_rgba(&mut self, dst_w: usize, dst_h: usize) -> Option<StereoRgba> {
        self.read_stereo_rgba(dst_w, dst_h, false)
    }

    /// With packed=true a tightly packed RGBA frame is returned as one Vec
    /// in the left slot and an empty right slot. For scaling/conversion or
    /// padded rows the existing two-eye path remains available.
    pub(crate) fn read_stereo_rgba(
        &mut self,
        dst_w: usize,
        dst_h: usize,
        packed: bool,
    ) -> Option<StereoRgba> {
        if dst_w == 0 || dst_h == 0 {
            return None;
        }
        let hdr_ptr = self.ptr as *const ShmFrameHeader;
        let magic = unsafe { std::ptr::read_volatile(&(*hdr_ptr).magic) };
        if magic != SHM_MAGIC {
            return None;
        }
        let seq = unsafe { &(*hdr_ptr).seq };
        for _attempt in 0..8 {
            let seq1 = seq.load(Ordering::Acquire);
            if seq1 == 0 || seq1 == self.last_seq {
                return None;
            }
            if (seq1 & 1) == 1 {
                std::thread::sleep(Duration::from_micros(500));
                continue;
            }
            let src_w = unsafe { std::ptr::read_volatile(&(*hdr_ptr).width) } as usize;
            let src_h = unsafe { std::ptr::read_volatile(&(*hdr_ptr).height) } as usize;
            let stride = unsafe { std::ptr::read_volatile(&(*hdr_ptr).stride) } as usize;
            let format = unsafe { std::ptr::read_volatile(&(*hdr_ptr).format) };
            let ts = unsafe { std::ptr::read_volatile(&(*hdr_ptr).timestamp_ns) };
            // Read the pose inside the same seqlock as the pixel bytes. V1
            // writers leave these fields untouched, possibly retaining V2 data.
            let version = unsafe { std::ptr::read_volatile(&raw const (*hdr_ptr).version) };
            let pose = if version == SHM_RENDER_POSE_VERSION {
                let p = unsafe {
                    ShmRenderPose {
                        timestamp_ns: std::ptr::read_volatile(&raw const (*hdr_ptr).pose_ts_ns),
                        orientation: std::ptr::read_volatile(&raw const (*hdr_ptr).orientation),
                        position: std::ptr::read_volatile(&raw const (*hdr_ptr).position),
                    }
                };
                p.is_valid().then_some(p)
            } else {
                None
            };
            let is_bgra = format == 2;

            if src_w < 4
                || src_h < 4
                || stride < src_w.saturating_mul(4)
                || stride
                    .checked_mul(src_h)
                    .map(|n| n > SHM_SLOT_CAPACITY)
                    .unwrap_or(true)
            {
                return None;
            }

            let pixels = unsafe {
                std::slice::from_raw_parts(self.ptr.add(SHM_HEADER_SIZE), stride * src_h)
            };
            let eye_src_w = src_w / 2;
            let row_bytes = dst_w * 4;
            if packed && src_w == dst_w * 2 && src_h == dst_h && !is_bgra && stride == row_bytes * 2
            {
                let sbs = pixels.to_vec();
                std::sync::atomic::fence(Ordering::Acquire);
                if seq.load(Ordering::Acquire) == seq1 {
                    self.last_seq = seq1;
                    return Some((sbs, Vec::new(), ts, pose));
                }
                continue;
            }
            let mut left = vec![0u8; row_bytes * dst_h];
            let mut right = vec![0u8; row_bytes * dst_h];

            if eye_src_w == dst_w && src_h == dst_h && !is_bgra {
                for y in 0..dst_h {
                    let s_off = y * stride;
                    let d_off = y * row_bytes;
                    left[d_off..d_off + row_bytes]
                        .copy_from_slice(&pixels[s_off..s_off + row_bytes]);
                    right[d_off..d_off + row_bytes]
                        .copy_from_slice(&pixels[s_off + row_bytes..s_off + row_bytes * 2]);
                }
            } else {
                for dy in 0..dst_h {
                    let sy = (dy * src_h) / dst_h;
                    let row = &pixels[sy * stride..sy * stride + src_w * 4];
                    let d_row = dy * row_bytes;
                    for dx in 0..dst_w {
                        let sx_l = (dx * eye_src_w) / dst_w;
                        let sx_r = eye_src_w + sx_l;
                        let pl = sx_l * 4;
                        let pr = sx_r * 4;
                        let d = d_row + dx * 4;
                        if is_bgra {
                            left[d] = row[pl + 2];
                            left[d + 1] = row[pl + 1];
                            left[d + 2] = row[pl];
                            left[d + 3] = 255;
                            right[d] = row[pr + 2];
                            right[d + 1] = row[pr + 1];
                            right[d + 2] = row[pr];
                            right[d + 3] = 255;
                        } else {
                            left[d..d + 4].copy_from_slice(&row[pl..pl + 4]);
                            right[d..d + 4].copy_from_slice(&row[pr..pr + 4]);
                        }
                    }
                }
            }

            std::sync::atomic::fence(Ordering::Acquire);
            let seq2 = seq.load(Ordering::Acquire);
            if seq1 == seq2 {
                self.last_seq = seq1;
                return Some((left, right, ts, pose));
            }
        }
        None
    }
}

impl Drop for SteamVrShmReader {
    fn drop(&mut self) {
        unsafe {
            libc::munmap(self.ptr as *mut libc::c_void, self.len);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bridge_abi_struct_sizes_match_cpp() {
        assert_eq!(std::mem::size_of::<BridgeTrackingPacket>(), 2032);
        assert_eq!(std::mem::size_of::<BridgeHapticPacket>(), 20);
        assert_eq!(std::mem::size_of::<ShmFrameHeader>(), 128);
    }

    #[test]
    fn shm_pairs_pixels_and_render_pose_and_skips_stale_frames() {
        // A private anonymous mapping avoids touching the active user's SHM.
        let ptr = unsafe {
            libc::mmap(
                std::ptr::null_mut(),
                SHM_TOTAL_SIZE,
                libc::PROT_READ | libc::PROT_WRITE,
                libc::MAP_PRIVATE | libc::MAP_ANONYMOUS,
                -1,
                0,
            )
        };
        assert_ne!(ptr, libc::MAP_FAILED);
        let hdr = ptr.cast::<ShmFrameHeader>();
        let pose = ShmRenderPose {
            timestamp_ns: 12_345_678,
            orientation: [0.0, 0.6, 0.0, 0.8],
            position: [1.5, 1.0, 0.25],
        };
        unsafe {
            (*hdr).magic = SHM_MAGIC;
            (*hdr).version = 2;
            (*hdr).width = 4;
            (*hdr).height = 4;
            (*hdr).stride = 16;
            (*hdr).format = 1;
            (*hdr).timestamp_ns = 42_000_000;
            (*hdr).pose_ts_ns = pose.timestamp_ns;
            (*hdr).orientation = pose.orientation;
            (*hdr).position = pose.position;
            for i in 0..64 {
                ptr.cast::<u8>().add(SHM_HEADER_SIZE + i).write(i as u8);
            }
            (*hdr).seq.store(8, Ordering::Release);
        }
        let mut reader = unsafe { SteamVrShmReader::from_mapping(ptr.cast()) };
        assert!(reader.try_read_stereo_rgba(2, 4).is_none());
        assert_eq!(reader.last_sequence(), 8);
        unsafe { (*hdr).seq.store(10, Ordering::Release) };
        let (left, right, capture, render) = reader.try_read_stereo_rgba(2, 4).unwrap();
        assert_eq!(reader.last_sequence(), 10);
        assert_eq!(&left[..8], &[0, 1, 2, 3, 4, 5, 6, 7]);
        assert_eq!(&right[24..], &[56, 57, 58, 59, 60, 61, 62, 63]);
        assert_eq!(capture, 42_000_000);
        assert_eq!(render, Some(pose));
        assert!(reader.try_read_stereo_rgba(2, 4).is_none());

        // V1 may leave plausible-looking pose values behind in reserved bytes.
        unsafe {
            (*hdr).version = 1;
            (*hdr).seq.store(12, Ordering::Release);
        }
        assert_eq!(reader.try_read_stereo_rgba(2, 4).unwrap().3, None);
        unsafe {
            (*hdr).version = 2;
            (*hdr).seq.store(13, Ordering::Release);
            (*hdr).seq.store(14, Ordering::Release);
        }
        let (packed, right, _, render) = reader.read_stereo_rgba(2, 4, true).unwrap();
        assert_eq!(reader.last_sequence(), 14);
        assert_eq!(packed, (0..64u8).collect::<Vec<_>>());
        assert!(right.is_empty());
        assert_eq!(render, Some(pose));
        unsafe {
            (*hdr).version = 2;
            (*hdr).pose_ts_ns = 0;
            (*hdr).seq.store(16, Ordering::Release);
        }
        assert_eq!(reader.try_read_stereo_rgba(2, 4).unwrap().3, None);
        assert!(
            !ShmRenderPose {
                orientation: [0.0; 4],
                ..pose
            }
            .is_valid()
        );
        assert!(
            !ShmRenderPose {
                position: [f32::NAN; 3],
                ..pose
            }
            .is_valid()
        );
    }
}

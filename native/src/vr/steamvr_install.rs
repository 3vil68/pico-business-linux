//! Register the LinuxVR driver with SteamVR for the current user.
// SPDX-License-Identifier: AGPL-3.0-or-later
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};

use anyhow::{Context, Result};
use tracing::{info, warn};

use super::steamvr_bridge::pico_data_dir;

fn home_dir() -> PathBuf {
    PathBuf::from(std::env::var("HOME").unwrap_or_else(|_| "/tmp".to_string()))
}

pub fn openvr_paths_file() -> PathBuf {
    home_dir().join(".config/openvr/openvrpaths.vrpath")
}

pub fn installed_driver_dir() -> PathBuf {
    pico_data_dir().join("driver")
}

pub fn driver_config_path() -> PathBuf {
    pico_data_dir().join("driver-config.txt")
}

pub fn write_driver_config(size: u32, fps: u32) -> Result<()> {
    anyhow::ensure!(
        matches!(size, 1664 | 1920 | 2160 | 2560) && matches!(fps, 72 | 90),
        "Unsupported display profile"
    );
    let path = driver_config_path();
    static TMP_SEQ: AtomicU64 = AtomicU64::new(0);
    let seq = TMP_SEQ.fetch_add(1, Ordering::Relaxed);
    let tmp = path.with_file_name(format!("driver-config.{}.{}.tmp", std::process::id(), seq));
    let body = format!("width={size}\nheight={size}\nfps={fps}\ndp_mode=0\ndp_rotation=0\n");
    if let Err(e) = fs::write(&tmp, body) {
        let _ = fs::remove_file(&tmp);
        return Err(e.into());
    }
    if let Err(e) = fs::rename(&tmp, &path) {
        let _ = fs::remove_file(&tmp);
        return Err(e.into());
    }
    Ok(())
}

/// The headset model name the SteamVR driver reports (`Prop_ModelNumber_String`).
pub fn headset_model_path() -> PathBuf {
    pico_data_dir().join("headset-model.txt")
}

pub fn write_headset_model(name: &str) -> Result<()> {
    let path = headset_model_path();
    if let Some(dir) = path.parent() {
        fs::create_dir_all(dir)?;
    }
    let tmp = path.with_extension("txt.tmp");
    fs::write(&tmp, format!("{name}\n"))?;
    fs::rename(&tmp, &path)?;
    Ok(())
}

/// Locate pre-built C++ driver `.so` via `PICO_CONNECT_DRIVER_DIR`, Nix package `share/`/`lib/`,
/// next to current executable, or in `./steamvr-driver/build/`.
pub fn find_built_so(filename: &str) -> Option<PathBuf> {
    let mut candidates = Vec::new();
    if let Ok(env_dir) = std::env::var("PICO_CONNECT_DRIVER_DIR")
        && !env_dir.is_empty()
    {
        candidates.push(PathBuf::from(env_dir).join(filename));
    }
    if let Ok(exe) = std::env::current_exe()
        && let Some(dir) = exe.parent()
    {
        candidates.push(dir.join(filename));
        candidates.push(dir.join("../share/pico-connect-linux").join(filename));
        candidates.push(dir.join("../lib/pico-connect-linux").join(filename));
        candidates.push(dir.join("../steamvr-driver/build").join(filename));
        candidates.push(dir.join("../../steamvr-driver/build").join(filename));
    }
    candidates.push(PathBuf::from("steamvr-driver/build").join(filename));
    candidates.push(pico_data_dir().join(filename));
    candidates.into_iter().find(|p| p.exists())
}

/// Copy a `.so` file (which may come from a read-only `/nix/store` path) into a writable destination.
fn copy_writable_so(src: &Path, dst: &Path) -> Result<()> {
    let tmp = dst.with_extension(format!("tmp-{}", std::process::id()));
    fs::copy(src, &tmp).with_context(|| format!("copying {}", src.display()))?;
    fs::rename(&tmp, dst)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(dst, fs::Permissions::from_mode(0o755));
    }
    Ok(())
}

fn save_paths(path: &Path, root: &serde_json::Value) -> Result<()> {
    let tmp = path.with_extension(format!("pbs-{}", std::process::id()));
    fs::write(&tmp, serde_json::to_string_pretty(root)?)?;
    if let Err(e) = fs::rename(&tmp, path) {
        let _ = fs::remove_file(tmp);
        return Err(e.into());
    }
    Ok(())
}

pub fn install_and_register_steamvr() -> Result<String> {
    let driver_dir = installed_driver_dir();
    let bin_dir = driver_dir.join("bin/linux64");
    let input_dir = driver_dir.join("resources/input");
    let settings_dir = driver_dir.join("resources/settings");

    fs::create_dir_all(&bin_dir)?;
    fs::create_dir_all(&input_dir)?;
    fs::create_dir_all(&settings_dir)?;

    let src_driver = find_built_so("driver_pico_linux.so").ok_or_else(|| {
        anyhow::anyhow!("driver_pico_linux.so not found; run `./steamvr-driver/build.sh` first")
    })?;
    copy_writable_so(&src_driver, &bin_dir.join("driver_pico_linux.so"))?;

    // Write driver.vrdrivermanifest
    fs::write(
        driver_dir.join("driver.vrdrivermanifest"),
        r#"{
  "alwaysActivate": true,
  "name": "pico_linux",
  "directory": "",
  "resourceOnly": false,
  "hmd_presence": []
}
"#,
    )?;

    // Write default.vrsettings
    fs::write(
        settings_dir.join("default.vrsettings"),
        r#"{
  "driver_pico_linux": {
    "enable": true,
    "loadPriority": 100
  }
}
"#,
    )?;

    // Install OpenVR controller bindings.
    ensure_driver_input_profiles()?;

    // Register in ~/.config/openvr/openvrpaths.vrpath (preserving existing entries!)
    register_driver_in_openvrpaths(&driver_dir)?;

    info!(dir = %driver_dir.display(), "installed & registered PICO Linux SteamVR driver");
    Ok("SteamVR driver installed and registered (Direct Mode)".to_string())
}

/// Unregister driver from `openvrpaths.vrpath`.
pub fn unregister_steamvr() -> Result<String> {
    let driver_dir = installed_driver_dir();
    let driver_str = driver_dir.to_string_lossy().to_string();
    let vrpath = openvr_paths_file();
    if vrpath.exists() {
        let txt = fs::read_to_string(&vrpath)?;
        let mut v: serde_json::Value = serde_json::from_str(&txt)?;
        if let Some(arr) = v.get_mut("external_drivers").and_then(|x| x.as_array_mut()) {
            arr.retain(|item| item.as_str() != Some(driver_str.as_str()));
        }
        save_paths(&vrpath, &v)?;
    }
    // Preserve any user-installed Vulkan layers.
    Ok("Unregistered SteamVR driver".to_string())
}

fn register_driver_in_openvrpaths(driver_dir: &Path) -> Result<()> {
    let vrpath = openvr_paths_file();
    if let Some(parent) = vrpath.parent() {
        fs::create_dir_all(parent)?;
    }

    let mut root = if vrpath.exists() {
        let raw = fs::read_to_string(&vrpath)?;
        let backup = vrpath.with_extension("vrpath.pico-backup");
        if !backup.exists() {
            let _ = fs::write(&backup, &raw);
        }
        serde_json::from_str::<serde_json::Value>(&raw)?
    } else {
        serde_json::json!({
            "config": [home_dir().join(".local/share/Steam/config").to_string_lossy()],
            "external_drivers": [],
            "jsonid": "vrpathreg",
            "log": [home_dir().join(".local/share/Steam/logs").to_string_lossy()],
            "runtime": [home_dir().join(".local/share/Steam/steamapps/common/SteamVR").to_string_lossy()],
            "version": 1
        })
    };

    let driver_str = driver_dir.to_string_lossy().to_string();
    let arr = root
        .as_object_mut()
        .context("openvrpaths root not object")?
        .entry("external_drivers")
        .or_insert_with(|| serde_json::json!([]));
    if arr.is_null() {
        *arr = serde_json::json!([]);
    }
    let list = arr
        .as_array_mut()
        .context("external_drivers is not an array or null")?;
    if !list.iter().any(|x| x.as_str() == Some(driver_str.as_str())) {
        list.push(serde_json::Value::String(driver_str));
    }

    save_paths(&vrpath, &root)?;
    Ok(())
}

pub fn ensure_driver_input_profiles() -> Result<()> {
    let input_dir = installed_driver_dir().join("resources/input");
    fs::create_dir_all(&input_dir)?;
    fs::write(
        input_dir.join("pico_controller_profile.json"),
        PICO_CONTROLLER_PROFILE_JSON,
    )?;
    fs::write(
        input_dir.join("pico_controller_remapping.json"),
        PICO_CONTROLLER_REMAPPING_JSON,
    )?;
    fs::write(
        input_dir.join("vrcompositor_bindings_pico_controller.json"),
        PICO_CONTROLLER_VRCOMPOSITOR_BINDINGS_JSON,
    )?;
    fs::write(
        input_dir.join("legacy_bindings_pico_controller.json"),
        PICO_CONTROLLER_LEGACY_BINDINGS_JSON,
    )?;
    if let Err(e) = ensure_controller_render_models() {
        warn!("controller render models not set up (using the Steam Link ones): {e:#}");
    }
    Ok(())
}

/// The official PICO driver's `tip` (aim) component for its PICO 4S / 4 Ultra controller
/// models (`pico_4s_{left,right}controller.json`): origin and `rotate_xyz` in degrees. The Steam
/// Link models share the official geometry but aim ~12 degrees off in yaw.
const OFFICIAL_CONTROLLER_TIP: [(&str, [f64; 3], [f64; 3]); 2] = [
    ("left", [0.0, -0.022, 0.02], [-30.082, 3.8, 0.0]),
    ("right", [0.0, -0.025, 0.02], [-29.282, -4.0, 0.0]),
];

/// SteamVR's install directory (from `openvrpaths.vrpath`, else Steam's default library).
fn steamvr_runtime_dir() -> PathBuf {
    fs::read_to_string(openvr_paths_file())
        .ok()
        .and_then(|t| serde_json::from_str::<serde_json::Value>(&t).ok())
        .and_then(|v| {
            v.get("runtime")?
                .as_array()?
                .iter()
                .filter_map(|p| p.as_str().map(PathBuf::from))
                .find(|p| p.exists())
        })
        .unwrap_or_else(|| home_dir().join(".local/share/Steam/steamapps/common/SteamVR"))
}

/// `pico_linux_controller_{left,right}`: the Steam Link PICO 4 Ultra controller model (meshes
/// and textures symlinked from the local SteamVR install, nothing copied or shipped) with the
/// official driver's `tip` pose, so laser pointers and aim follow the official orientation.
pub fn ensure_controller_render_models() -> Result<()> {
    let src_root = steamvr_runtime_dir().join("drivers/vrlink/resources/rendermodels");
    let dst_root = installed_driver_dir().join("resources/rendermodels");
    for (side, origin, rotate) in OFFICIAL_CONTROLLER_TIP {
        let src = src_root.join(format!("pico_4_ultra_controller_{side}"));
        let src_json = src.join(format!("pico_4_ultra_controller_{side}.json"));
        let name = format!("pico_linux_controller_{side}");
        let dst = dst_root.join(&name);
        let raw = fs::read_to_string(&src_json)
            .with_context(|| format!("reading {}", src_json.display()))?;
        let mut model: serde_json::Value = serde_json::from_str(&raw)
            .with_context(|| format!("parsing {}", src_json.display()))?;
        let tip = model
            .pointer_mut("/components/tip")
            .and_then(|t| t.as_object_mut())
            .context("no tip component")?;
        tip.insert(
            "component_local".into(),
            serde_json::json!({ "origin": origin, "rotate_xyz": rotate }),
        );
        let _ = fs::remove_dir_all(&dst);
        fs::create_dir_all(&dst)?;
        for entry in fs::read_dir(&src)? {
            let path = entry?.path();
            if path == src_json {
                continue;
            }
            if let Some(file) = path.file_name() {
                std::os::unix::fs::symlink(&path, dst.join(file))?;
            }
        }
        fs::write(
            dst.join(format!("{name}.json")),
            serde_json::to_string_pretty(&model)?,
        )?;
    }
    Ok(())
}

const PICO_CONTROLLER_PROFILE_JSON: &str = r#"{
  "jsonid": "input_profile",
  "controller_type": "pico_controller",
  "device_class": "TrackedDeviceClass_Controller",
  "resource_root": "pico_linux",
  "driver_name": "pico_linux",
  "legacy_binding": "{pico_linux}/input/legacy_bindings_pico_controller.json",
  "remapping": "{pico_linux}/input/pico_controller_remapping.json",
  "input_bindingui_mode": "controller_handed",
  "should_show_binding_errors": true,
  "input_bindingui_left": {
    "image": "{vrlink}/icons/pico4ultracontroller_left.svg"
  },
  "input_bindingui_right": {
    "image": "{vrlink}/icons/pico4ultracontroller_right.svg"
  },
  "input_source": {
    "/input/a": { "type": "button", "binding_image_point": [27, 35], "side": "right", "click": true, "touch": true, "order": 1 },
    "/input/b": { "type": "button", "binding_image_point": [20, 23], "side": "right", "click": true, "touch": true, "order": 2 },
    "/input/x": { "type": "button", "binding_image_point": [34, 33], "side": "left", "click": true, "touch": true, "order": 3 },
    "/input/y": { "type": "button", "binding_image_point": [25, 23], "side": "left", "click": true, "touch": true, "order": 4 },
    "/input/system": { "type": "button", "binding_image_point": [55, 33], "click": true, "touch": true, "order": 5 },
    "/input/trigger": { "type": "trigger", "binding_image_point": [37, 6], "value": true, "click": true, "touch": true, "order": 6 },
    "/input/grip": { "type": "trigger", "binding_image_point": [20, 53], "value": true, "click": true, "touch": true, "order": 7 },
    "/input/joystick": { "type": "joystick", "binding_image_point": [42, 18], "click": true, "touch": true, "order": 8 },
    "/input/thumbrest": { "type": "button", "binding_image_point": [35, 15], "touch": true, "order": 9 },
    "/input/skeleton/left": { "type": "skeleton", "binding_image_point": [25, 25], "skeleton": "/skeleton/hand/left", "side": "left", "order": 10 },
    "/input/skeleton/right": { "type": "skeleton", "binding_image_point": [25, 25], "skeleton": "/skeleton/hand/right", "side": "right", "order": 11 },
    "/pose/raw": { "type": "pose", "binding_image_point": [25, 25] },
    "/pose/base": { "type": "pose", "binding_image_point": [25, 25] },
    "/pose/handgrip": { "type": "pose", "binding_image_point": [25, 25] },
    "/pose/tip": { "type": "pose", "binding_image_point": [25, 25] },
    "/pose/openxr_aim": { "type": "pose", "binding_image_point": [25, 25] },
    "/output/haptic": { "type": "vibration", "binding_image_point": [25, 25] }
  },
  "default_bindings": [
    {
      "app_key": "openvr.component.vrcompositor",
      "binding_url": "vrcompositor_bindings_pico_controller.json"
    }
  ]
}
"#;

const PICO_CONTROLLER_REMAPPING_JSON: &str = r#"{
  "to_controller_type": "pico_controller",
  "layouts": [
    {
      "priority": 100,
      "from_controller_type": "khr_generic_controller",
      "simulate_controller_type": false,
      "simulate_render_model": false,
      "simulate_HMD": false,
      "autoremappings": [
        { "from": "/user/hand/right/input/grip", "to": "/user/hand/right/input/grip" },
        { "from": "/user/hand/right/input/trigger", "to": "/user/hand/right/input/trigger" },
        { "from": "/user/hand/right/input/thumbstick", "to": "/user/hand/right/input/joystick" },
        { "from": "/user/hand/left/input/primary", "to": "/user/hand/left/input/x", "mirror": false },
        { "from": "/user/hand/left/input/secondary", "to": "/user/hand/left/input/y", "mirror": false },
        { "from": "/user/hand/right/input/primary", "to": "/user/hand/right/input/a", "mirror": false },
        { "from": "/user/hand/right/input/secondary", "to": "/user/hand/right/input/b", "mirror": false }
      ]
    },
    {
      "priority": 95,
      "from_controller_type": "oculus_touch",
      "simulate_controller_type": true,
      "simulate_render_model": true,
      "simulate_HMD": true,
      "autoremappings": [
        { "from": "/user/hand/right/input/grip", "to": "/user/hand/right/input/grip" },
        { "from": "/user/hand/right/input/trigger", "to": "/user/hand/right/input/trigger" },
        { "from": "/user/hand/right/input/joystick", "to": "/user/hand/right/input/joystick" },
        { "from": "/user/hand/right/input/thumbrest", "to": "/user/hand/right/input/thumbrest" },
        { "from": "/user/hand/left/input/x", "to": "/user/hand/left/input/x", "mirror": false },
        { "from": "/user/hand/left/input/y", "to": "/user/hand/left/input/y", "mirror": false },
        { "from": "/user/hand/right/input/a", "to": "/user/hand/right/input/a", "mirror": false },
        { "from": "/user/hand/right/input/b", "to": "/user/hand/right/input/b", "mirror": false }
      ]
    },
    {
      "priority": 90,
      "from_controller_type": "knuckles",
      "simulate_controller_type": true,
      "simulate_render_model": true,
      "simulate_HMD": true,
      "autoremappings": [
        {
          "from": "/user/hand/right/input/grip",
          "to": "/user/hand/right/input/grip",
          "parameters": {
            "click_activate_threshold": "0.7",
            "click_deactivate_threshold": "0.65",
            "touch_activate_threshold": "0.05",
            "touch_deactivate_threshold": "0.02"
          }
        },
        { "from": "/user/hand/right/input/thumbstick", "to": "/user/hand/right/input/joystick" },
        { "from": "/user/hand/right/input/pinch", "to": "/user/hand/right/input/trigger" },
        { "from": "/user/hand/left/input/a", "to": "/user/hand/left/input/x", "mirror": false },
        { "from": "/user/hand/left/input/b", "to": "/user/hand/left/input/y", "mirror": false }
      ]
    },
    {
      "priority": 70,
      "from_controller_type": "hand_interaction_ext",
      "simulate_controller_type": false,
      "simulate_render_model": false,
      "simulate_HMD": false,
      "autoremappings": [
        { "from": "/user/hand/right/input/grasp_ext", "to": "/user/hand/right/input/grip" },
        { "from": "/user/hand/right/input/pinch_ext", "to": "/user/hand/right/input/trigger" },
        { "from": "/user/hand/right/input/aim_activate_ext", "to": "/user/hand/right/input/trigger" }
      ]
    },
    {
      "priority": 20,
      "from_controller_type": "vive_controller",
      "simulate_controller_type": true,
      "simulate_render_model": true,
      "simulate_HMD": true,
      "autoremappings": [
        {
          "from": "/user/hand/right/input/grip",
          "to": "/user/hand/right/input/grip",
          "parameters": {
            "click_activate_threshold": "0.7",
            "click_deactivate_threshold": "0.65",
            "touch_activate_threshold": "0.05",
            "touch_deactivate_threshold": "0.02"
          }
        },
        { "from": "/user/hand/right/input/trackpad", "to": "/user/hand/right/input/joystick" },
        { "from": "/user/hand/right/input/application_menu", "to": "/user/hand/right/input/a", "mirror": false },
        { "from": "/user/hand/left/input/application_menu", "to": "/user/hand/left/input/x", "mirror": false }
      ]
    },
    {
      "priority": 10,
      "from_controller_type": "khr_simple_controller",
      "simulate_controller_type": false,
      "simulate_render_model": false,
      "simulate_HMD": false,
      "autoremappings": [
        { "from": "/user/hand/right/input/select", "to": "/user/hand/right/input/trigger" },
        { "from": "/user/hand/right/input/menu", "to": "/user/hand/right/input/a", "mirror": false },
        { "from": "/user/hand/left/input/menu", "to": "/user/hand/left/input/x", "mirror": false }
      ]
    }
  ]
}
"#;

const PICO_CONTROLLER_VRCOMPOSITOR_BINDINGS_JSON: &str = r#"{
  "action_manifest_version": 0,
  "alias_info": {},
  "app_key": "openvr.component.vrcompositor",
  "bindings": {
    "/actions/dualanalog": {
      "sources": [
        { "inputs": { "click": { "output": "/actions/dualanalog/in/leftclick" } }, "mode": "button", "path": "/user/hand/left/input/trigger" },
        { "inputs": { "click": { "output": "/actions/dualanalog/in/leftclick" }, "position": { "output": "/actions/dualanalog/in/leftvalue" }, "touch": { "output": "/actions/dualanalog/in/lefttouch" } }, "mode": "joystick", "path": "/user/hand/left/input/joystick" },
        { "inputs": { "click": { "output": "/actions/dualanalog/in/modeswitch1" } }, "mode": "button", "path": "/user/hand/left/input/grip" },
        { "inputs": { "click": { "output": "/actions/dualanalog/in/rightclick" }, "position": { "output": "/actions/dualanalog/in/rightvalue" }, "touch": { "output": "/actions/dualanalog/in/righttouch" } }, "mode": "joystick", "path": "/user/hand/right/input/joystick" },
        { "inputs": { "click": { "output": "/actions/dualanalog/in/modeswitch2" } }, "mode": "button", "path": "/user/hand/right/input/grip" },
        { "inputs": { "click": { "output": "/actions/dualanalog/in/rightclick" } }, "mode": "button", "path": "/user/hand/right/input/trigger" }
      ]
    },
    "/actions/lasermouse": {
      "haptics": [
        { "output": "/actions/lasermouse/out/haptic", "path": "/user/hand/left/output/haptic" },
        { "output": "/actions/lasermouse/out/haptic", "path": "/user/hand/right/output/haptic" }
      ],
      "poses": [
        { "output": "/actions/lasermouse/in/Pointer", "path": "/user/hand/left/pose/tip" },
        { "output": "/actions/lasermouse/in/Pointer", "path": "/user/hand/right/pose/tip" }
      ],
      "sources": [
        { "inputs": { "click": { "output": "/actions/lasermouse/in/leftclick" } }, "mode": "button", "parameters": { "click_activate_threshold": "0.65", "click_deactivate_threshold": "0.6" }, "path": "/user/hand/left/input/trigger" },
        { "inputs": { "click": { "output": "/actions/lasermouse/in/LockMousePosition" } }, "mode": "button", "parameters": { "click_activate_threshold": "0.1", "click_deactivate_threshold": "0.05", "haptic_amplitude": "0" }, "path": "/user/hand/left/input/trigger" },
        { "inputs": { "click": { "output": "/actions/lasermouse/in/leftclick" } }, "mode": "button", "parameters": { "click_activate_threshold": "0.65", "click_deactivate_threshold": "0.6" }, "path": "/user/hand/right/input/trigger" },
        { "inputs": { "click": { "output": "/actions/lasermouse/in/LockMousePosition" } }, "mode": "button", "parameters": { "click_activate_threshold": "0.1", "click_deactivate_threshold": "0.05", "haptic_amplitude": "0" }, "path": "/user/hand/right/input/trigger" },
        { "inputs": { "click": { "output": "/actions/lasermouse/in/rightclick" } }, "mode": "button", "path": "/user/hand/left/input/x" },
        { "inputs": { "click": { "output": "/actions/lasermouse/in/home" } }, "mode": "button", "path": "/user/hand/left/input/y" },
        { "inputs": { "click": { "output": "/actions/lasermouse/in/rightclick" } }, "mode": "button", "path": "/user/hand/right/input/a" },
        { "inputs": { "click": { "output": "/actions/lasermouse/in/home" } }, "mode": "button", "path": "/user/hand/right/input/b" },
        { "inputs": { "position": { "output": "/actions/lasermouse/in/trackpadvalue" }, "touch": { "output": "/actions/lasermouse/in/trackpadtouch" } }, "mode": "joystick", "path": "/user/hand/left/input/joystick" }
      ]
    },
    "/actions/lasermouse_secondary": {
      "sources": [
        { "inputs": { "click": { "output": "/actions/lasermouse_secondary/in/switchlaserhand" } }, "mode": "button", "parameters": { "click_activate_threshold": "0.7", "click_deactivate_threshold": "0.65", "haptic_amplitude": "0" }, "path": "/user/hand/left/input/trigger" },
        { "inputs": { "click": { "output": "/actions/lasermouse_secondary/in/switchlaserhand" } }, "mode": "button", "parameters": { "click_activate_threshold": "0.7", "click_deactivate_threshold": "0.65", "haptic_amplitude": "0" }, "path": "/user/hand/right/input/trigger" }
      ]
    },
    "/actions/scroll_discrete": {
      "sources": [
        { "inputs": { "scroll": { "output": "/actions/scroll_discrete/in/scroll" } }, "mode": "scroll", "path": "/user/hand/left/input/joystick" },
        { "inputs": { "scroll": { "output": "/actions/scroll_discrete/in/scroll" } }, "mode": "scroll", "path": "/user/hand/right/input/joystick" }
      ]
    },
    "/actions/scroll_smooth": {
      "sources": [
        { "inputs": { "scroll": { "output": "/actions/scroll_smooth/in/scroll" } }, "mode": "scroll", "parameters": { "scroll_mode": "smooth" }, "path": "/user/hand/left/input/joystick" },
        { "inputs": { "scroll": { "output": "/actions/scroll_smooth/in/scroll" } }, "mode": "scroll", "parameters": { "scroll_mode": "smooth" }, "path": "/user/hand/right/input/joystick" }
      ]
    },
    "/actions/system": {
      "sources": [
        {
          "inputs": {
            "click": { "output": "/actions/system/in/ToggleDashboard" }
          },
          "mode": "button",
          "path": "/user/hand/left/input/system"
        },
        {
          "inputs": {
            "click": { "output": "/actions/system/in/ToggleDashboard" }
          },
          "mode": "button",
          "path": "/user/hand/right/input/system"
        }
      ]
    }
  },
  "category": "steamvr_input",
  "controller_type": "pico_controller",
  "description": "Default VR Dashboard bindings for PICO Connect Linux Controller",
  "name": "PICO Connect Linux Dashboard Bindings",
  "options": {},
  "simulated_actions": []
}
"#;

const PICO_CONTROLLER_LEGACY_BINDINGS_JSON: &str = r#"{
  "bindings": {
    "/actions/legacy": {
      "haptics": [
        { "output": "/actions/legacy/out/left_haptic", "path": "/user/hand/left/output/haptic" },
        { "output": "/actions/legacy/out/right_haptic", "path": "/user/hand/right/output/haptic" }
      ],
      "poses": [
        { "output": "/actions/legacy/in/Left_Pose", "path": "/user/hand/left/pose/raw" },
        { "output": "/actions/legacy/in/Right_Pose", "path": "/user/hand/right/pose/raw" }
      ],
      "sources": [
        { "inputs": { "click": { "output": "/actions/legacy/in/left_axis1_press" }, "pull": { "output": "/actions/legacy/in/left_axis1_value" }, "touch": { "output": "/actions/legacy/in/left_axis1_touch" } }, "parameters": { "haptic_amplitude": "0" }, "mode": "trigger", "path": "/user/hand/left/input/trigger" },
        { "inputs": { "click": { "output": "/actions/legacy/in/left_axis0_press" }, "position": { "output": "/actions/legacy/in/left_axis0_value" }, "touch": { "output": "/actions/legacy/in/left_axis0_touch" } }, "mode": "joystick", "path": "/user/hand/left/input/joystick" },
        { "inputs": { "click": { "output": "/actions/legacy/in/left_axis2_press" }, "pull": { "output": "/actions/legacy/in/left_axis2_value1" }, "touch": { "output": "/actions/legacy/in/left_axis2_touch" } }, "parameters": { "haptic_amplitude": "0" }, "mode": "trigger", "path": "/user/hand/left/input/grip" },
        { "inputs": { "click": { "output": "/actions/legacy/in/left_grip_press" }, "touch": { "output": "/actions/legacy/in/left_grip_touch" } }, "parameters": { "haptic_amplitude": "0" }, "mode": "button", "path": "/user/hand/left/input/grip" },
        { "inputs": { "click": { "output": "/actions/legacy/in/left_a_press" }, "touch": { "output": "/actions/legacy/in/left_a_touch" } }, "mode": "button", "path": "/user/hand/left/input/x" },
        { "inputs": { "click": { "output": "/actions/legacy/in/left_applicationmenu_press" }, "touch": { "output": "/actions/legacy/in/left_applicationmenu_touch" } }, "mode": "button", "path": "/user/hand/left/input/y" },
        { "inputs": { "click": { "output": "/actions/legacy/in/right_axis1_press" }, "pull": { "output": "/actions/legacy/in/right_axis1_value" }, "touch": { "output": "/actions/legacy/in/right_axis1_touch" } }, "parameters": { "haptic_amplitude": "0" }, "mode": "trigger", "path": "/user/hand/right/input/trigger" },
        { "inputs": { "click": { "output": "/actions/legacy/in/right_axis0_press" }, "position": { "output": "/actions/legacy/in/right_axis0_value" }, "touch": { "output": "/actions/legacy/in/right_axis0_touch" } }, "mode": "joystick", "path": "/user/hand/right/input/joystick" },
        { "inputs": { "click": { "output": "/actions/legacy/in/right_axis2_press" }, "pull": { "output": "/actions/legacy/in/right_axis2_value1" }, "touch": { "output": "/actions/legacy/in/right_axis2_touch" } }, "parameters": { "haptic_amplitude": "0" }, "mode": "trigger", "path": "/user/hand/right/input/grip" },
        { "inputs": { "click": { "output": "/actions/legacy/in/right_grip_press" }, "touch": { "output": "/actions/legacy/in/right_grip_touch" } }, "parameters": { "haptic_amplitude": "0" }, "mode": "button", "path": "/user/hand/right/input/grip" },
        { "inputs": { "click": { "output": "/actions/legacy/in/right_a_press" }, "touch": { "output": "/actions/legacy/in/right_a_touch" } }, "mode": "button", "path": "/user/hand/right/input/a" },
        { "inputs": { "click": { "output": "/actions/legacy/in/right_applicationmenu_press" }, "touch": { "output": "/actions/legacy/in/right_applicationmenu_touch" } }, "mode": "button", "path": "/user/hand/right/input/b" }
      ]
    }
  },
  "controller_type": "pico_controller",
  "description": "Default mapping for PICO Connect Linux controllers into the legacy interface.",
  "name": "PICO Controller Legacy Bindings",
  "options": {
    "simulated_controller_type": "oculus_touch",
    "simulate_rendermodel": true
  }
}
"#;

#[cfg(test)]
mod input_profile_tests {
    use super::*;

    #[test]
    fn embedded_input_files_are_valid_json() {
        for (name, body) in [
            ("controller profile", PICO_CONTROLLER_PROFILE_JSON),
            ("controller remapping", PICO_CONTROLLER_REMAPPING_JSON),
            (
                "controller dashboard bindings",
                PICO_CONTROLLER_VRCOMPOSITOR_BINDINGS_JSON,
            ),
            (
                "controller legacy bindings",
                PICO_CONTROLLER_LEGACY_BINDINGS_JSON,
            ),
        ] {
            assert!(
                serde_json::from_str::<serde_json::Value>(body).is_ok(),
                "{name}"
            );
        }
    }

    #[test]
    fn every_input_source_has_a_binding_image_point() {
        // The SteamVR binding UI indexes `binding_image_point[0]` for every input source and
        // throws (blank page) when one is missing.
        for (name, body) in [("controller", PICO_CONTROLLER_PROFILE_JSON)] {
            let profile: serde_json::Value = serde_json::from_str(body).unwrap();
            for (path, source) in profile["input_source"].as_object().unwrap() {
                let point = source["binding_image_point"].as_array();
                assert!(
                    point.is_some_and(|p| p.len() == 2),
                    "{name} {path} has no binding_image_point"
                );
            }
        }
    }
}

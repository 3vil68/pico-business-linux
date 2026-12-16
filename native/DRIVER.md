# SteamVR driver

The driver implements an OpenVR server provider and a direct-mode virtual headset. SteamVR supplies stereo textures. The driver processes them with Vulkan and exposes frames to the local Rust host. The host uses FFmpeg with VA-API and sends alternating stereo frames on two TCP channels by default. This build supports Wi-Fi only.

| Profile | Render per eye | Encoded stereo frame | Default Mbps |
| --- | --- | --- | --- |
| Smooth | 1664 × 1664 | 2240 × 1120 | 22 |
| Balanced | 1920 × 1920 | 2560 × 1280 | 35 |
| Sharp | 2160 × 2160 | 2880 × 1440 | 45 |
| Ultra | 2560 × 2560 | 3392 × 1696 | 60 |

The encoded dimensions include peripheral compression. SteamVR resolution scaling can change the application render size. Select 72 or 90 Hz before connecting. The desktop overlay has a separate frame rate.

## Registration

Follow the [build guide](../BUILD.md) and run `make install` as your regular user. The app runs from `~/.local/lib/pico-business-linux`, independently of the source directory. Launch it through **Linux VR** in the app menu or `~/.local/bin/pico-business-linux`.

Close SteamVR before starting Wi-Fi for the first time or after updating the driver. The app installs the driver under `~/.local/share/pico-connect-linux/driver/` and registers it in `~/.config/openvr/openvrpaths.vrpath`. It checks the registered driver against the installed copy on subsequent starts.

To uninstall, close Linux VR and SteamVR and run `make uninstall` in the source directory. This removes the app and its OpenVR registration. Settings and driver files stay in place. Other pico-connect-linux builds may share this location.

## Network

| Direction | Protocol | Ports | Purpose |
| --- | --- | --- | --- |
| Headset to PC | UDP | 29875 | Discovery replies and connection requests |
| Headset to PC | TCP | 29724, 29714 | Tracking and audio connection setup |
| PC to headset | UDP | 29889, 29722 | Discovery, control and feedback |
| PC to headset | TCP | 29702, 29704 | Video |

Discovery may broadcast the PC name on the local subnet. Session requests are filtered by headset IPv4 address. This legacy transport lacks cryptographic peer authentication. Keep the ports off the public internet. The PC approval switch applies to the host app. Standalone test scripts use a separate loopback mode.

# Changes in 1.0.0-beta.3

- Send the tray icon directly to the panel, including for connection requests and tooltips. This fixes a missing-icon placeholder on Quickshell.

# Changes in 1.0.0-beta.2

- Added optional close-to-tray behavior and a StatusNotifier menu with Wi-Fi and quit controls.
- Restored the window on connection requests and panel loss. Ctrl+Q and termination signals always quit.

# Changes in 1.0.0-beta.1

Modified on 2026-12-16 from [xkeyC/pico-connect-linux at 2ae5b93](https://github.com/xkeyC/pico-connect-linux/tree/2ae5b932aff285c1909e855ff48cb683b7691a15). See [NOTICE](../NOTICE), [license](../LICENSE) and [build instructions](../BUILD.md). The complete work includes the Python files and UI under `app/`.

- Added per-user installation with `make install`. It builds the app and installs a standalone copy in `~/.local/lib/pico-business-linux`, a **Linux VR** menu entry and the command `~/.local/bin/pico-business-linux`. The source directory is only needed for development, updates or removal.
- Added `make check` for build prerequisites, `make` for local builds and `make install OFFLINE=1` for a fully populated cache. Close Linux VR and SteamVR before running `make uninstall`. It removes the installation and its driver registration while keeping settings and driver files.
- Added a GTK 4 control panel, a setup wizard, AMD encoder checks, per-session approval, diagnostics and local settings.
- Implemented the Business Streaming 1.2 Wi-Fi path in Python and Rust. The host handles discovery, connection setup, tracking, stereo video, adaptive bitrate, PipeWire audio and controller feedback.
- Adapted the [OpenVR driver](DRIVER.md) for Wi-Fi and the four render profiles. Removed DisplayPort output, the newer Connect RPC stack, USB transport and unused tracking services.
- Added an optional SteamVR dashboard view with Wayland capture, zoom and pointer controls. A separate ScreenCast portal path supports view-only sharing.
- Added synthetic tests, source builds with pinned SDK downloads, original SVG artwork and a local-only system report preview.

No PICO application, firmware, extracted protocol schemas, Windows binaries or vendor artwork is bundled. The Linux app looks up distribution icons on the user's own system. The SteamVR driver includes attributed code from several projects, including ALVR. No ALVR client or server is used.

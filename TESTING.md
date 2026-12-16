# Test notes for 1.0.0-beta.3

## Hardware

The development build ran on a PICO Neo3 Pro with Business Streaming 1.2.10, CachyOS, Hyprland, a Radeon RX 9070 XT and native SteamVR. The headset user confirmed Wi-Fi discovery, stereo video, head movement, controller buttons, audio and a visible desktop. Earlier sessions had connection stalls and blurry desktop text. Zoom, mouse clicks, microphone, haptics and long sessions still need confirmation on the headset.

The streaming engine was retested with SteamVR and a simulated headset on this PC. It has not had another physical headset session. Fedora, other graphics stacks, GNOME, Plasma and other headsets have no hardware test results here.

## Local checks

| Test | Result |
| --- | --- |
| Clean source build | Five binaries built in a new directory. All ten startup checks passed. |
| Rust | 43 library tests and one CLI test passed. |
| Driver | Swap indices, compression mapping and 48 gesture checks passed. |
| Desktop | 17 Wayland pointer checks and 37 simulated OpenVR events passed. Portal tests used a private test service and generated video. |
| GTK | Setup, navigation, connection status and desktop controls passed in German and English on a virtual display. |
| Reconnect | Automatic resume worked. Two separate PC approvals were required when enabled. Invalid and stale approvals were rejected. |

## Tray checks

The beta.3 icon was checked on the running Quickshell panel with its normal theme. The tray was tested with Quickshell on Hyprland and a simulated panel on an isolated D-Bus. Checks cover hide and restore, reopening from the launcher, connection prompts, stopping Wi-Fi, explicit exit and loss of the panel. The tray tests used a simulated Wi-Fi process. Run `python3 -B tests/test_tray.py` with `dbus-run-session` installed. Run `python3 -B tests/test_background.py` on a graphical test session.

## SteamVR loopback

These results are from the beta.1 streaming engine, unchanged in beta.2. The local receiver supplied generated motion and silent audio input. It checked the tracking handshake, stream headers, pose timestamps, keyframe requests and continuous frame numbers. FFmpeg decoded both video channels. Each of the 16 runs used about 5.5 seconds of video. The 72 Hz runs requested a session over UDP. The 90 Hz runs used direct TCP resume.

| Render per eye | 72 Hz H.264 | 72 Hz HEVC | 90 Hz H.264 | 90 Hz HEVC |
| --- | ---: | ---: | ---: | ---: |
| 1664 × 1664 | 72.34 | 72.15 | 90.01 | 90.03 |
| 1920 × 1920 | 72.13 | 72.13 | 89.68 | 89.88 |
| 2160 × 2160 | 72.16 | 72.16 | 89.76 | 89.68 |
| 2560 × 2560 | 71.69 | 71.83 | 89.37 | 89.38 |

Values are received stereo frames per second. The receiver counted 7,190 frames with continuous sequence numbers. This measures a short local run. Wi-Fi reliability, display latency, comfort and game performance can differ.

## Reproduce

See [BUILD.md](BUILD.md) for the build and helper checks. The following tests need no headset.

~~~bash
make check
make
make test
~~~

The installer tests use temporary home directories. They cover independent installation, updates, unrelated files, driver registration removal and retained settings. A separate fresh-install check moved the source directory before launching the app and then repeated the install offline.

Run `test_gtk.py`, `test_setup.py`, `test_navigation.py` and `test_desktop.py` on a graphical test session. Set `PBS_LANGUAGE=de` or `PBS_LANGUAGE=en` to test each language.

The optional [loopback tool](tests/test_alternate.py) needs an installed matching driver and SteamVR. Close the GUI and any VR game first. It writes SteamVR video to the output directory and can read PC audio. Keep captures private. This example writes to a new temporary directory.

~~~bash
PBS_RENDER_SIZE=2160 PBS_REFRESH=72 PBS_TEST_BITRATE=45000 \
python3 -B tests/test_alternate.py app both 5.5 1 --probe --output "$(mktemp -d)"
~~~

For a bug report, include headset model and app version, Linux distribution, desktop, GPU, drivers, SteamVR version, video settings and reproduction steps. [Open an issue](https://github.com/3vil68/pico-business-linux/issues/new/choose).

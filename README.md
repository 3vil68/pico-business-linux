# Linux VR for PICO Business Streaming

Unofficial Wi-Fi host for SteamVR on Linux. OpenVR captures stereo frames, AMD VA-API encodes H.264 or HEVC, and PipeWire handles audio. Tracking and controller input come from the headset.

**Tested on** PICO Neo3 Pro, Business Streaming 1.2.10, CachyOS, Hyprland and Radeon RX 9070 XT. Other setups are unverified. Consumer PICO Connect and Business Streaming 2.x are unsupported.

## Install from source

Install the [dependencies](BUILD.md) and native SteamVR. Run as your regular user.

~~~sh
git clone https://github.com/3vil68/pico-business-linux.git
cd pico-business-linux
make install
~~~

Open **Linux VR** from the app menu or run `~/.local/bin/pico-business-linux`. Close SteamVR for the first setup. Use a trusted LAN.

[Setup](GUIDE.md) · [Test results](TESTING.md) · [Report a bug with specs](https://github.com/3vil68/pico-business-linux/issues/new/choose)

![Linux VR waiting for a headset on Wi-Fi](docs/app.png)

Based on [xkeyC/pico-connect-linux](https://github.com/xkeyC/pico-connect-linux). [AGPL-3.0-or-later](LICENSE) · [Notices](NOTICE). Independent of PICO and Valve.

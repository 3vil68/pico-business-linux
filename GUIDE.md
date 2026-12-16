# Set up Linux VR

[Packages and build](BUILD.md) · [Test notes](TESTING.md)

Tested with a **PICO Neo3 Pro running PICO Business Streaming 1.2.10** on CachyOS, Hyprland and AMD. The other Business headsets in System are previews. Changing the model changes the artwork and spec sheet only. This host has no connection path for consumer **PICO Connect** or Business Streaming 2.x.

## Install 1.0.0-beta.2

Install the [packages for your distribution](BUILD.md), native Steam and SteamVR. Streaming requires x86-64 Linux and an AMD GPU with VA-API encoding. Run these commands as your regular user without `sudo`.

~~~bash
git clone https://github.com/3vil68/pico-business-linux.git
cd pico-business-linux
make install
~~~

`make install` builds the app and installs it in `~/.local/lib/pico-business-linux`. The first build needs internet access. You can move the source directory later. The installed app runs independently.

## First connection

1. **Open Linux VR.** Start SteamVR once and then close it. Keep Steam signed in. Open **Linux VR** from the app menu or run `~/.local/bin/pico-business-linux`. Fix any red checks in the wizard and select **Check again**. Yellow checks are advisory.
2. **Enter the headset IP.** Use the same trusted home network. Ideally, use Ethernet on the PC and 5 GHz Wi-Fi on the headset. Look up the headset IPv4 address in its Wi-Fi settings or your router. Enter it in the wizard. A DHCP reservation on the router keeps it stable.
3. **Connect.** Select **Start Wi-Fi**. The app registers the OpenVR driver for your user account. On the headset, open **PICO Business Streaming → Wi-Fi** and select the PC name shown in the app. Approve on the PC within 25 seconds. SteamVR launches automatically.
4. **Tune video.** Start with **Sharp**, **72 Hz** and **HEVC** if the encoder check passes. If only one codec passes, the wizard selects it automatically. For stutters, try **Balanced** at 35 Mbps. For 90 Hz, match the refresh rate in the headset. Sharpness and buffering can change while streaming.

## Reconnecting

Opening the app with a saved headset IP starts advertising the PC. **Settings → Wi-Fi → Confirm on PC** is on by default for new installs. Turning it off lets the headset app resume a connection automatically, even as soon as you press **Start Wi-Fi** on the PC.

Use a trusted LAN only. An IP filter cannot authenticate the headset. Connecting shares VR video and PC audio. Microphone and desktop access require separate permission. Select **Stop Wi-Fi** or press **Esc** in the main window to end streaming. Remove the headset if the image looks distorted.

## Keep running in the background

Turn on **Settings → Wi-Fi → Close to system tray**. Closing the window keeps the current Wi-Fi, stream, microphone and desktop sharing state. Click the tray icon or launch Linux VR again to reopen the window. The tray menu can start or stop Wi-Fi. Choose **Quit** or press **Ctrl+Q** in the window to end all sharing and exit.

This option is off by default. It requires a StatusNotifier tray on the desktop. With no tray available, closing the window still quits the app. If the panel disappears while Linux VR is hidden, the window reopens. Connection requests still require approval when **Confirm on PC** is enabled.

## Desktop

- **Hyprland** · Open **Linux VR** in the SteamVR dashboard or press both thumbsticks for two seconds. Select **View only** or **Mouse control**. Point and press the trigger to click or drag. Point at text and press both sticks again for two seconds to toggle 2.5× zoom. Mouse control requires wlr-virtual-pointer v2. Physical controller clicks still need confirmation.
- **GNOME or KDE** · Experimental fallback when wlr-screencopy is unavailable. During a stream, select **Desktop in VR → Select monitor** on the PC. Confirm in the system dialog, then open **Linux VR**. The [portal](BUILD.md) offers view-only sharing up to 1920 × 1080 at 24 Hz, without mouse control or zoom.
- The selected monitor includes notifications. Switching tabs pauses the view. Use **Stop sharing** or disconnect to end it.

## Troubleshooting

- **PC missing** · Check the headset IP, Wi-Fi and guest network isolation. Allow inbound UDP 29875 and TCP 29714 and 29724 from the headset IP. The app displays suggested UFW rules. It leaves firewall settings unchanged.
- **Starting SteamVR** · Check Steam, put on the headset and move your head slightly. Reopen the headset app and select the PC again. Close SteamVR before the first launch after a driver update.
- **Report a bug** · Press **F1 → Review report**. Check the preview and open an [issue](https://github.com/3vil68/pico-business-linux/issues/new/choose) with your specs, headset model, app version and steps to reproduce. Remove private details. No report is sent automatically.

## Launch options and removal

Close any existing Linux VR window before using these options.

| Command | Action |
| --- | --- |
| `~/.local/bin/pico-business-linux --setup` | Reopen setup. |
| `~/.local/bin/pico-business-linux --no-wifi` | Start without advertising the PC on Wi-Fi. |
| `~/.local/bin/pico-business-linux --quick-test` | Limit the connection to 20 seconds. |

In the source directory, `make check` checks prerequisites and `make` builds without installing. Use `make install OFFLINE=1` only with a complete [build cache](BUILD.md).

Close Linux VR and SteamVR before running `make uninstall` in the source directory. This removes the app, menu entry, launch command and its OpenVR registration. Settings and driver files remain in `~/.local/share/pico-connect-linux/`. Other pico-connect-linux variants may use the same directory.

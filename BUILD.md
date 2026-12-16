# Build and install Linux VR 1.0.0-beta.3

Linux VR requires x86-64 Linux. The build was tested on CachyOS. The Arch Linux and Fedora 45 package lists were checked against distribution metadata. Building requires no headset, Steam installation or GPU.

## 1. Install the packages

Choose **one** distribution. The first command installs build dependencies, the second adds runtime tools. If rustup already provides a working stable Rust toolchain, omit the distro Rust and Cargo packages. The code uses [Rust 2024 let chains](https://blog.rust-lang.org/2025/06/26/Rust-1.88.0/) and requires Rust 1.88 or newer.

### CachyOS · Arch Linux

~~~bash
sudo pacman -Syu --needed base-devel git make rust clang lld curl wayland ffmpeg libglvnd libx11
sudo pacman -S --needed python python-gobject python-cairo gtk4 iproute2 procps-ng pipewire-audio mesa vulkan-radeon libva-utils
~~~

[Wayland tools](https://archlinux.org/packages/extra/x86_64/wayland/files/) · [Mesa VA-API](https://archlinux.org/packages/extra/x86_64/mesa/files/) · [PipeWire tools](https://archlinux.org/packages/extra/x86_64/pipewire-audio/files/)

### Fedora 45 · DNF

~~~bash
sudo dnf install git make rust cargo gcc gcc-c++ clang lld binutils kernel-headers pkgconf-pkg-config curl tar gzip xz findutils wayland-devel libswscale-free-devel libavutil-free-devel libglvnd-devel libX11-devel
sudo dnf install python3 python3-gobject python3-cairo gtk4 iproute procps-ng pipewire-utils mesa-dri-drivers mesa-vulkan-drivers ffmpeg-free libva-utils
~~~

**Fedora limitation.** Fedora's [FFmpeg encoder list](https://src.fedoraproject.org/rpms/ffmpeg/raw/f45/f/enable_encoders) includes H.264 and HEVC VA-API interfaces. The official [Fedora 45 Mesa build](https://kojipkgs.fedoraproject.org/packages/mesa/26.2.3/1.fc45/data/logs/x86_64/build.log) omits both encoders. On that AMD stack you can build Linux VR, but streaming requires a driver and FFmpeg combination that can actually encode at least one of these formats. No third-party repositories are configured here.

[Fedora FFmpeg packages](https://packages.fedoraproject.org/pkgs/ffmpeg/) · [Wayland development files](https://packages.fedoraproject.org/pkgs/wayland/wayland-devel/fedora-45.html) · [Fedora hardware acceleration](https://fedoraproject.org/wiki/Hardware_Video_Acceleration)

### Optional desktop tools

Install `xdg-utils` if you need `xdg-open` to open local documentation. For view-only desktop sharing without wlr-screencopy, use your session's existing ScreenCast portal backend. Install the matching backend if absent. These commands show GNOME. For Plasma replace `xdg-desktop-portal-gnome` with `xdg-desktop-portal-kde`. The [portal](https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.ScreenCast.html) asks you to choose a monitor on the PC. Only a simulated portal and generated video have been tested.

~~~bash
# CachyOS / Arch Linux
sudo pacman -S --needed xdg-utils xdg-desktop-portal xdg-desktop-portal-gnome gstreamer gst-plugins-base-libs gst-plugin-pipewire

# Fedora 45
sudo dnf install xdg-utils xdg-desktop-portal xdg-desktop-portal-gnome gstreamer1 gstreamer1-plugins-base pipewire-gstreamer
~~~

[PipeWire on Arch](https://archlinux.org/packages/extra/x86_64/gst-plugin-pipewire/files/) · [PipeWire on Fedora](https://packages.fedoraproject.org/pkgs/pipewire/pipewire-gstreamer/fedora-45.html)

## 2. Build and install

Run these commands as your regular user without `sudo`. The first build requires internet access.

~~~bash
git clone https://github.com/3vil68/pico-business-linux.git
cd pico-business-linux
make install
~~~

The app runs from `~/.local/lib/pico-business-linux`, independently of the source directory. Keep the checkout for later updates or removal.

| Command in the project directory | Action |
| --- | --- |
| `make check` | Check build tools and headers. |
| `make` | Build and run Rust tests without installing. |
| `make test` | Run offline app tests. Run `make` first to include installer tests. |
| `make install` | Build and install for this user. |
| `make install OFFLINE=1` | Build and install using a complete local cache. |
| `make uninstall` | Remove the app, launcher, menu entry and OpenVR registration. Close Linux VR and SteamVR first. |

The [build script](native/build.sh) downloads Cargo dependencies, OpenVR and Vulkan headers and a Debian build environment. SDK downloads are verified with SHA-256. Offline builds require both the Cargo cache and `native/target/sdk/` from a previous build. Uninstalling preserves settings and driver files in `~/.local/share/pico-connect-linux/`.

## 3. Start Linux VR

Install native Steam and SteamVR separately. Run SteamVR once and close it. Open **Linux VR** from the app menu or run `~/.local/bin/pico-business-linux`. The setup wizard checks GPU encoding. Follow the [headset guide](GUIDE.md) to connect.

## Optional synthetic tests

~~~bash
bash native/pointer/build.sh --test
bash native/screen/test.sh
bash native/desktop/test.sh
~~~

[Host tests](tests/) · [Test notes](TESTING.md) · [Changes](native/CHANGES.md) · [SteamVR driver](native/DRIVER.md)

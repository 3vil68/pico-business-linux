# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read-only local readiness checks. Call checks() from a worker, never GTK's main loop."""
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import struct
import subprocess as sp
import time

from language import tr
from public_gpu import select_gpu
import techinfo

BIN = Path(__file__).resolve().parent / "bin"
BUDGET = 5.0
CORE = ("pbs-wlan", "driver_pico_linux.so")
VIEW = ("pbs-screen", "pbs-desktop-overlay")


def _run(args, deadline, limit=.4, data=None):
    """No shells. Keep probe output private and disable FFmpeg log/cache files."""
    remaining = min(limit, deadline-time.monotonic())
    if remaining <= 0:
        return None
    env = {k:v for k,v in os.environ.items()
           if k not in ("FFREPORT", "LIBVA_TRACE", "LIBVA_TRACE_BUFDATA", "LD_DEBUG", "LD_DEBUG_OUTPUT")}
    env.update(LC_ALL="C", MESA_SHADER_CACHE_DISABLE="true")
    try:
        p = sp.run(args, stdin=sp.DEVNULL if data is None else None, input=data,
                   stdout=sp.PIPE, stderr=sp.DEVNULL, timeout=remaining, env=env)
        return p.stdout if p.returncode == 0 else b""
    except (OSError, ValueError, sp.TimeoutExpired):
        return None


def _steamvr():
    root = Path.home()
    candidates = [root/d/"steamapps/common/SteamVR"
                  for d in (".local/share/Steam", ".steam/root", ".steam/steam")]
    try:
        with (root/".config/openvr/openvrpaths.vrpath").open() as f:
            paths = json.loads(f.read(131072)).get("runtime", [])
        if isinstance(paths, list):
            candidates += [Path(p) for p in paths[:12] if isinstance(p,str) and p.startswith("/") and "\0" not in p]
    except (OSError, ValueError, AttributeError, RecursionError):
        pass
    for path in candidates:
        try:
            vr = path.resolve()/"bin/linux64"
            if "com.valvesoftware.Steam" not in vr.parts and (vr/"vrserver").is_file() and (vr/"libopenvr_api.so").is_file():
                return True
        except (OSError, RuntimeError):
            pass
    return False


def _abi(names, deadline):
    loader = next((p for p in ("/lib64/ld-linux-x86-64.so.2", "/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2")
                   if os.access(p, os.X_OK)), None)
    if not loader:
        return False
    for name in names:
        path = BIN/name
        if not path.is_file() or (not name.endswith(".so") and not os.access(path, os.X_OK)):
            return False
        # --list resolves required shared libraries without running the program.
        libs = _run([loader, "--list", str(path)], deadline, .3)
        if not libs or b"not found" in libs:
            return False
    return True


def _registry(deadline):
    """Query registry metadata only. Never bind a wl_output, input or capture interface."""
    name = os.getenv("WAYLAND_DISPLAY", "")
    runtime = os.getenv("XDG_RUNTIME_DIR", "")
    if not name or not (os.path.isabs(name) or os.path.isabs(runtime)):
        return {}
    end = min(deadline, time.monotonic()+.35)
    caps, buf = {}, bytearray()
    try:
        path = os.path.join(runtime, name)
        if not Path(path).is_socket() or os.stat(path).st_uid != os.getuid():
            return {}
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(max(0.,end-time.monotonic()))
            s.connect(path)
            # wl_display.get_registry(new_id=2) followed by wl_display.sync(new_id=3)
            s.sendall(struct.pack("=6I",1,(12<<16)|1,2,1,12<<16,3))
            for _ in range(64):
                s.settimeout(max(0.,end-time.monotonic()))
                data = s.recv(8192)
                if not data:
                    return {}
                buf.extend(data)
                while len(buf) >= 8:
                    obj, word = struct.unpack_from("=II",buf)
                    length, event = word>>16, word&65535
                    if length<8 or length%4:
                        return {}
                    if length>len(buf):
                        break
                    if obj==3 and event==0:
                        return caps
                    if obj==2 and event==0 and length>=24:
                        n = struct.unpack_from("=I",buf,12)[0]
                        if 1<n<=128 and 20+((n+3)&~3)==length and buf[15+n]==0:
                            key = bytes(buf[16:15+n]).decode("ascii")
                            caps[key] = max(caps.get(key,0),struct.unpack_from("=I",buf,length-4)[0])
                    del buf[:length]
    except (OSError, ValueError):
        pass
    return {}


def _encode(device, codec, deadline):
    # A single generated NV12 frame. No camera, microphone, desktop, URLs or output files.
    pixels = 640*384  # Some AMD HEVC encoders require at least 384 columns.
    data = bytes([16])*pixels + bytes([128])*(pixels//2)
    result = _run(["ffmpeg","-v","error","-nostdin","-filter_threads","1","-threads","1",
                   "-vaapi_device",device,"-f","rawvideo","-pix_fmt","nv12","-s","640x384",
                   "-i","pipe:0","-vf","hwupload","-frames:v","1","-c:v",codec+"_vaapi",
                   "-f",codec,"pipe:1"], deadline, 1.25, data)
    return bool(result and result.startswith((b"\x00\x00\x01", b"\x00\x00\x00\x01")))


class CheckResults(list):
    only_codec = None


def checks():
    deadline = time.monotonic()+BUDGET
    rows = CheckResults()
    def check(key, passed, title, good, bad, severity="error"):
        rows.append((key, "ok" if passed else severity, title, good if passed else bad))

    native = platform.system()=="Linux" and platform.machine() in ("x86_64","amd64") and struct.calcsize("P")==8
    check("platform",native,tr("Platform"),"Linux x86-64",tr("This build requires Linux x86-64."))
    steam = shutil.which("steam")
    try:
        if steam and "com.valvesoftware.Steam" in Path(steam).resolve().parts:
            steam = None
    except (OSError,RuntimeError):
        steam = None
    check("steam",steam,"Steam",tr("Steam launcher found."),tr("Install native Steam and check the steam command."))
    check("steamvr",_steamvr(),"SteamVR",tr("Linux runtime found."),tr("Install SteamVR through Steam and open it once."),"warn")
    check("tools",all(shutil.which(x) for x in ("ip","pgrep")),tr("System tools"),
          tr("ip and pgrep found."),tr("Install iproute2 and procps or their equivalents."))
    check("binaries",native and _abi(CORE,deadline),tr("Host and driver"),
          tr("Programs and libraries found."),tr("Host or libraries missing. Check the local build."))
    try:
        device = select_gpu(os.getenv("PBS_VAAPI"))
    except (OSError, RuntimeError, ValueError):
        device = None
    check("gpu",device,"AMD · VA-API",tr("AMD render node accessible."),tr("Check the AMD graphics driver and GPU permissions."))
    title = tr("Video encoder")
    if not shutil.which("ffmpeg"):
        rows.append(("encoder","error",title,tr("Install FFmpeg with VA-API support.")))
    elif not device:
        rows.append(("encoder","warn",title,tr("Testing requires an accessible AMD GPU.")))
    elif _run(["pgrep","-x","-u",str(os.getuid()),"pbs-wlan"],deadline) != b"":
        rows.append(("encoder","warn",title,tr("Host active or status unknown. Stop Wi-Fi and check pgrep to run the test.")))
    else:
        hevc = _encode(device,"hevc",deadline)
        h264 = _encode(device,"h264",deadline)
        if hevc and h264:
            rows.append(("encoder","ok",title,tr("HEVC and H.264 verified with a test frame.")))
        elif hevc or h264:
            rows.only_codec = "h265" if hevc else "h264"
            rows.append(("encoder","warn",title,tr("Only {0} passed the test. Select this codec.").format("HEVC" if hevc else "H.264")))
        else:
            rows.append(("encoder","error",title,tr("Could not encode the test frame. Check FFmpeg, Mesa and VA-API.")))
    check("audio",shutil.which("pw-cat"),"PipeWire",tr("pw-cat found."),tr("Audio and microphone require pw-cat."),"warn")
    caps = _registry(deadline)
    view = caps.get("wl_output",0)>=4 and caps.get("wl_shm") and caps.get("zwlr_screencopy_manager_v1")
    if view and not _abi(VIEW,deadline):
        rows.append(("desktop","warn",tr("Desktop (optional)"),tr("Desktop helpers or libraries missing.")))
        view = False
    else:
        check("desktop",view,tr("Desktop (optional)"),tr("Wayland advertises wlr-screencopy."),
              tr("Could not verify wlr-screencopy and wl_output v4. VR works independently."),"warn")
    check("pointer",view and caps.get("zwlr_virtual_pointer_manager_v1",0)>=2 and _abi(("pbs-pointer",),deadline),
          tr("Mouse (optional)"),tr("Wayland advertises wlr-virtual-pointer v2."),
          tr("Requires desktop sharing, wlr-virtual-pointer v2 and the pointer helper."),"warn")
    return rows


def bug_specs():
    """Only allow selected hardware and software fields. Never include logs or headset details."""
    allowed = {tr("Distribution"), tr("Kernel"), tr("Session"), tr("Vulkan loader"),
               tr("CPU"), tr("Logical CPUs"), tr("Memory")}
    allowed.update(("Mesa","GTK","SteamVR"))
    lines = ["LinuxVR", "Python "+platform.python_version()]
    for _, values in techinfo.details():
        for key, value in values:
            if key not in allowed and not re.fullmatch(re.escape(tr("Graphics"))+r"(?: \d+)?",key):
                continue
            if key==tr("Session") and not re.fullmatch(r"(?:(?:GNOME|KDE|Plasma|Hyprland|sway|Xfce|Cinnamon|MATE|LXQt|COSMIC|Niri|ubuntu|Unity)(?: · )?)?(?:Wayland|X11)?",value,re.I):
                continue
            if (len(value)>96 or not value.isprintable() or
                    re.search(r"[/\\@:<>]|(?:\b(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}\d{1,3}\b|\b(?:pico|neo\s*3|serial|uuid|headset)\b",value,re.I)):
                continue
            lines.append(f"{key}: {value}")
    return "\n".join(lines)


if __name__ == "__main__":
    for key, severity, title, hint in checks():
        print(f"[{severity}] {title} — {hint}")

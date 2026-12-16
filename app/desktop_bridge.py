# SPDX-License-Identifier: AGPL-3.0-or-later
"""One-shot desktop bridge. Only control/status messages pass through Python."""
import fcntl
import json
import os
from pathlib import Path
import select
import signal
import subprocess as sp
import sys
import time

from desktop_input import Pointer, supported

BIN = Path(__file__).resolve().parent / "bin"
SCREEN = BIN / "pbs-screen"
OVERLAY = BIN / "pbs-desktop-overlay"
POINTER = BIN / "pbs-pointer"
PORTAL = Path(__file__).with_name("portal_capture.py")
PORTAL_SIZE = (1920, 1080)
MAX_W, MAX_H, FPS = 2560, 1440, 24


def outputs():
    # Metadata only. The helper does not bind the capture protocol in list mode.
    listing = sp.check_output([SCREEN, "--list"], text=True, timeout=1.5, stderr=sp.DEVNULL)
    result = []
    for line in listing.splitlines():
        name, width, height = line.rsplit(" ", 2)
        if name and 0 < int(width) <= 32768 and 0 < int(height) <= 32768:
            result.append((name, int(width), int(height)))
    return result


def portal_available():
    """Only check plugin availability and the session bus. No consent prompt."""
    try:
        return sp.run([sys.executable, "-B", PORTAL, "--check"], stdin=sp.DEVNULL,
                      stdout=sp.DEVNULL, stderr=sp.DEVNULL, timeout=2).returncode == 0
    except (OSError, sp.SubprocessError):
        return False


def runtime():
    config = Path.home() / ".config/openvr/openvrpaths.vrpath"
    for folder in json.loads(config.read_text())["runtime"]:
        path = Path(folder)
        if path.is_absolute() and (path / "bin/linux64/libopenvr_api.so").is_file():
            return str(path)
    raise FileNotFoundError("SteamVR")


def dimensions(w, h):
    scale = min(1., MAX_W / w, MAX_H / h)
    return tuple(max(2, int(x * scale) // 2 * 2) for x in (w, h))


def finish(child):
    if child is None:
        return
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(.65)
        except sp.TimeoutExpired:
            child.kill()
            child.wait()
    for stream in (child.stdin, child.stdout):
        if stream and not stream.closed:
            stream.close()


def run(output, w, h, control=0, standby=False, pc_mouse=False, portal=False):
    """Only the currently visible, approved dashboard can issue pointer commands."""
    if portal and (standby or pc_mouse or output is not None or (w, h) != PORTAL_SIZE):
        return 6
    dims = ["--width", str(w), "--height", str(h)]
    source = ["--output", output] if output is not None else ["--test"]
    overlay = capture = None
    mouse = supported(POINTER,output) if standby or pc_mouse else False
    pointer = Pointer(POINTER,output)
    def begin():
        if portal:
            print("PICK", flush=True)
            return sp.Popen([sys.executable, "-Bu", PORTAL, "--approved"],
                            stdin=sp.PIPE, stdout=overlay.stdin)
        return sp.Popen([SCREEN, *source, *dims, "--fps", str(FPS), "--zoom-control"],
                        stdin=sp.PIPE, stdout=overlay.stdin)

    def opened(control_requested):
        if control_requested:
            if mouse and pointer.start():
                print("CONTROL",flush=True)
            else:
                print("VIEW_ONLY",flush=True)
        else:
            print("OPEN",flush=True)

    try:
        mode = "--standby" if standby else "--show"
        overlay = sp.Popen([OVERLAY, *dims, "--runtime", runtime(), mode],
                           stdin=sp.PIPE, stdout=sp.PIPE)
        # A QHD frame has 14,745,600 bytes. Allow larger batches without
        # queueing whole frames or requiring any privileged pipe settings.
        try:
            fd = overlay.stdin.fileno()
            size = min(w*h*4, 512*1024)
            if size > fcntl.fcntl(fd, fcntl.F_GETPIPE_SZ):
                fcntl.fcntl(fd, fcntl.F_SETPIPE_SZ, size)
        except OSError:
            pass
        until = time.monotonic() + 10
        tail = commands = b""
        retries = []
        visible = framed = active = False
        shown_at = 0.
        image_deadline = None
        control_requested = False
        while True:
            if image_deadline is not None and time.monotonic() >= image_deadline:
                return 4
            if retries and time.monotonic() >= retries[0]:
                retries.pop(0)
                overlay.send_signal(signal.SIGUSR1)
            if not framed and time.monotonic() > until:
                return 6 if portal and capture else 3
            ready, _, _ = select.select([control, overlay.stdout], [], [], .20)
            approve = None
            if image_deadline is not None and time.monotonic() >= image_deadline:
                return 4
            if control in ready:
                command = os.read(control, 256)
                if not command:
                    return 0
                *items,commands=(commands+command).split(b"\n")
                if len(commands)>256:return 4
                for item in items:
                    if not framed:continue
                    if item==b"show":overlay.send_signal(signal.SIGUSR1)
                    if item==b"hold":
                        if not visible:
                            overlay.send_signal(signal.SIGUSR1)
                            retries = [time.monotonic()+1, time.monotonic()+3]
                        elif standby and not active and time.monotonic()-shown_at >= 2.0:
                            approve = "view"
                        elif active and capture and not portal:
                            pointer.zoom(capture)
            if overlay.stdout in ready:
                data = os.read(overlay.stdout.fileno(), 4096)
                if not data or len(tail) > 256:
                    if portal and capture:
                        return 7 if framed else 6
                    return 4 if capture else 2
                *lines, tail = (tail + data).split(b"\n")
                # Discard queued input when the tab has just lost focus.
                hiding = b"VISIBLE 0" in lines
                for line in lines:
                    if line==b"NO_MOUSE":
                        mouse=False
                    elif line == b"READY" and not capture:
                        if standby:
                            from desktop_card import consent
                            overlay.stdin.write(consent(output or "Test", w, h, mouse))
                            overlay.stdin.flush()
                        else:
                            capture = begin()
                            if portal:
                                until = time.monotonic() + 125
                            overlay.stdin.close()
                    elif line == b"FRAME":
                        framed = True
                        if not standby:
                            retries = [time.monotonic() + delay for delay in (1, 3, 6)]
                    elif framed and line in (b"VISIBLE 0", b"VISIBLE 1"):
                        visible = line.endswith(b"1")
                        approve = None
                        if visible:
                            shown_at = time.monotonic()
                            retries.clear()
                            if standby:
                                print("CARD",flush=True)
                            elif capture:
                                capture.send_signal(signal.SIGUSR2)
                                active=True
                                image_deadline=time.monotonic()+4
                                control_requested=pc_mouse
                        else:
                            image_deadline=None
                            active=control_requested=False
                            if capture:
                                capture.send_signal(signal.SIGUSR1)
                                if not portal:
                                    capture.stdin.write(b"F\n")
                                    capture.stdin.flush()
                            pointer.stop()
                            print("READY" if standby else "PAUSED",flush=True)
                    elif line==b"LIVE":
                        # Only actual uploads renew this lease. An unresponsive
                        # compositor can leave both child processes running.
                        if active and visible and not hiding:
                            image_deadline=time.monotonic()+1.5
                            if not pointer.live:
                                opened(control_requested)
                                pointer.allow()
                    elif visible and not hiding and not portal:
                        result=pointer.event(line, standby and not active, mouse)
                        if result and not approve:approve=result
            if standby and visible and approve and not active:
                overlay.send_signal(signal.SIGUSR2)
                if capture:
                    capture.send_signal(signal.SIGUSR2)
                else:
                    capture = begin()
                    overlay.stdin.close()
                active=True
                image_deadline=time.monotonic()+4
                control_requested=approve=="control"
            if capture and capture.poll() is not None:
                if portal:
                    return 7 if framed else 6
                return 4
            if pointer.proc and pointer.proc.poll() is not None:
                pointer.stop()
                control_requested=False
                if capture:
                    capture.stdin.write(b"F\n")
                    capture.stdin.flush()
                pointer.allow()
                print("VIEW_ONLY",flush=True)
    finally:
        pointer.stop()
        finish(capture)
        finish(overlay)


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--portal"]:
            sys.exit(run(None, *PORTAL_SIZE, portal=True))
        if sys.argv[1:] == ["--standby"]:
            try:
                monitors = outputs()
            except (OSError, ValueError, sp.SubprocessError):
                sys.exit(5)
            if len(monitors) != 1:
                sys.exit(5)
            name, width, height = monitors[0]
            sys.exit(run(name, *dimensions(width,height), standby=True))
        with_mouse = sys.argv[-1:] == ["--mouse"]
        name, width, height = sys.argv[1:-1] if with_mouse else sys.argv[1:]
        width, height = int(width), int(height)
        if not (2 <= width <= MAX_W and 2 <= height <= MAX_H):
            raise ValueError()
        sys.exit(run(name, width, height, pc_mouse=with_mouse))
    except (OSError, KeyError, ValueError, TypeError, sp.SubprocessError, ImportError):
        sys.exit(2)

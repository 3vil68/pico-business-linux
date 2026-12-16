#!/usr/bin/python3 -B
# SPDX-License-Identifier: AGPL-3.0-or-later
"""One explicitly approved, view-only ScreenCast session. stdout is raw RGBA."""
import os
import resource
import secrets
import select
import signal
import stat
import sys

import gi
gi.require_version("Gst", "1.0")
from gi.repository import Gio, GLib, GLibUnix, Gst

SERVICE = "org.freedesktop.portal.Desktop"
OBJECT = "/org/freedesktop/portal/desktop"
CAST = "org.freedesktop.portal.ScreenCast"
REQUEST = "org.freedesktop.portal.Request"
SESSION = "org.freedesktop.portal.Session"
FLAGS = Gio.DBusCallFlags.NONE
NO_START = Gio.DBusCallFlags.NO_AUTO_START
PLUGINS = ("pipewiresrc", "queue", "videorate", "videoconvert", "videoscale", "capsfilter", "appsink")
V = GLib.Variant


def available(bus):
    # Do not activate a portal backend or request any stream during detection.
    owner = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                          "NameHasOwner", V("(s)", (SERVICE,)), None, NO_START, 400).unpack()[0]
    if owner:
        result = bus.call_sync(SERVICE, OBJECT, "org.freedesktop.DBus.Properties", "Get",
                               V("(ss)", (CAST, "AvailableSourceTypes")), None, NO_START, 500)
        return bool(result.unpack()[0] & 1)
    names = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                          "ListActivatableNames", None, None, NO_START, 400).unpack()[0]
    return SERVICE in names


def stream_source(source, fd, node, props):
    # Never use the default PipeWire connection or an unselected node.
    source.set_property("fd", fd)
    serial = props.get("pipewire-serial")
    if serial and source.find_property("target-object"):
        source.set_property("target-object", str(int(serial)))
    else:
        source.set_property("path", str(int(node)))
    if source.find_property("keepalive-time"):
        source.set_property("keepalive-time", 350)
    if source.find_property("on-disconnect"):
        source.set_property("on-disconnect", 2)


class Capture:
    def __init__(self, bus):
        self.bus = bus
        self.loop = GLib.MainLoop()
        self.status = 2
        self.ended = self.paused = False
        self.session = self.request = self.pipeline = self.fd = None
        self.pending = None
        self.writer = None
        self.owner = bus.get_unique_name()[1:].replace(".", "_")

    def end(self, status=0):
        self.status = status
        self.ended = True
        self.loop.quit()
        return False

    def control(self, _channel, event):
        if event & (GLib.IO_HUP | GLib.IO_ERR) or not os.read(0, 256):
            return self.end()
        return True  # Never interpret bytes as pointer input.

    def pause(self, value):
        self.paused = value
        if value and self.writer:
            GLib.source_remove(self.writer)
            self.writer = None
        if self.pipeline is not None:
            state = Gst.State.PAUSED if value else Gst.State.PLAYING
            if self.pipeline.set_state(state) == Gst.StateChangeReturn.FAILURE:
                return self.end(3)
        return True

    def ask(self, method, signature, args, options):
        token = "linuxvr" + secrets.token_hex(12)
        options["handle_token"] = V("s", token)
        path = OBJECT + "/request/" + self.owner + "/" + token
        answers = []
        def response(_bus, _name, _path, _iface, _signal, value):
            answers.append(value.unpack())
            self.loop.quit()
        watch = self.bus.signal_subscribe(SERVICE, REQUEST, "Response", path, None,
                                          Gio.DBusSignalFlags.NONE, response)
        self.request = path
        try:
            request = self.bus.call_sync(SERVICE, OBJECT, CAST, method,
                                         V(signature, (*args, options)), None, FLAGS, 3000)
            if request.unpack()[0] != path:
                raise ValueError("Unexpected portal request handle")
            if not self.ended and not answers:
                self.loop.run()
            if self.ended or not answers:
                raise InterruptedError()
            self.request = None
            code, result = answers[0]
            if code:
                raise PermissionError()
            return result
        finally:
            self.bus.signal_unsubscribe(watch)

    def acquire(self):
        token = "screen" + secrets.token_hex(12)
        result = self.ask("CreateSession", "(a{sv})", (), {"session_handle_token": V("s", token)})
        if result.get("session_handle") != OBJECT + "/session/" + self.owner + "/" + token:
            raise ValueError("Unexpected portal session handle")
        self.session = result["session_handle"]
        self.bus.signal_subscribe(SERVICE, SESSION, "Closed", self.session, None,
                                  Gio.DBusSignalFlags.NONE, lambda *_: self.end(3))
        options = {"types": V("u", 1), "multiple": V("b", False)}
        try:
            modes = self.bus.call_sync(SERVICE, OBJECT, "org.freedesktop.DBus.Properties", "Get",
                                       V("(ss)", (CAST, "AvailableCursorModes")), None, NO_START, 450)
            if modes.unpack()[0] & 2:
                options["cursor_mode"] = V("u", 2)
        except GLib.Error:
            pass
        self.ask("SelectSources", "(oa{sv})", (self.session,), options)
        result = self.ask("Start", "(osa{sv})", (self.session, ""), {})
        ((node, props),) = result["streams"]
        if not 0 < node < 0xffffffff or props.get("source_type", 1) != 1:
            raise ValueError("Invalid screen selection")
        handle, fds = self.bus.call_with_unix_fd_list_sync(
            SERVICE, OBJECT, CAST, "OpenPipeWireRemote", V("(oa{sv})", (self.session, {})),
            GLib.VariantType.new("(h)"), NO_START, 2500, None)
        self.fd = fds.get(handle.unpack()[0])
        if self.fd < 0:
            raise ValueError("Missing portal descriptor")
        return node, props

    def pipeline_for(self, node, props):
        # The final BGRx -> RGBA conversion allocates packed, opaque output even
        # when PipeWire supplied padded rows or a separate alpha channel.
        pipe = Gst.parse_launch(
            "pipewiresrc name=screen do-timestamp=true ! "
            "queue max-size-buffers=1 max-size-time=0 max-size-bytes=0 leaky=downstream ! "
            "videorate max-rate=24 drop-only=true ! videoconvert ! video/x-raw,format=BGRx ! "
            "videoscale add-borders=true ! video/x-raw,width=1920,height=1080,pixel-aspect-ratio=1/1 ! "
            "videoconvert ! video/x-raw,format=RGBA ! appsink name=rgba max-buffers=1 drop=true sync=false async=false")
        stream_source(pipe.get_by_name("screen"), self.fd, node, props)
        return pipe

    def pump(self):
        # Keep at most one frame in flight. Preserve a partial write over
        # pause/resume so that the receiving compositor never loses framing.
        if self.paused or self.writer:
            return True
        if self.pending is None:
            sample = self.sink.emit("try-pull-sample", 0)
            if sample is None:
                return True
            buf = sample.get_buffer()
            if buf.get_size() != 1920 * 1080 * 4:
                return self.end(3)
            self.pending = memoryview(buf.extract_dup(0, buf.get_size()))
        self.writer = GLib.io_add_watch(1, GLib.PRIORITY_DEFAULT, GLib.IO_OUT | GLib.IO_ERR | GLib.IO_HUP, self.write)
        return True

    def write(self, _channel, event):
        if event & (GLib.IO_HUP | GLib.IO_ERR):
            return self.end(3)
        try:
            # Bound work per dispatch so a close or pause always gets a turn.
            for _ in range(32):
                self.pending = self.pending[os.write(1, self.pending):]
                if not self.pending:
                    break
            else:
                return True
        except BlockingIOError:
            return True
        except OSError:
            return self.end(3)
        self.writer = self.pending = None
        return False

    def close(self, path, interface):
        if path:
            try:
                self.bus.call_sync(SERVICE, path, interface, "Close", None, None, NO_START, 150)
            except GLib.Error:
                pass

    def run(self):
        os.set_blocking(1, False)
        self.bus.connect("closed", lambda *_: self.end(3))
        # Stop on portal replacement as well as an explicit Session.Closed.
        def owner_changed(_bus, _name, _path, _iface, _signal, value):
            if value.unpack()[1]:
                self.end(3)
        self.bus.signal_subscribe("org.freedesktop.DBus", "org.freedesktop.DBus",
                                  "NameOwnerChanged", "/org/freedesktop/DBus", SERVICE,
                                  Gio.DBusSignalFlags.NONE, owner_changed)
        GLib.io_add_watch(0, GLib.PRIORITY_HIGH, GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR, self.control)
        for sig in (signal.SIGTERM, signal.SIGINT):
            GLibUnix.signal_add(GLib.PRIORITY_HIGH, sig, self.end)
        GLibUnix.signal_add(GLib.PRIORITY_HIGH, signal.SIGUSR1, lambda: self.pause(True))
        GLibUnix.signal_add(GLib.PRIORITY_HIGH, signal.SIGUSR2, lambda: self.pause(False))
        timer = GLib.timeout_add_seconds(120, lambda: self.end(2))
        try:
            node, props = self.acquire()
            GLib.source_remove(timer)
            self.pipeline = self.pipeline_for(node, props)
            self.sink = self.pipeline.get_by_name("rgba")
            GLib.timeout_add(10, self.pump)
            messages = self.pipeline.get_bus()
            messages.add_signal_watch()
            for event in ("message::error", "message::eos"):
                messages.connect(event, lambda *_: self.end(3))
            if self.pause(self.paused) and not self.ended:
                self.loop.run()
        except InterruptedError:
            pass
        finally:
            self.close(self.request, REQUEST)
            self.close(self.session, SESSION)
            if self.pipeline is not None:
                self.pipeline.set_state(Gst.State.NULL)
            if self.fd is not None:
                os.close(self.fd)
        return self.status


def main(args):
    if args not in (["--check"], ["--approved"]):
        return 2
    if args == ["--approved"] and not all(stat.S_ISFIFO(os.fstat(fd).st_mode) for fd in (0, 1)):
        return 2
    if args == ["--approved"]:
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        poll = select.poll()
        poll.register(0, select.POLLHUP | select.POLLERR)
        if poll.poll(0):
            return 0
    Gst.init(None)
    if not all(Gst.ElementFactory.find(name) for name in PLUGINS):
        return 2
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)
    if args == ["--check"]:
        return 0 if available(bus) else 2
    return Capture(bus).run()


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (GLib.Error, OSError, TypeError, ValueError, KeyError, RuntimeError):
        sys.exit(2)

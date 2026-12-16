# SPDX-License-Identifier: AGPL-3.0-or-later
"""Explicit per-connection permission for the local SteamVR dashboard viewer."""
import subprocess as sp
import sys
import threading
import time
import desktop_bridge as bridge
from view import Gtk, GLib, row, label, button, box, grow
from gi.repository import Gdk
from language import tr, LANG
import os


class Desktop:
    def __init__(self, app):
        self.app = app
        self.proc = self.choice = self.deadline = None
        self.state = self.error = ""
        self.remote = False
        self.pc_mouse = self.portal = False
        self.generation = 0
        self.suspended = False
        self.offered = False
        self.open_btn = button(tr("Desktop in VR"), self.dialog)
        self.stop_btn = button(tr("Stop sharing"), self.stop, "endshare")
        self.stop_btn.set_visible(False)

    def update(self):
        active = bool(self.proc or self.choice)
        remote_idle = self.remote and self.state not in ("OPEN", "CONTROL", "VIEW_ONLY")
        self.open_btn.set_label(tr("Reopen") if self.proc and not remote_idle else tr("Desktop in VR"))
        self.open_btn.set_visible(self.choice is None)
        self.open_btn.set_sensitive(not self.proc or self.state in ("OPEN", "CONTROL", "VIEW_ONLY", "PAUSED", "READY", "CARD"))
        self.stop_btn.set_visible(active)
        self.stop_btn.set_label(tr("Hide VR tab") if remote_idle else tr("Stop sharing"))

    def footer(self):
        if self.choice:
            return tr("Desktop sharing is ready for the next session. Connect your headset now.")
        if self.proc:
            if self.portal:
                if self.state == "PICK":
                    return tr("Select a monitor in the system dialog on your PC.")
                if self.state == "OPEN":
                    return tr("●  Desktop visible. View only, without mouse control or zoom.")
            return {"READY": tr("VR tab ready. Hold both thumbsticks for 2 seconds or open “Linux VR”."),
                    "CARD": tr("Point at “Mouse control” or “View only” and press the trigger."),
                    "CONTROL": tr("●  Press the trigger to click. Hold both thumbsticks for 2 seconds to zoom."),
                    "VIEW_ONLY": tr("Mouse control unavailable. You can still view the desktop."),
                    "OPEN": tr("●  Desktop visible. Hold both thumbsticks for 2 seconds to zoom."),
                    "PAUSED": tr("●  Sharing paused. Select “Linux VR” in the dashboard.")
                   }.get(self.state, tr("Preparing the SteamVR tab…"))
        return self.error

    def interrupted(self):
        # A quick reconnection may keep both app.started and app.revision.
        # Invalidate dialogs even if no helper is currently running.
        if self.suspended:
            return
        self.suspended = True
        if self.proc or self.choice:
            self.offered = False
            self.stop(tr("Desktop sharing stopped. You can share again after reconnecting."))
        else:
            self.generation += 1

    def recovered(self):
        self.suspended = False
        self.connected()

    def stop(self, error=""):
        self.generation += 1
        child, self.proc = self.proc, None
        self.choice = self.deadline = None
        self.pc_mouse = self.portal = False
        self.state, self.error = "", error
        self.remote = False
        if child:
            try:
                child.stdin.close()
            except OSError:
                pass
            try:
                child.wait(timeout=1.6)
            except sp.TimeoutExpired:
                child.kill()
                child.wait()
        self.update()
        self.app.render()

    def tick(self):
        if (not self.suspended and self.app.streaming and self.app.last_stats is not None
                and time.monotonic() - self.app.last_stats > 8):
            self.interrupted()
        if self.choice and time.monotonic() >= self.deadline:
            self.stop(tr("Desktop sharing permission expired. Start sharing again if needed."))

    def arm(self, monitor, mouse=False):
        if self.suspended and self.app.streaming:
            self.error = tr("Waiting for a new VR frame.")
            self.app.render()
            return
        if self.proc:
            self.stop()
        if not self.app.proc or self.app.proc.poll() is not None:
            self.app.toggle()
        if not self.app.proc or self.app.proc.poll() is not None:
            return
        self.choice = monitor
        self.pc_mouse = mouse
        self.deadline = time.monotonic() + 120
        self.error = ""
        self.update()
        self.app.home()
        self.app.render()
        if self.app.streaming:
            self.connected()

    def connected(self):
        self.tick()
        if self.suspended or self.proc or not self.app.streaming:
            return
        if self.choice:
            name, w, h = self.choice
            width, height = bridge.dimensions(w, h)
            args = [name, str(width), str(height)]
            if self.pc_mouse: args.append("--mouse")
            self.choice = self.deadline = None
            self.remote = False
        elif not self.offered and not self.app.smoke:
            self.remote = True
            args = ["--standby"]
        else:
            return
        self.start_viewer(args)

    def start_viewer(self, args):
        self.portal = args == ["--portal"]
        self.offered = True
        self.error = ""
        try:
            self.proc = sp.Popen([sys.executable, "-Bu", bridge.__file__, *args],
                                 stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.DEVNULL,
                                 env=dict(os.environ,PBS_LANGUAGE=LANG),
                                 start_new_session=True, bufsize=0)
        except OSError:
            self.stop(tr("Couldn't start desktop sharing."))
            return
        threading.Thread(target=self.listen, args=(self.proc,), daemon=True).start()
        self.update()
        self.app.render()

    def listen(self, child):
        with child.stdout as stream:
            for line in stream:
                GLib.idle_add(self.status, child, line.strip().decode("ascii", "replace"))
        GLib.idle_add(self.status, child, str(child.wait()))

    def status(self, child, state):
        if self.proc is not child:
            return
        self.app.event(self.app.revision,"PBS_DESKTOP "+state)
        if state in ("OPEN", "CONTROL", "VIEW_ONLY", "PAUSED", "READY", "CARD", "PICK"):
            self.state = state
            self.update()
            self.app.render()
        else:
            self.stop({"2": tr("Desktop unavailable. Check SteamVR and Xwayland."),
                       "3": tr("No desktop image received. Check SteamVR and your monitor."),
                       "4": tr("Sharing ended. Check your monitor and SteamVR."),
                       "5": tr("Select a monitor on your PC first to view it in VR."),
                       "6": tr("Screen sharing was cancelled, timed out or is unavailable."),
                       "7": tr("Screen sharing ended in the system portal.")
                      }.get(state, tr("Desktop sharing ended.")))

    def shortcut(self):
        if self.proc and self.app.streaming and not self.portal:
            try:
                self.proc.stdin.write(b"hold\n")
            except OSError:
                self.stop(tr("Sharing ended. Reopen the desktop view."))

    def portal_dialog(self, win, content):
        # A portal may only be opened by a PC click during the same live stream.
        # Nothing can be armed for the next connection or triggered from VR.
        if not self.app.streaming or self.suspended:
            content.append(label(tr("Connect the headset first, then open “Desktop in VR” on your PC.")))
            content.append(button(tr("Close"), win.close))
            return
        if self.proc:
            self.stop()
        generation, session, host = self.generation, self.app.started, self.app.proc
        warning = label(tr("The selected monitor, including notifications, is visible in VR. Sharing ends when you disconnect."))
        warning.set_max_width_chars(55)
        content.append(warning)
        content.append(label(tr("1920 × 1080  ·  View only  ·  No mouse control or zoom"), "value"))
        hint = label(tr("Checking screen sharing …"))
        hint.set_max_width_chars(55)
        content.append(hint)
        def select_monitor():
            if not win.get_visible() or not choose.get_sensitive():
                return
            win.close()
            if (generation != self.generation or self.suspended or self.proc or self.choice
                    or not self.app.streaming or session != self.app.started or host is None
                    or host is not self.app.proc or host.poll() is not None):
                return
            self.pc_mouse = self.remote = False
            self.start_viewer(["--portal"])
        choose = button(tr("Select monitor"), select_monitor, "main")
        choose.set_sensitive(False)
        content.append(row(grow(button(tr("Cancel"), win.close)), choose))
        def ready(available):
            if win.get_visible() and generation == self.generation:
                choose.set_sensitive(available)
                hint.set_text(tr("Confirm your choice in the system dialog on this PC.") if available else
                              tr("Screen sharing is unavailable. Check the desktop portal and GStreamer with PipeWire."))
        def probe():
            GLib.idle_add(ready, bridge.portal_available())
        threading.Thread(target=probe, daemon=True).start()

    def dialog(self):
        if self.proc and (not self.remote or self.state in ("OPEN","CONTROL","VIEW_ONLY")):
            try:
                self.proc.stdin.write(b"show\n")
            except OSError:
                self.stop(tr("Sharing ended. Reopen the desktop view."))
            return
        win = Gtk.Window(title=tr("Desktop in VR"), transient_for=self.app.win, modal=True,
                         destroy_with_parent=True)
        win.add_css_class("pbs")
        win.set_default_size(488, -1)
        keys = Gtk.EventControllerKey()
        def escape(controller, key, code, mods):
            if key == Gdk.KEY_Escape:
                win.close()
                return True
            return False
        keys.connect("key-pressed", escape)
        win.add_controller(keys)
        content = box(space=14, style="share")
        win.set_child(content)
        content.append(label(tr("View a monitor in your headset"), "title"))
        try:
            displays = bridge.outputs()
        except (OSError, ValueError, sp.SubprocessError):
            displays = []
        if not displays:
            self.portal_dialog(win, content)
        else:
            picker = Gtk.DropDown.new_from_strings([f"{name}    ·    {w} × {h}" for name,w,h in displays])
            content.append(picker)
            warning = label(tr("SteamVR shows the entire screen, including notifications. No recording is saved."))
            warning.set_max_width_chars(55)
            content.append(warning)
            use_mouse = Gtk.CheckButton(label=tr("Control the PC mouse with a VR controller"))
            content.append(use_mouse)
            details = label("", "value")
            def update(*_):
                w, h = bridge.dimensions(*displays[picker.get_selected()][1:])
                use_mouse.set_active(False)
                use_mouse.set_sensitive(bridge.supported(bridge.POINTER, displays[picker.get_selected()][0]))
                details.set_text(tr("{0} × {1}    ·    up to {2} fps    ·    2.5× zoom").format(w, h, bridge.FPS))
            picker.connect("notify::selected", update)
            update()
            content.append(details)
            generation = self.generation
            session = self.app.started
            active = self.app.streaming
            started = bool(self.app.proc)
            hint = tr("Sharing ends when you disconnect. Open the “Linux VR” tab in the dashboard.")
            if not active:
                hint = tr("Connect your headset within two minutes. Sharing applies to this session only.")
            content.append(label(hint))
            def enable():
                monitor = displays[picker.get_selected()]
                win.close()
                if generation != self.generation:
                    return
                if active and (not self.app.streaming or session != self.app.started):
                    return
                self.arm(monitor, use_mouse.get_active())
            text = tr("Show desktop") if active else (tr("Show on connection") if started else tr("Start Wi-Fi and share"))
            content.append(row(grow(button(tr("Cancel"), win.close)), button(text, enable, "main")))
        win.present()
        return win

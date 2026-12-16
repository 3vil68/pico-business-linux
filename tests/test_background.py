#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Exercise the GTK close policy under Xvfb without a desktop bus or VR service."""
import io
import ipaddress
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
sandbox = tempfile.TemporaryDirectory()
os.environ.update(HOME=sandbox.name, XDG_CONFIG_HOME=sandbox.name, XDG_CACHE_HOME=sandbox.name,
                  XDG_DATA_HOME=sandbox.name, XDG_RUNTIME_DIR=sandbox.name,
                  DBUS_SESSION_BUS_ADDRESS="unix:path=" + sandbox.name + "/no-bus",
                  GTK_A11Y="none", GSETTINGS_BACKEND="memory")
import launcher as p
import onboarding
from gi.repository import GLib


def fake_tray(on_open, on_wifi, on_quit, on_available):
    return Mock(available=False, closed=False, on_open=on_open, on_wifi=on_wifi,
                on_quit=on_quit, on_available=on_available)


class Flow(p.Control):
    def do_activate(self):
        first = self.win is None
        self.smoke = False  # Normal UI, retaining NON_UNIQUE from the constructor.
        super().do_activate()
        if first:
            GLib.idle_add(self.exercise)

    def start(self, ip):
        self.target = ip
        self.proc = self.wifi = Mock(stdin=io.StringIO())
        self.proc.poll.return_value = None
        self.event(self.revision, "PBS1 LISTEN")

    def exercise(self):
        try:
            assert self.background.get_active() == self.restarted
            assert self.listening and self.win.get_visible()
            if self.restarted:
                self.checked_tray = self.tray
                self.background.set_active(False)
                assert preference.read_text().strip() == "0"
                self.win.close()
            else:
                assert not self.tray
                self.background.set_active(True)
                assert preference.read_text().strip() == "1"
                tray = self.checked_tray = self.tray
                tray.available = True
                tray.on_available(True)
                for reopen in (self.activate, tray.on_open):
                    self.win.close()
                    assert not self.win.get_visible() and not self.closing
                    assert self.proc is self.wifi and not self.wifi.terminate.called
                    reopen()
                    assert self.win.get_visible()
                self.win.close()
                token = "a"*24
                self.event(self.revision, "PBS1 CONFIRM " + token)
                assert self.win.get_visible() and self.allow_btn.get_visible()
                self.win.close()
                assert not self.pending_request and not self.win.get_visible()
                assert self.wifi.stdin.getvalue().splitlines() == ["deny " + token]
                tray.available = False
                tray.on_available(False)
                assert self.win.get_visible() and self.proc is self.wifi
                tray.available = True
                tray.on_available(True)
                self.win.close()
                first = self.wifi
                tray.on_wifi()
                first.terminate.assert_called_once()
                assert self.proc is None and not self.listening
                tray.on_wifi()
                assert self.listening and self.proc is not first and not self.win.get_visible()
                tray.on_quit()
            self.ok = True
        finally:
            if not self.ok:
                self.quit()
        return False


with sandbox, patch.object(p, "Tray", fake_tray), patch.object(p, "core_files_present", return_value=True), \
        patch.object(p, "network", return_value=[ipaddress.ip_interface("192.0.2.4/24")]), \
        patch.object(p, "ufw_warning", return_value=False), patch.object(onboarding.preflight, "checks", return_value=[]):
    p.DATA.mkdir(parents=True, exist_ok=True)
    p.PEER_FILE.write_text("192.0.2.6")
    preference = p.DATA / "close-to-tray"
    for restarted in (False, True):
        app = Flow(True)
        app.restarted = restarted
        status = app.run([sys.argv[0]])
        assert status == 0 and app.ok and app.closing and app.proc is None
        app.checked_tray.close.assert_called_once()
        app.wifi.terminate.assert_called_once()
        assert app.wifi.stdin.closed
    print("PASS background opt-in, reopen, tray loss, quit, persistence and normal close")

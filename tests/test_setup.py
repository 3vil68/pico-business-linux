#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run the actual first-run GTK flow in Xvfb. No network or devices."""
import io
import ipaddress
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"app"))
sandbox = tempfile.TemporaryDirectory()
os.environ.update(HOME=sandbox.name, XDG_CONFIG_HOME=sandbox.name, XDG_CACHE_HOME=sandbox.name,
                  XDG_DATA_HOME=sandbox.name, GTK_A11Y="none", GSETTINGS_BACKEND="memory")
import launcher as p
import onboarding
from gi.repository import Gdk, GLib, Gtk

PC = ipaddress.ip_interface("192.0.2.4/24")
PEER = "192.0.2.6"
MISSING = [("binaries", "error", "Host", "Missing")]
READY = onboarding.preflight.CheckResults([("binaries", "ok", "Host", "OK"), ("desktop", "warn", "Desktop", "Optional")])
READY.only_codec="h264"


def labels(widget):
    if isinstance(widget, Gtk.Label):
        yield widget.get_text()
    child = widget.get_first_child()
    while child:
        yield from labels(child)
        child = child.get_next_sibling()


class Flow(p.Control):
    def do_activate(self):
        # Keep NON_UNIQUE to avoid contacting a running instance, but use the
        # normal first-run path rather than the noninteractive smoke-test path.
        self.smoke = False
        super().do_activate()
        self.stage = 0
        GLib.timeout_add(15, self.exercise)
        GLib.timeout_add_seconds(5, self.win.close)

    def start(self, ip):
        assert ip == PEER and self.proc is None
        self.proc = Mock(stdin=io.StringIO())
        self.proc.poll.return_value = None
        self.target = ip

    def exercise(self):
        wizard = self.setup
        try:
            assert wizard.shown()
            if not wizard.next.get_sensitive():
                return True
            if self.stage == 0:
                assert wizard.step == 0 and not wizard.checked and wizard.confirm
                assert wizard.next.get_label() == p.tr("Installation guide")
                assert any("make install" in text for text in labels(wizard.panel))
                wizard.next.emit("clicked")
                self.open_file.assert_called_once_with("BUILD.md")
                assert not p.PEER_FILE.exists() and self.proc is None
                assert wizard.recheck.get_sensitive()
                wizard.recheck.emit("clicked")
                self.stage = 1
                return True

            assert wizard.checked and checks.call_count == 2
            wizard.next.emit("clicked")
            assert wizard.step == 1 and wizard.approval.get_active()
            for invalid in ("not-an-ip", str(PC.ip), "198.51.100.1"):
                wizard.address.set_text(invalid)
                wizard.next.emit("clicked")
                assert wizard.step == 1 and wizard.info.has_css_class("err")
                assert not p.PEER_FILE.exists() and self.proc is None
            wizard.address.set_text(PEER)
            wizard.approval.set_active(False)
            wizard.address.emit("activate")
            assert wizard.step == 2 and not wizard.confirm
            self.key_pressed(None, Gdk.KEY_Escape, 0, 0)
            assert wizard.step == 1 and wizard.address.get_text() == PEER
            assert not wizard.approval.get_active()
            wizard.approval.set_active(True)
            wizard.next.emit("clicked")
            assert wizard.step == 2 and wizard.confirm and not p.PEER_FILE.exists()
            assert any("H.264" in text for text in labels(wizard.panel))
            wizard.next.emit("clicked")
            assert self.root.get_visible_child_name() == "home" and self.proc
            assert p.PEER_FILE.read_text().strip() == PEER
            assert p.Settings.load(p.DATA/"stream-settings.json").confirm
            assert p.Settings.load(p.DATA/"stream-settings.json").codec=="h264"
            self.event(self.revision, "PBS1 LISTEN")
            for key, action in (("a", "deny"), ("b", "cancel"), ("c", "allow")):
                token = key*24
                self.event(self.revision, "PBS1 CONFIRM "+token)
                assert self.allow_btn.get_visible() and self.deny_btn.get_visible()
                assert not self.confirm.get_sensitive() and PEER in self.message.get_text()
                if action == "cancel":
                    self.event(self.revision, "PBS1 CANCELLED")
                else:
                    btn = self.allow_btn if action == "allow" else self.deny_btn
                    btn.emit("clicked")
                assert not self.pending_request and not self.allow_btn.get_visible()
            assert self.proc.stdin.getvalue().splitlines() == ["deny "+"a"*24, "allow "+"c"*24]
            self.ok = True
            print("PASS initial checks, installation help, recheck, H.264 fallback, IP validation and PC approval")
        except Exception:
            self.win.close()
            raise
        self.win.close()
        return False


with sandbox, patch.object(p, "network", return_value=[PC]), \
        patch.object(p, "local_net", return_value=(str(PC.ip), None)), \
        patch.object(p, "ufw_warning", return_value=False), \
        patch.object(onboarding.preflight, "checks", side_effect=[MISSING, READY]) as checks:
    p.DATA = Path(sandbox.name)
    p.PEER_FILE = p.DATA/"neo3-ip"
    sim = Flow(True)
    sim.open_file = Mock()
    sim.run([sys.argv[0]])
    assert sim.ok

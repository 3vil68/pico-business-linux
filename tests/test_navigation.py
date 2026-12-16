#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Navigate the real GTK application without opening WLAN, audio or SteamVR."""
import sys, tempfile, ipaddress
from pathlib import Path
from unittest.mock import patch, Mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"app"))
import launcher as p
import techinfo
from gi.repository import Gdk
testnet=ipaddress.ip_interface("192.0.2.4/24")

class Flow(p.Control):
    def check_smoke(self):
        try:
            assert self.root.get_visible_child_name()=="settings"
            assert self.nav["network"].get_active()
            assert not self.proc and self.entry.get_sensitive()
            self.entry.set_text("192.0.2.4")
            self.done.emit("clicked")
            assert self.fault and not p.PEER_FILE.exists() and self.nav["network"].get_active()
            self.entry.set_text("192.0.2.11")
            self.done.emit("clicked")
            assert self.root.get_visible_child_name()=="home"
            assert p.PEER_FILE.read_text().strip()=="192.0.2.11" and not self.proc
            self.key_pressed(None,Gdk.KEY_F1,0,0)
            assert self.options.get_visible_child_name()=="help"
            self.key_pressed(None,Gdk.KEY_Escape,0,0)
            assert self.root.get_visible_child_name()=="home"
            self.key_pressed(None,Gdk.KEY_comma,0,Gdk.ModifierType.CONTROL_MASK)
            assert self.options.get_visible_child_name()=="video"
            for name,btn in self.nav.items():
                btn.emit("clicked")
                assert self.options.get_visible_child_name()==name
            self.diag.emit("clicked")
            assert self.options.get_visible_child_name()=="diagnosis"
            self.back.emit("clicked")
            self.quick.emit("clicked")
            assert self.options.get_visible_child_name()=="video"
            self.modes[4].set_active(True)
            self.hz.set_selected(1)
            self.codec.set_selected(1)
            self.rate_ctl.set_value(91)
            assert self.pending
            self.home()
            assert not self.pending
            assert p.Settings.load(p.DATA/"stream-settings.json")==self.settings
            assert self.settings.quality==4 and self.settings.bitrate==91 and self.settings.codec=="h264"
            self.event(self.revision-1,"PBS1 REQUEST")
            assert not self.requested
            for event in ("PBS1 LISTEN","PBS1 REQUEST","PBS_LEGACY DRIVER 1","PBS_LEGACY TRACKING","PBS_LEGACY STREAMING"):
                self.event(self.revision,event)
            assert self.devices.get_visible_child_name()=="live" and self.live_hint.get_visible()
            assert not self.entry.get_sensitive() and not self.testbox.get_sensitive()
            assert self.sharp.get_sensitive() and self.buffer.get_sensitive()
            assert not self.codec.get_sensitive() and not self.reset_btn.get_sensitive()
            self.event(self.revision,"PBS_LEGACY CAPTURE frames=0 elapsed_ms=5000 queued=0")
            self.last_stats-=10
            self.tick()
            assert self.headline.get_text()==p.tr("SteamVR paused")
            assert self.desktop.suspended and not self.live_hint.get_visible()
            self.event(self.revision,"PBS_LEGACY STATS frames=450 elapsed_ms=5000")
            assert self.live_hint.get_visible() and not self.desktop.suspended
            self.event(self.revision,"PBS_LEGACY DRIVER 0")
            assert not self.live_hint.get_visible() and self.desktop.suspended
            self.event(self.revision,"PBS_LEGACY DISCONNECTED")
            self.event(self.revision,"PBS1 IDLE")
            assert not self.requested and self.listening
            assert self.prefer_settings.get_visible() and self.rate_ctl.get_sensitive()
            print("PASS first start, IP validation, all pages, shortcuts, slider flush, stream locks, standby and reconnect")
            self.ok=True
        finally:
            self.win.close()
        return False

with tempfile.TemporaryDirectory() as td, patch.object(p,"network",return_value=[testnet]), \
        patch.object(p,"local_net",return_value=("192.0.2.4",None)), patch.object(techinfo,"details",return_value=[]), \
        patch.object(p.Control,"start",side_effect=AssertionError("unexpected start")):
    p.DATA=Path(td)
    p.PEER_FILE=p.DATA/"neo3-ip"
    sim=Flow(True)
    sim.run([sys.argv[0]])
    assert sim.ok

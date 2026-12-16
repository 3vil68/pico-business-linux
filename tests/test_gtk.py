"""Check the GTK state and IP validation without connecting to a headset."""
import ipaddress,sys,os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"app"))
import launcher as p
net=[ipaddress.ip_interface("192.0.2.4/24")]
for ip in ("127.0.0.1","0.0.0.0","", "10.1.1.1", "192.0.2.4","192.0.2.0","192.0.2.255", "192.0.2.12; whoami"):
    try:p.validate(ip,net)
    except ValueError:pass
    else:raise AssertionError(ip)
assert p.validate("192.0.2.6",net)=="192.0.2.6"
class Sim(p.Control):
    def check_smoke(self):
        try:
            assert not self.proc
            self.modes[4].set_active(True)
            assert self.settings.quality==4 and self.settings.bitrate==60
            self.rate_ctl.set_value(29)
            self.hz.set_selected(1)
            self.mic.set_active(True)
            self.buffer.set_active(True)
            self.haptics.set_active(False)
            assert self.settings.bitrate==29 and self.settings.hz==90
            assert self.settings.buffered and not self.settings.haptics
            self.defaults()
            # Reset on the video page leaves unrelated audio/controller choices alone.
            assert self.settings==p.Settings(haptics=False) and self.mic.get_active()
            self.mic.set_active(False)
            self.haptics.set_active(True)
            assert self.settings==p.Settings()
            self.target="192.0.2.6"
            for event in ("PBS1 LISTEN", "PBS1 SEEN 1.2.10", "PBS1 REQUEST", "PBS1 ACCEPTED",
                          "PBS_LEGACY DRIVER 1", "PBS_LEGACY TRACKING","PBS_LEGACY STREAMING",
                          "PBS_LEGACY STATS frames=360 bytes=12345 elapsed_ms=5000"):
                self.event(self.revision,event)
            self.event(self.revision,"PICO Business 1.2 audio connected")
            self.event(self.revision,"PBS1 BATTERY 80 50 60")
            assert self.audio and self.battery.get_text()==p.tr("Battery")+" 80 %   L 50 %   R 60 %"
            assert not self.rate_ctl.get_sensitive() and self.sharp.get_sensitive()
            assert self.tracking and self.streaming and self.driver and self.rate==72
            self.event(self.revision,"PBS_LEGACY STATS frames=360 bytes=12345 elapsed_ms=5000 packet_median_us=8100 packet_p95_us=9200")
            assert self.video_ms==8.1 and self.video_p95_ms==9.2
            self.event(self.revision,"PBS1 IDLE")
            assert not self.tracking and not self.streaming and self.listening
            assert self.rate_ctl.get_sensitive()
            assert self.video_ms is None and self.video_p95_ms is None
            self.ok=True
            print("PASS IP, GTK, tracking, video and disconnect")
        finally:self.win.close()
        return False
os.umask(0o077)
with TemporaryDirectory() as t, patch.object(p,"network",return_value=net), patch.object(p,"ufw_warning",return_value=False):
    p.DATA=Path(t)
    p.PEER_FILE=p.DATA/"no-target"
    app=Sim(True)
    app.run([sys.argv[0]])
    assert app.ok

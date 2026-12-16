"""No SteamVR instance, no real monitor. Test permissions and control-pipe lifetime."""
from pathlib import Path
import os, sys, tempfile, time, subprocess as sp
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]/"app"
sys.path.insert(0,str(ROOT))
import launcher as p
import desktop_bridge as bridge
from gi.repository import Gtk

monitor=("TEST-1",3840,2160)
assert bridge.dimensions(*monitor[1:])==(2560,1440)
assert bridge.dimensions(1080,1920)==(810,1440)
assert bridge.dimensions(800,480)==(800,480)
assert bridge.dimensions(5120,1440)==(2560,720)
# Exercise the real pixel pipe in software without connecting to any desktop.
with sp.Popen([bridge.SCREEN, "--test", "--width","320","--height","180","--fps","30"],
              stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.DEVNULL) as cp:
    try:
        rgba=cp.stdout.read(320*180*4*4)
        assert len(rgba)==320*180*4*4
    finally:
        cp.terminate()
        cp.wait(1)
args=[bridge.OVERLAY,"--check-stream","--width","320","--height","180"]
assert sp.check_output(args,input=rgba,timeout=2).splitlines()==[b'READY',b'FRAME',b'FRAMES 4']
assert sp.run(args,input=rgba[:-1],capture_output=True,timeout=2).returncode
class TestApp(p.Control):
    def check_smoke(self):
        try:
            d=self.desktop
            self.proc=sp.Popen([sys.executable,'-c','import time; time.sleep(10)'],stdin=sp.PIPE)
            def signal(line): self.event(self.revision,line)
            assert not d.choice and not d.proc and not d.stop_btn.get_visible()
            with patch.object(bridge,"outputs",return_value=[monitor]):
                win=d.dialog()
                win.get_child().get_last_child().get_first_child().emit('clicked')
                assert not d.choice and not d.proc
                win=d.dialog()
                win.get_child().get_last_child().get_last_child().emit('clicked')
            assert d.choice==monitor and not d.proc and d.stop_btn.get_visible()
            signal("PBS1 IDLE")
            assert d.choice==monitor
            d.deadline=time.monotonic()-1
            d.tick()
            assert d.error and not d.choice
            d.arm(monitor)
            signal("PBS1 REQUEST")
            signal("PBS1 TIMEOUT")
            assert not d.choice and not d.proc
            signal("PBS1 IDLE")
            signal("PBS1 REQUEST")
            signal("PBS_LEGACY STREAMING")
            assert not d.proc # never starts without approval
            with tempfile.TemporaryDirectory() as tmp:
                fake=Path(tmp)/"mock.py"
                fake.write_text("import sys\nwhile sys.stdin.buffer.read(1):pass\n")
                with patch.object(bridge,"__file__",str(fake)):
                    d.arm(monitor)
                    first=d.proc
                    assert first and d.stop_btn.get_visible()
                    d.status(first,"OPEN")
                    assert any(t in self.foot.get_text() for t in ("angezeigt", "visible"))
                    d.status(first,"PAUSED")
                    assert any(t in self.foot.get_text() for t in ("pausiert", "paused"))
                    d.open_btn.emit("clicked")
                    signal("PBS_LEGACY DISCONNECTED")
                    assert first.poll()==0 and not d.choice and not d.proc
                    signal("PBS_LEGACY STREAMING")
                    assert not d.proc
                    d.arm(monitor)
                    d.status(first,"OPEN")
                    assert not d.state
                    d.stop_btn.emit("clicked")
                    assert not d.proc and not d.stop_btn.get_visible()
                    assert self.streaming
                    d.arm(monitor)
                    signal("PBS1 IDLE")
                    assert not d.proc
            self.ok=True
            print("PASS synthetic desktop frames, GTK selection, cancel, expiry, disconnect, pause, reopen and stop")
        finally:
            self.win.close()
        return False

with tempfile.TemporaryDirectory() as t:
    p.DATA=Path(t)
    p.PEER_FILE=p.DATA/"no-target"
    app=TestApp(True)
    app.run([sys.argv[0]])
    assert app.ok

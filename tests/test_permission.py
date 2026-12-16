#!/usr/bin/python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Test the real visibility/permission loop with fake helpers and no VR, screen or mouse access."""
import os,sys,signal,subprocess as sp,tempfile,io,time
from pathlib import Path
from unittest.mock import patch,Mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"app"))
import desktop_bridge as b
from desktop_card import choose
from desktop_input import Pointer

for x,y,out in ((0,.5,None),(.2,.3,None),(.2,.38,"control"),(.5,.62,"control"),
                (.53,.5,None),(.8,.5,"view"),(.85,.65,None),(.2,.9,None)):
    assert choose(x,y,True)==out
assert choose(.28,.5,False)=="view"
pointer=Pointer(None,None)
pointer.proc=Mock(stdin=io.BytesIO())
capture=Mock(stdin=io.BytesIO())
def post(line):
    return pointer.event(line,False,True)
with patch('desktop_input.time.monotonic',return_value=1.0) as clock:
    post(b"M 150000 260000")
    post(b"D 1 200000 500000")
    assert not pointer.proc.stdin.getvalue()
    pointer.allow()
    post(b"U 1 200000 500000")
    post(b"D 1 200000 500000")
    post(b"S 1")
    assert not pointer.proc.stdin.getvalue()
    clock.return_value=1.3
    post(b"M 150000 260000")
    post(b"D 1 150000 260000")
    post(b"D 1 150000 260000")
    pointer.zoom(capture)
    assert capture.stdin.getvalue()==b'Z 90000 156000\n'
    post(b"D 1 30000 50000")
    clock.return_value=1.6
    post(b"M 150000 260000")
    post(b"D 2 0 0")
    post(b"U 2 1000000 1000000")
    post(b"S -1")
    post(b"D 4 750000 250000")
    post(b"R")
    post(b"U 4 750000 250000")
    pointer.zoom(capture)
    assert capture.stdin.getvalue().endswith(b'F\n')
    assert pointer.proc.stdin.getvalue().splitlines()==[
        b"M 150000 260000",b"D 1 150000 260000",b"R",b"M 150000 260000",
        b"D 2 90000 156000",b"U 2 490000 556000",b"S -1",b"D 4 390000 256000",b"R"]
print("PASS card targets, no click through, zoom, drag, scroll, release on focus loss")

with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp)
    def fake(name, body):
        path=root/name
        path.write_text("#!/usr/bin/python3 -u\nimport sys,os,time,signal\nfrom pathlib import Path\nroot=Path(__file__).parent\n"+body)
        path.chmod(0o700)
        return path
    overlay=fake("overlay",r"""
signal.signal(signal.SIGUSR2,lambda *_:None)
print('READY')
assert len(sys.stdin.buffer.read(320*180*4))==320*180*4
print('FRAME\nVISIBLE 0')
time.sleep(.03)
print('D 1 250000 500000')
time.sleep(.03)
assert not (root/'captured').exists()
print('VISIBLE 1\nD 1 250000 500000\nU 1 250000 500000')
assert len(sys.stdin.buffer.read(320*180*4))==320*180*4
print('LIVE\nD 1 250000 500000\nU 1 250000 500000')
time.sleep(.32)
print('M 100000 200000\nD 1 100000 200000')
time.sleep(.08)
print('VISIBLE 0\nM 800000 900000\nU 1 800000 900000')
time.sleep(.15)
print('VISIBLE 1\nD 1 750000 500000\nU 1 750000 500000')
time.sleep(.05)
print('LIVE')
time.sleep(.3)
print('M 333000 333000\nD 1 333000 333000\nU 1 333000 333000')
time.sleep(.05)
print('VISIBLE 0')
""")
    capture=fake("screen",r"""
signal.signal(signal.SIGUSR1,lambda *_:None)
signal.signal(signal.SIGUSR2,lambda *_:None)
(root/'captured').touch()
sys.stdout.buffer.write(bytes(320*180*4))
time.sleep(5)
""")
    helper=fake("pointer",r"""
print('READY')
if sys.argv[1]=='--check':sys.exit()
with (root/'events').open('a') as f:
    f.write('START\n')
    for line in sys.stdin:f.write(line)
    f.write('EOF\n')
""")
    r,w=os.pipe()
    try:
        status=io.StringIO()
        with patch.multiple(b,POINTER=helper,SCREEN=capture,OVERLAY=overlay,runtime=lambda:tmp), patch("sys.stdout",status):
            assert b.run("TEST",320,180,control=r,standby=True)==4
        assert status.getvalue().splitlines()==["READY","CARD","CONTROL","READY","CARD","OPEN","READY"],status.getvalue()
        assert (root/'events').read_text().splitlines()==["START","M 100000 200000","D 1 100000 200000","EOF"]
    finally:
        os.close(r)
        os.close(w)
    print("PASS no control while hidden or read-only, automatic pointer EOF on tab change")

    # A PC-approved session may already have a process, but must see a
    # successful visible upload before creating or moving the pointer.
    (root/'events').unlink()
    blocked=fake("blocked",r"""
signal.signal(signal.SIGUSR2,lambda *_:None)
print('READY')
assert len(sys.stdin.buffer.read(320*180*4))==320*180*4
print('FRAME\nVISIBLE 1\nM 800000 900000\nD 1 800000 900000')
time.sleep(.35)
assert not (root/'events').exists()
print('LIVE')
time.sleep(.35)
print('M 100000 200000\nD 1 100000 200000')
time.sleep(5)
""")
    r,w=os.pipe()
    try:
        status=io.StringIO()
        with patch.multiple(b,POINTER=helper,SCREEN=capture,OVERLAY=blocked,runtime=lambda:tmp), patch("sys.stdout",status):
            start=time.monotonic()
            assert b.run("TEST",320,180,control=r,pc_mouse=True)==4
            assert 1.5 < time.monotonic()-start < 4
        assert status.getvalue().splitlines()==["CONTROL"]
        assert (root/'events').read_text().splitlines()==["START","M 100000 200000","D 1 100000 200000","EOF"]
    finally:
        os.close(r)
        os.close(w)
    print("PASS PC approval, first fresh frame, frozen upload revokes pointer")

    # Hold both sticks again after two seconds to approve view-only with no mouse.
    (root/'events').unlink()
    (root/'captured').unlink()
    readonly=fake("readonly",r"""
signal.signal(signal.SIGUSR2,lambda *_:None)
print('NO_MOUSE\nREADY')
assert len(sys.stdin.buffer.read(320*180*4))==320*180*4
print('FRAME\nVISIBLE 1')
signal.alarm(5)
assert len(sys.stdin.buffer.read(320*180*4))==320*180*4
print('LIVE\nM 100000 200000\nD 1 100000 200000')
time.sleep(.05)
""")
    r,w=os.pipe()
    try:
        class Status(io.StringIO):
            def write(self, text):
                if text=="CARD":
                    assert not (root/'captured').exists()
                    clock.offset=2.1
                    os.write(w,b"hold\n")
                return super().write(text)
        clock=Mock(offset=0.)
        clock.monotonic=lambda:time.monotonic()+clock.offset
        status=Status()
        with patch.multiple(b,POINTER=helper,SCREEN=capture,OVERLAY=readonly,runtime=lambda:tmp,time=clock), patch("sys.stdout",status):
            assert b.run("TEST",320,180,control=r,standby=True)==4
        assert status.getvalue().splitlines()==["CARD","OPEN"],status.getvalue()
        assert (root/'captured').exists() and not (root/'events').exists()
    finally:
        os.close(r)
        os.close(w)
    print("PASS second hold can start view-only without a pointer")

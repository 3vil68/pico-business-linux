#!/usr/bin/python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Simulate the desktop lifetime without loading GTK or contacting devices."""
import ast
import io
import re
import sys
import time
from pathlib import Path
from unittest.mock import Mock

ROOT=Path(__file__).resolve().parents[1]/"app"
sys.path.insert(0,str(ROOT))
from desktop_input import Pointer

def methods(file, class_name, names):
    # Extract the real event methods, excluding GTK and every app side effect.
    module=ast.parse((ROOT/file).read_text())
    cls=next(node for node in module.body if isinstance(node,ast.ClassDef) and node.name==class_name)
    cls.bases=[]
    cls.body=[node for node in cls.body if isinstance(node,ast.FunctionDef) and node.name in names]
    context=dict(tr=lambda s:s,re=re,time=time,DATA=ROOT/'no-log-directory')
    exec(compile(ast.Module([cls],type_ignores=[]),file,'exec'),context)
    return context[class_name]

App=methods("launcher.py","Control",{"event","tick"})
Desktop=methods("desktop_view.py","Desktop",{"stop","tick","interrupted","recovered","arm","update"})
failures=[]
for event in ["PBS_LEGACY DISCONNECTED reason=tracking timeout", "PBS1 TIMEOUT",
              "PBS1 NO_VIDEO","PBS_LEGACY DRIVER 0", "PBS_LEGACY VIDEO_RETRY reason=write timeout",
              "silent"]:
    app=App()
    d=Desktop()
    d.app=app
    app.desktop=d
    app.history=[]
    app.recent=[]
    app.revision=1
    app.streaming=app.requested=app.driver=app.tracking=True
    app.render=Mock()
    app.last_stats=time.monotonic()-(10 if event=="silent" else 0)
    d.proc=child=Mock()
    d.choice=d.deadline=None
    d.state="CONTROL"
    d.pc_mouse=True
    d.remote=d.offered=True
    d.generation=0
    d.suspended=False
    d.update=Mock()
    if event=="silent":app.tick()
    else:app.event(1,event)
    problem=not child.stdin.close.called or d.proc is not None or d.pc_mouse
    print(event,"UNSAFE" if problem else "stopped")
    if problem:failures.append(event)
    assert d.generation > 0
    if event.startswith(("PBS_LEGACY DRIVER", "PBS_LEGACY VIDEO_RETRY", "silent")):
        d.connected=Mock()
        assert d.suspended and app.streaming and not d.offered
        d.arm(("TEST",320,180),True)
        assert not d.choice and not d.pc_mouse
        if not app.driver:
            app.event(1,"PBS_LEGACY STATS frames=145 elapsed_ms=2000")
            assert d.suspended
            app.event(1,"PBS_LEGACY DRIVER 1")
        app.event(1,"PBS_LEGACY STATS frames=145 elapsed_ms=2000")
        assert not d.suspended and not d.choice and not d.pc_mouse
        d.connected.assert_called_once_with()

pointer=Pointer(None,None)
pointer.proc=Mock(stdin=io.BytesIO())
pointer.allow()
pointer.block_until=0
for line in [b"M 250000 250000",b"D 1 250000 250000",b"R",
             b"D 1 700000 500000",b"S 1",b"U 1 700000 500000"]:
    pointer.event(line,False,True)
after=pointer.proc.stdin.getvalue().split(b'R\n')[-1]
print("post-focus events",after)
if after:failures.append("queued input after FocusLeave")
pointer.event(b"M 500000 200000",False,True)
pointer.event(b"D 1 500000 200000",False,True)
assert pointer.proc.stdin.getvalue().endswith(b"D 1 500000 200000\n")
p=Pointer(None,None)
press=p.event(b"D 1 250000 500000",True,True)
p.event(b"R",True,True)
release=p.event(b"U 1 250000 500000",True,True)
print("card click interrupted",press,release)
if press or release:failures.append("card approved before release")
p.event(b"M 250000 500000",True,True)
assert not p.event(b"D 1 250000 500000",True,True)
assert not p.event(b"U 1 750000 500000",True,True)
assert not p.event(b"D 1 250000 500000",True,True)
assert p.event(b"U 1 250000 500000",True,True)=="control"
if failures:raise AssertionError(failures)
print("PASS desktop interruption cutoff, focus release and cancelled approval")

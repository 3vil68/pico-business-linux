#!/usr/bin/python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Synthetic preflight tests, without a GPU, network, display, input or subprocesses."""
import os
from pathlib import Path
import struct
import sys
import time
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"app"))
import preflight as p

ids = "platform steam steamvr tools binaries gpu encoder audio desktop pointer".split()
caps = {"wl_output": 4, "wl_shm": 1, "zwlr_screencopy_manager_v1": 3,
        "zwlr_virtual_pointer_manager_v1": 2}

def probe(**changes):
    values = dict(_steamvr=lambda:True, _abi=lambda *_:True, select_gpu=lambda *_:"AMD",
                  _run=lambda *_:b"", _registry=lambda *_:caps, _encode=lambda *_:True)
    with patch.multiple(p, **(values|changes)), patch.object(p.platform,"system",return_value="Linux"), \
            patch.object(p.platform,"machine",return_value="x86_64"), \
            patch.object(p.shutil,"which",return_value="/usr/bin/test"):
        results = p.checks()
    assert [row[0] for row in results]==ids
    assert all(title and message for _,_,title,message in results)
    return {key:sev for key,sev,_,_ in results}

assert set(probe().values())=={"ok"}
assert probe(_encode=lambda _,codec,deadline:codec=="h264")["encoder"]=="warn"
assert probe(_encode=lambda *_:False)["encoder"]=="error"
assert probe(_abi=lambda *_:False)["binaries"]=="error"
assert probe(_steamvr=lambda:False)["steamvr"]=="warn"
assert probe(_registry=lambda *_:caps|{"zwlr_virtual_pointer_manager_v1":1})["pointer"]=="warn"
no_view = probe(_registry=lambda *_:{})
assert no_view["desktop"]==no_view["pointer"]=="warn" and no_view["encoder"]=="ok"
encoder = Mock(side_effect=AssertionError("must skip hardware"))
assert probe(_run=lambda *_:b"1234", _encode=encoder)["encoder"]=="warn"
assert probe(select_gpu=Mock(side_effect=ValueError), _encode=encoder)["gpu"]=="error"

with patch.object(p,"_run",return_value=b"\0\0\0\1x") as cmd:
    assert p._encode("AMD","hevc",0)
    args,_,timeout,raw = cmd.call_args.args
    assert args[args.index("-i")+1]=="pipe:0" and args[-1]=="pipe:1"
    assert timeout<=1.5 and len(raw)==640*384*3//2
    assert "hevc_vaapi" in args and "rawvideo" in args

with patch.object(p.sp,"run",side_effect=p.sp.TimeoutExpired("test",.1)) as stub:
    assert p._run(["test"],time.monotonic()-.01) is None and not stub.called
    assert p._run(["test"],time.monotonic()+.2) is None
    assert 0<stub.call_args.kwargs["timeout"]<=.2

# Fragmented wl_registry replies. Only get_registry + sync may be sent.
wire = b""
for i,(key,version) in enumerate(caps.items()):
    name = key.encode()+b"\0"
    padded = name+b"\0"*((-len(name))%4)
    wire += struct.pack("=4I",2,(20+len(padded))<<16,i,len(name))+padded+struct.pack("=I",version)
wire += struct.pack("=3I",3,12<<16,42)
fake=Mock()
with patch.dict(os.environ,WAYLAND_DISPLAY="/synthetic"), \
        patch.object(Path,"is_socket",return_value=True), \
        patch.object(os,"stat",return_value=Mock(st_uid=os.getuid())), \
        patch.object(p.socket,"socket") as opened:
    opened.return_value.__enter__.return_value=fake
    fake.recv.side_effect=[wire[:5],wire[5:31],wire[31:]]
    assert p._registry(time.monotonic()+1)==caps
    fake.sendall.assert_called_once_with(struct.pack("=6I",1,(12<<16)|1,2,1,12<<16,3))
    opened.assert_called_once_with(p.socket.AF_UNIX,p.socket.SOCK_STREAM)

fields=[("CPU","AMD Ryzen"),("Distribution","Linux"),(p.tr("Session"),"private-host"),
        (p.tr("Graphics"),"AMD Radeon"),(p.tr("Graphics")+" 2","PICO Neo3 Pro"),("Kernel","192.168.10.11"),
        ("GTK","/home/test"),("Mesa","serial 501"),("SteamVR","fd80::35"),
        ("Hostname","secret"),("Other","private data")]
with patch.object(p.techinfo,"details",return_value=[("Fake",fields)]):
    report=p.bug_specs()
    assert all(s in report for s in ("AMD Ryzen","AMD Radeon","Linux"))
    assert not any(s in report for s in ("PICO","private","192.168","home","serial","fd80","secret"))
print("PASS readiness, partial codec support, active sessions, deadlines, Wayland metadata and privacy")

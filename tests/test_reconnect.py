#!/usr/bin/python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Real UDP loopback with a dummy engine. No SteamVR, audio devices or headset."""
import json, os, shutil, socket, subprocess as sp, sys, tempfile, time
from pathlib import Path
src=Path(__file__).resolve().parents[1]/"app"
ip='127.0.0.1'

def receive(kind, until=6):
    deadline=time.monotonic()+until
    while time.monotonic()<deadline:
        udp.settimeout(max(.01,deadline-time.monotonic()))
        data,addr=udp.recvfrom(1024)
        assert addr==(ip,29875)
        msg=json.loads(data[2:])
        if msg["cmdType"]==kind:
            return msg
    raise AssertionError(f'missing packet {kind}')

def request(kind):
    data=dict(cmdType=kind,cmdObject=dict(app_version="1.2.10",connection_mode=1))
    udp.sendto(b"\x8b\x2a"+json.dumps(data).encode(),(ip,29875))

with tempfile.TemporaryDirectory() as folder, socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as udp:
    base=Path(folder)
    udp.bind((ip,29889))
    for file in ("business1.py","stream_settings.py","language.py","headset.py","de.json"):
        shutil.copy(src/file,base)
    dummy=base/'bin/pbs-wlan'
    dummy.parent.mkdir()
    dummy.write_text("""#!/usr/bin/python3 -u
from pathlib import Path
import time,os
with Path('runs').open('a') as f: f.write(os.getenv('PBS_MIC','0'))
print("PBS_LEGACY READY")
print("PBS_LEGACY TRACKING")
time.sleep(.12)
if Path('runs').read_text()=='1':
    print("PBS_LEGACY DISCONNECTED")
time.sleep(20)
""")
    dummy.chmod(0o755)
    env={k:v for k,v in os.environ.items() if not k.startswith('PBS_')}
    env.update(HOME=str(base),PBS_MIC='1')
    child=sp.Popen([sys.executable,'-Bu',base/'business1.py',ip,'45000','h265','--control'],
                   stdin=sp.PIPE,cwd=base,env=env)
    try:
        first=receive(1001)
        assert first["enableMic"]==1
        request(3002)
        assert receive(2001)["pcLinkId"]==first["pcLinkId"]
        receive(1002)
        second=receive(1001)
        assert first['deviceId']==second['deviceId'] and first["pcLinkId"]!=second["pcLinkId"]
        assert second['enableMic']==0
        request(3001)
        receive(1001)
        assert (base/'runs').read_text()=='1'
        request(3002)
        assert receive(2001)['pcLinkId']==second['pcLinkId']
        assert (base/'runs').read_text()=='10'
        request(3003)
        third=receive(1001)
        assert third['pcLinkId']!=second['pcLinkId'] and third['enableMic']==0
        assert child.poll() is None
        child.stdin.close()
        receive(1002)
        assert child.wait(3)==0
        print("PASS tracking loss, old connection retired, new discovery, microphone reset, reconnect, explicit disconnect and exit")
    finally:
        if child.poll() is None:child.terminate()
        child.wait(5)

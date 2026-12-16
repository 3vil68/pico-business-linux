"""Loopback-only cutoff test using the real host, without a headset."""
import subprocess,sys,json,time,socket
from pathlib import Path
out=Path(sys.argv[1]).resolve()
with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as client:
    client.bind(('127.0.0.1',29889))
    client.settimeout(4)
    h=subprocess.Popen([sys.executable,'-Bu',out/'business1.py','127.0.0.1','30000','h265','--quick-test'])
    try:
        assert json.loads(client.recv(1024)[2:])['cmdType']==1001
        entry=time.monotonic()
        client.sendto(b'\x8b\x2a{"cmdType":3002,"cmdObject":{"app_version":"1.2.10"}}',('127.0.0.1',29875))
        ready=False
        while time.monotonic()-entry<23:
            b=client.recv(1024)
            if b[:2]!=b'/>':continue
            kind=json.loads(b[2:])['cmdType']
            if kind==2001:ready=True
            if kind==1002:break
            client.sendto(b'\x8b\x2a{"cmdType":3001,"cmdObject":{"app_version":"1.2.10"}}',('127.0.0.1',29875))
        elapsed=time.monotonic()-entry
        assert ready and kind==1002 and 19.95<elapsed<20.5, (ready,kind,elapsed)
        assert h.wait(timeout=4)==0
        print("PASS 20 s auto-stop, actual",round(elapsed,3),"s")
    finally:
        if h.poll() is None:h.terminate()
        h.wait(timeout=5)

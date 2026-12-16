#!/usr/bin/python3
"""Exercise the actual WLAN control process on loopback. No SteamVR, audio or headset."""
import json,os,socket,subprocess,sys,time
from pathlib import Path
base=Path(__file__).resolve().parents[1]/"app"
sys.path.insert(0,str(base))
from stream_settings import Settings
from dataclasses import asdict
ip='127.0.0.1'

def receive(client,match):
    end=time.monotonic()+3
    client.settimeout(3)
    while time.monotonic()<end:
        raw,addr=client.recvfrom(1024)
        assert addr==(ip,29875)
        packet=json.loads(raw[2:])
        if match(packet):
            return packet
    raise AssertionError("no matching beacon")

with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as receiver:
    receiver.bind((ip,29889))
    env={k:v for k,v in os.environ.items() if not k.startswith("PBS_")}
    h=subprocess.Popen([sys.executable,"-Bu",base/"business1.py",ip,"30000","h265","--control"],
                       env=env,stdin=subprocess.PIPE)
    try:
        initial=receive(receiver,lambda m:m["cmdType"]==1001)
        for q,sharp,buf in ((1,60,True),(4,95,False),(3,50,True),(2,0,False)):
            prefs=Settings(quality=q,sharpness=sharp,buffered=buf)
            data=json.dumps(dict(settings=asdict(prefs),mic=False,test=False)).encode()
            h.stdin.write(b"prefs "+data+b"\n")
            h.stdin.flush()
            beacon=receive(receiver,lambda m:m.get("quality")==q and m["enableImageSharpen"]==sharp)
            assert beacon["pcLinkId"]==initial["pcLinkId"]
            assert beacon["enableFrameBuffer"]==int(buf)
            assert beacon["enableMic"]==0
        h.stdin.close()
        receive(receiver,lambda m:m["cmdType"]==1002)
        assert h.wait(timeout=3)==0
        print("PASS 4 changes without restarting discovery, stable ID, parent exit")
    finally:
        if h.poll() is None:h.terminate()
        h.wait(timeout=5)

#!/usr/bin/python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Wi-Fi control plane for PICO Business Streaming 1.2.10 on Neo3."""
import hashlib
from language import tr
from headset import identify
import select
import struct
from stream_settings import MODES,Settings
import ipaddress
import json
import os
from pathlib import Path
import queue
import secrets
import signal
import socket
import string
import subprocess as sp
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
DATA = Path.home()/".local/share/pico-connect-linux"
PC_PORT = 29875
VR_PORT = 29889
VENDOR = "1.2.11.1"
NAME = socket.gethostname().split(".")[0][:36] or "PICO Business Linux"
CLOCK = time.monotonic

def report(*args):
    print("PBS1", *args, flush=True)

def identifier():
    DATA.mkdir(parents=True, exist_ok=True)
    file=DATA/"business-id"
    if not file.exists():
        import uuid
        file.write_text(str(uuid.uuid4()).upper())
    raw=hashlib.sha256(file.read_bytes()).digest()
    return str(10**18 + int.from_bytes(raw[:8],"big") % (8*10**18))

def local_net(peer):
    target=ipaddress.IPv4Address(peer)
    if target.is_loopback:
        return "127.0.0.1",None
    if not target.is_private or target.is_link_local or target.is_unspecified:
        raise ValueError(tr("Not a local headset address"))
    with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as route:
        route.connect((str(target),VR_PORT))
        source=route.getsockname()[0]
    for nic in json.loads(sp.check_output(["ip","-j","-4","addr","show","up"])):
        for info in nic["addr_info"]:
            if info["local"]!=source: continue
            net=ipaddress.ip_interface(f"{source}/{info['prefixlen']}").network
            if (target in net and target not in (net.network_address,net.broadcast_address)
                and peer!=source and not ipaddress.ip_address(source).is_loopback):
                return source,str(net.broadcast_address)
    raise ValueError(tr("The headset and PC are on different networks"))

def pack(d):
    data=b"/>"+json.dumps(d,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()
    if len(data)>1024:
        raise ValueError(tr("PICO packet too long"))
    return data

def parse(raw):
    if not raw.startswith(b"\x8b\x2a") or len(raw)>8192: return None
    try:
        msg=json.loads(raw[2:].rstrip(b"\0"))
        if not isinstance(msg,dict): return None
        cmd=int(msg.get("cmdType",0))
        obj=msg.get("cmdObject",{})
        if isinstance(obj,str): obj=json.loads(obj)
        if not isinstance(obj,dict): return None
        if cmd not in (3001,3002,3003,3004,3005): return None
        if cmd in (3001,3002):
            version=str(obj.get("app_version",""))
            if not version.startswith("1.2.") or not version.replace(".","").isdigit(): return None
        return cmd,obj
    except (ValueError,TypeError,OverflowError,UnicodeError,RecursionError):
        return None

def packets(name,identity,link,kbps,quality=2,hz=72,sharp=0,buffered=False,mic=False):
    mode=MODES[quality]
    if hz not in (72,90) or not 0<=sharp<=100: raise ValueError(tr("Invalid display mode"))
    base=dict(deviceId=identity,pcLinkId=link,quality=quality,enableQuic=0,enableASW=0,
              enableGSR=0,enableMic=int(mic),reserved="")
    beacon=dict(base,cmdType=1001,name=name,version=VENDOR,mode=1,
                enableFrameBuffer=int(buffered),enableImageSharpen=sharp,pcPowerType=1,
                pcNetType=1,gpu3dUtilization=0,gpuEncodeUtilization=0,gpuMemoryUtilization=0)
    response=dict(base,cmdType=2001,status=200,framerate=hz,device_id=identity,
                  bitRate=kbps*1000,autoRate=0,cpu="AMD Ryzen",gpu="AMD Radeon",
                  os="Linux",ram="32",controllerType=0,ftType=0,handTracking=0,
                  eyeTracking=0,bodyTracking=0,seeThrough=0,
                  edgeCompressionConfig=dict(renderWidth=mode.render,renderHeight=mode.render,
                                             encodeWidth=mode.config_size,encodeHeight=mode.config_size,
                                             cutX=mode.cut,cutY=mode.cut,compress=2))
    return pack(beacon),pack(response)

class Wireless:
    lost_at = None
    retry_after = 0
    candidate = idle_sensor = first_image_until = None
    bind_after = 0
    resuming = False
    confirm = False
    pending_token = None
    expires = blocked_until = 0.0

    def __init__(self,peer,kbps,codec,short=False):
        size=int(os.environ.get("PBS_RENDER_SIZE","1920"))
        self.quality=next((k for k,m in MODES.items() if m.render==size),None)
        if not self.quality:raise ValueError(tr("Unknown resolution"))
        self.hz=int(os.environ.get("PBS_REFRESH","72"))
        self.sharp=int(os.environ.get("PBS_SHARPEN","0"))
        self.buffered=os.environ.get("PBS_BUFFER")=="1"
        self.deferred=None
        self.launch_env={}
        self.mic=os.environ.get("PBS_MIC")=="1"
        self.control=None
        self.partial=b""
        self.batteries=None
        self.short=short
        self.confirm=os.getenv("PBS_CONFIRM")=="1"
        self.deadline=None
        self.peer=peer
        self.local,self.broadcast=local_net(peer)
        self.codec=codec
        self.kbps=kbps
        if not 8000<=kbps<=100000 or codec not in ("h264","h265"):raise ValueError(tr("Invalid profile"))
        self.device=identifier()
        self.sock=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET,socket.SO_BROADCAST,1)
        self.sock.bind((self.local,PC_PORT))
        self.sock.settimeout(.045)
        self.running=True
        self.exit_code=0
        self.engine=None
        self.queue=queue.Queue()
        self.ready=self.seen=self.active=self.linked=False
        self.last=0
        self.next=0
        self.start_at=0
        self.renew()

    def renew(self):
        self.link=str(time.time_ns()//1000000)+"_"+''.join(secrets.choice(string.ascii_uppercase+string.digits) for _ in range(16))
        self.update_packets()

    def update_packets(self):
        self.beacon,self.response=packets(NAME,self.device,self.link,self.kbps,self.quality,
                                           self.hz,self.sharp,self.buffered,self.mic)

    def cancel_request(self,delay=0):
        if self.pending_token:
            self.pending_token=None
            self.blocked_until=CLOCK()+delay
            report("CANCELLED")

    def want_session(self):
        if not self.confirm:
            self.launch()
        elif self.pending_token is None and CLOCK()>=self.blocked_until:
            self.pending_token=secrets.token_hex(12)
            self.expires=CLOCK()+25
            report("CONFIRM",self.pending_token)

    def update_live(self,raw):
        # Only the local process pipe can control a running session.
        if raw.startswith((b"allow ",b"deny ")):
            if not self.pending_token or self.engine or not self.confirm:return
            op,token=raw.split(b" ",1)
            if not secrets.compare_digest(token,self.pending_token.encode("ascii")):return
            if op==b"deny" or CLOCK()>=self.expires:
                self.cancel_request(10)
                return
            self.pending_token=None
            self.launch()
            return
        if raw.startswith(b"prefs "):
            try:
                opts=json.loads(raw[6:])
                p=Settings(**opts["settings"])
                if type(opts["test"]) is not bool or type(opts["mic"]) is not bool:return
            except (ValueError,TypeError,KeyError,RecursionError):return
            self.sharp=p.sharpness
            self.buffered=p.buffered
            if self.engine:
                # A session cannot change dimensions or gain microphone
                # consent halfway through a stream.
                if self.mic and not opts["mic"]:
                    self.running=False
                    self.deferred=None
                    report("MIC_STOPPED")
                    return
                self.deferred=raw
            else:
                if self.confirm!=p.confirm:
                    self.cancel_request(2)
                    self.confirm=p.confirm
                    if self.confirm:self.close_idle()
                self.launch_env=p.env()
                self.quality=p.quality
                self.hz=p.hz
                self.kbps=p.bitrate*1000
                self.codec=p.codec
                self.mic=opts["mic"]
                self.short=opts["test"]
            self.update_packets()
            self.next=0
            report("UPDATED","settings")
            return
        try:
            setting,value=raw.decode("ascii").split()
            val=int(value)
        except (ValueError,UnicodeError):return
        if setting=="sharp" and 0<=val<=100:
            self.sharp=val
        elif setting=="buffer" and val in (0,1):
            self.buffered=bool(val)
        else:return
        self.update_packets()
        self.next=0
        report("UPDATED",setting,val)

    def poll_input(self):
        if self.control is None or not select.select([self.control],[],[],0)[0]:return
        data=os.read(self.control,1024)
        if not data:
            self.running=False
            return
        *lines,self.partial=(self.partial+data).split(b"\n")
        for line in lines:
            if len(line)<=512:self.update_live(line)
        if len(self.partial)>512:self.partial=b""

    def update_battery(self,obj):
        def level(key):
            try: value=int(obj.get(key,-1))
            except (TypeError,ValueError,OverflowError):return -1
            return value if 0<=value<=100 else -1
        levels=tuple(level(k) for k in ("hmd_battery","left_battery","right_battery"))
        if max(levels)>=0 and levels!=self.batteries:
            self.batteries=levels
            report("BATTERY",*levels)

    def send(self,data,port=VR_PORT,addr=None):
        try: self.sock.sendto(data,(addr or self.peer,port))
        except OSError as err:
            if CLOCK()>getattr(self,'warn_at',0):
                self.warn_at=CLOCK()+4
                report("NETWORK_ERROR",str(err))

    def announce(self):
        self.send(self.beacon)
        if self.broadcast and not self.seen:
            self.send(self.beacon,addr=self.broadcast)

    def options(self):
        # 0x18=0 is an exit command in an already running 1.2 activity.
        # Only announce availability when the SteamVR bridge is actually up.
        for command,value in ((0x16,0),(0x17,int(self.mic)),(0x19,0)):
            self.send(bytes((0x12,command,value,0xee)),29722)
        if self.linked:
            self.send(bytes((0x12,0x18,1,0xee)),29722)
        self.send(pack(dict(cmdType=1003,gameid="",displayname="",reserved="")))

    def read(self,proc):
        with proc.stdout as lines:
            for line in lines: self.queue.put((proc,line.rstrip()[:512]))

    def close_idle(self):
        if self.candidate is not None:
            self.candidate.close()
            self.candidate=None
        if self.idle_sensor is not None:
            self.idle_sensor.close()
            self.idle_sensor=None

    def check_resume(self,now):
        # The Android activity can keep reconnecting to 29724 without another
        # UDP request. Do not start Steam or audio for a plain TCP connection.
        if self.pending_token and now>=self.expires:self.cancel_request(5)
        if self.short or self.confirm:
            self.close_idle()
            return
        if self.engine or now < max(self.retry_after,self.bind_after):
            return
        if self.idle_sensor is None:
            try:
                self.idle_sensor=socket.create_server((self.local,29724),backlog=4)
                self.idle_sensor.setblocking(False)
                report("RESUME_READY")
            except OSError:
                self.close_idle()
                self.bind_after=now+3
                report("RESUME_UNAVAILABLE")
                return
        if self.candidate is None:
            try: sock,addr=self.idle_sensor.accept()
            except OSError:return
            if addr[0]!=self.peer:
                sock.close()
                return
            sock.setblocking(False)
            self.candidate=sock
            self.candidate_until=now+2.0
        client=self.candidate
        try:
            if now>=self.candidate_until:
                raise ValueError()
            data=client.recv(461,socket.MSG_PEEK)
            if not data or data[0]!=0x11:
                raise ValueError()
            if len(data)<5:return
            length=struct.unpack_from("<I",data,1)[0]
            if length not in (440,456):
                raise ValueError()
            if len(data)<length+5:return
            # Validate an actual pose, not just a length prefix. Leave all
            # bytes in place for the Rust decoder and its timestamp checks.
            x,y,z,w,px,py,pz,stamp=struct.unpack_from("<7f4xq",data,5)
            if (not .90<=x*x+y*y+z*z+w*w<=1.10 or stamp<=0 or
                not all(abs(v)<10000 for v in (px,py,pz))):
                raise ValueError()
        except BlockingIOError:return
        except (ValueError,OSError):
            client.close()
            self.candidate=None
            return
        self.candidate=None
        with client:
            self.launch(client)

    def launch(self, resume=None):
        if self.engine: return
        self.close_idle()
        self.resuming=resume is not None
        self.first_image_until=None
        env=os.environ.copy()
        env.pop("PBS_RESUME_TRACKING",None)
        if self.resuming:
            env["PBS_RESUME_TRACKING"]="1"
            self.last=CLOCK()
            self.seen=True
            if self.mic:
                self.mic=False
                self.update_packets()
                report("MIC_CLOSED")
            report("RESUMING")
        env.update(self.launch_env)
        env["PBS_CONFIRM"]=str(int(self.confirm))
        env["PBS_PARENT_PID"]=str(os.getpid())
        env["PBS_MIC"]=str(int(self.mic))
        env["RUST_LOG"]="pico_connect_linux=info"
        self.engine=sp.Popen([HERE/"bin/pbs-wlan","--legacy-peer",self.peer,"--encoder","vaapi",
                     "--codec",self.codec,"--vr-bitrate",str(self.kbps)],env=env,
                     stdin=resume if self.resuming else sp.DEVNULL,stdout=sp.PIPE,stderr=sp.STDOUT,text=True,errors="replace")
        self.start_at=CLOCK()
        if self.short:self.deadline=self.start_at+20
        threading.Thread(target=self.read,args=(self.engine,),daemon=True).start()
        report("REQUEST")

    def events(self):
        while not self.queue.empty():
            proc,line=self.queue.get_nowait()
            if proc is not self.engine: continue
            print(line,flush=True)
            if line.startswith("PBS_LEGACY READY"):
                self.ready=True
                if not self.resuming:
                    self.options()
                    self.send(self.response)
                report("ACCEPTED")
            elif line.startswith("PBS_LEGACY DRIVER "):
                self.linked=line.endswith(" 1")
            elif line.startswith("PBS_LEGACY STREAMING"):
                self.first_image_until=None
            elif line.startswith("PBS_LEGACY TRACKING"):
                self.first_image_until=CLOCK()+18
                self.active=True
                self.lost_at=None
            elif line.startswith("PBS_LEGACY DISCONNECTED"):
                if self.confirm and self.active:
                    report("DISCONNECT")
                    if self.short:self.running=False
                    else:self.return_to_discovery(.6)
                    return
                # TCP may close just before the UDP 3003 or a quick Wi-Fi
                # reconnect. The start-up limit no longer applies here.
                if self.active:
                    self.lost_at=CLOCK()
                self.active=False
                self.first_image_until=None
                self.last=CLOCK()
        if self.engine and self.engine.poll() is not None:
            code=self.engine.returncode
            if self.confirm and code==0 and self.active:
                report("DISCONNECT")
                if self.short:self.running=False
                else:self.return_to_discovery(.6)
                return
            report("ENGINE_EXIT",code)
            if self.short:
                self.running=False
                self.exit_code=code if 0<code<=255 else 1
            else:
                self.return_to_discovery(2.0)

    def receive(self,data,addr):
        if addr[0]!=self.peer: return
        parsed=parse(data)
        if not parsed:return
        cmd,obj=parsed
        if cmd in (3001,3002):
            self.last=CLOCK()
            self.update_battery(obj)
            # Only pass a normalized allow-listed model. Never forward a serial
            # number, a user-assigned name or arbitrary input in an event.
            model=identify(obj.get("model"))
            if model and (not self.seen or model!=getattr(self,"last_model",None)):
                report("MODEL",model)
                self.last_model=model
            if not self.seen:
                self.seen=True
                report("SEEN",str(obj.get("app_version"))[:20])
            if cmd==3002 and CLOCK()>=self.retry_after:
                if self.ready:self.send(self.response)
                elif self.engine:self.resuming=False
                else:self.want_session()
        elif cmd==3003 and self.pending_token:
            self.cancel_request()
        elif cmd==3003 and self.engine:
            report("DISCONNECT")
            if self.short:
                self.running=False
            else:
                self.reset()

    def return_to_discovery(self, delay):
        # Drop the old selected PC record before advertising a new link.
        self.send(pack(dict(cmdType=1002,deviceId=self.device,name=NAME,reserved="")))
        self.reset()
        self.retry_after=CLOCK()+delay
        self.next=self.retry_after

    def reset(self):
        self.cancel_request()
        child,self.engine=self.engine,None
        if child and child.poll() is None:
            child.terminate()
            try:child.wait(timeout=3)
            except sp.TimeoutExpired:
                child.kill()
                child.wait()
        self.ready=self.seen=self.active=self.linked=False
        self.lost_at=None
        self.deadline=None
        self.first_image_until=None
        self.resuming=False
        self.batteries=None
        self.renew()
        if self.deferred:
            pending,self.deferred=self.deferred,None
            self.update_live(pending)
        if self.mic and child:
            self.mic=False
            self.update_packets()
            report("MIC_CLOSED")
        self.next=0
        report("IDLE")

    def end_reason(self,now):
        if self.deadline is not None and now>=self.deadline:
            return "TEST_COMPLETE"
        if self.engine and self.active and self.first_image_until is not None and now>=self.first_image_until:
            return "NO_VIDEO"
        if self.engine and not self.active:
            if self.lost_at is not None:
                # Requests or discovery replies alone cannot extend this.
                return "TIMEOUT" if now-self.lost_at >= 3 else None
            if now-max(self.last,self.start_at)>12 or now-self.start_at>40:
                return "TIMEOUT"
        return None

    def exit(self,*args):self.running=False
    def run(self):
        signal.signal(signal.SIGTERM,self.exit)
        signal.signal(signal.SIGINT,self.exit)
        report("LISTEN",self.local,NAME)
        try:
            while self.running:
                self.poll_input()
                if not self.running:break
                self.events()
                if not self.running:break
                now=CLOCK()
                self.check_resume(now)
                if now>=self.next:
                    self.announce()
                    self.next=now+.295
                if self.seen and not self.engine and not self.pending_token and now-self.last>3:
                    self.seen=False
                    report("IDLE")
                reason=self.end_reason(now)
                if reason:
                    report(reason)
                    if reason in ("TIMEOUT","NO_VIDEO") and not self.short:
                        # Resume UDP discovery and listen for a valid sensor retry.
                        self.return_to_discovery(.6)
                        continue
                    break
                try: self.receive(*self.sock.recvfrom(8193))
                except socket.timeout: pass
        finally:
            # Remove the host from the PICO list. Retry the UDP stop command
            # briefly on explicit stop, launcher exit or completed short test.
            for _ in range(3):
                self.send(pack(dict(cmdType=1002,deviceId=self.device,name=NAME,reserved="")))
                time.sleep(.04)
            self.close_idle()
            self.reset()
            self.sock.close()

if __name__=="__main__":
    os.umask(0o077)
    host=Wireless(str(ipaddress.IPv4Address(sys.argv[1])),int(sys.argv[2]),sys.argv[3],"--quick-test" in sys.argv[4:])
    if "--control" in sys.argv[4:]:host.control=sys.stdin.fileno()
    host.run()
    sys.exit(host.exit_code)

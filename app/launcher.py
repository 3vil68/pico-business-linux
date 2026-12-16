#!/usr/bin/python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Native local controller for the PICO Business 1.2.10 Wi-Fi interoperability host."""
import collections
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import signal
from business1 import NAME, local_net
import subprocess as sp
import sys
import threading
import time

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, GLibUnix, Gtk

HERE = Path(__file__).resolve().parent
BIN = HERE / "bin" / "pbs-wlan"
DATA = Path.home() / ".local/share/pico-connect-linux"
PATHS = Path.home() / ".config/openvr/openvrpaths.vrpath"
from public_gpu import select_gpu
PEER_FILE = DATA / "neo3-ip"
from dataclasses import asdict
from stream_settings import Settings,atomic_text
from view import Panel,box,label,button,dot
from desktop_view import Desktop
from language import tr
from onboarding import installation_hint
from tray import Tray

def firewall_commands(ip):
    src,_=local_net(ip)
    dev=json.loads(sp.check_output(["ip","-j","-4","route","get",ip]))[0]["dev"]
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,15}",dev):raise ValueError(tr("Check the network interface"))
    return [f"sudo ufw allow in on {dev} from {ip} to {src} port {port} proto {protocol}"
            for port,protocol in (("29875","udp"),("29714,29724","tcp"))]

def ufw_warning(ip):
    try:
        conf=Path("/etc/ufw/ufw.conf").read_text()
        rules=Path("/etc/ufw/user.rules").read_text()
        return ("ENABLED=yes" in conf and "DEFAULT_INPUT_POLICY=\"DROP\"" in Path("/etc/default/ufw").read_text()
                and any(not any(ip in ln and port in ln for ln in rules.splitlines())
                        for port in ("29875","29724","29714")))
    except OSError:return False

def network():
    devices = json.loads(sp.check_output(["ip", "-j", "-4", "addr", "show", "up"]))
    routes = json.loads(sp.check_output(["ip", "-j", "-4", "route", "show", "default"]))
    local = [ipaddress.ip_interface(f"{a['local']}/{a['prefixlen']}") for dev in devices
             for a in dev["addr_info"] if a.get("scope") == "global" and a.get("family") == "inet"]
    preferred = min(routes, key=lambda route: route.get("metric", 0), default={}).get("prefsrc")
    local.sort(key=lambda i: str(i.ip) != preferred)
    return local

def validate(value, interfaces):
    try:
        addr = ipaddress.IPv4Address(value.strip())
    except ValueError:
        raise ValueError(tr("Enter the headset’s Wi-Fi IP address, for example 192.0.2.70.")) from None
    if addr in {i.ip for i in interfaces}:
        raise ValueError(tr("That’s this PC’s address. Enter the headset’s Wi-Fi IP address instead."))
    if (addr.is_loopback or addr.is_multicast or addr.is_reserved or addr.is_link_local
        or not any(addr in i.network and addr not in (i.network.network_address, i.network.broadcast_address)
                   for i in interfaces)):
        raise ValueError(tr("The headset must be on the same local network. Check its Wi-Fi and IP address."))
    return str(addr)

def core_files_present():
    return BIN.is_file() and os.access(BIN,os.X_OK) and (BIN.parent/"driver_pico_linux.so").is_file()

def ready():
    driver = DATA / "driver"
    so = "driver_pico_linux.so"
    try:
        paths = json.loads(PATHS.read_text())
        def digest(p):
            return hashlib.sha256(p.read_bytes()).digest()
        return (str(driver) in (paths.get("external_drivers") or []) and
                (driver / "driver.vrdrivermanifest").is_file() and
                digest(driver / "bin/linux64" / so) == digest(HERE / "bin" / so))
    except (OSError, ValueError):
        return False

def process_exists(task):
    return sp.run(["pgrep", "-x", "-u", str(os.getuid()), task], stdout=sp.DEVNULL).returncode == 0

def launch_external(cmd):
    sp.Popen(cmd, stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.DEVNULL, start_new_session=True)

class Control(Panel,Gtk.Application):
    def __init__(self, smoke=False):
        super().__init__(application_id="io.github._3vil68.LinuxVR",
                         flags=Gio.ApplicationFlags.NON_UNIQUE if smoke else Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.smoke = smoke
        self.short = "--quick-test" in sys.argv
        self.ended = None
        self.proc = None
        self.target = None
        self.win = None
        self.history = collections.deque(maxlen=400)
        self.recent = collections.deque(maxlen=120)
        self.ok = False
        self.revision = 0
        self.blocked = False
        self.closing = False
        self.pending = 0
        self.tray = None

    def do_activate(self):
        if self.win:
            self.win.present()
            return
        gtk = Gtk.Settings.get_default()
        if gtk and hasattr(Gtk, "InterfaceColorScheme") and gtk.find_property("gtk-interface-color-scheme"):
            gtk.set_property("gtk-interface-color-scheme", Gtk.InterfaceColorScheme.DARK)
        elif gtk and gtk.find_property("gtk-application-prefer-dark-theme"):
            gtk.set_property("gtk-application-prefer-dark-theme", True)
        css=Gtk.CssProvider()
        css.load_from_path(str(HERE/"style.css"))
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(),css,800)
        self.win=Gtk.ApplicationWindow(application=self,title=tr("PICO Business Wi-Fi"))
        self.win.set_icon_name("io.github._3vil68.LinuxVR")
        self.win.add_css_class("pbs")
        self.win.connect("close-request",self.close)
        keys=Gtk.EventControllerKey()
        keys.connect("key-pressed",self.key_pressed)
        self.win.add_controller(keys)
        self.prepare()
        self.desktop=Desktop(self)
        self.create_panel(Settings.load(DATA/"stream-settings.json"))
        try:
            enabled=not self.smoke and (DATA/"close-to-tray").read_text().strip()=="1"
        except (OSError,ValueError):
            enabled=False
        self.background.set_active(enabled)
        self.background_handler=self.background.connect("notify::active",self.change_background)
        self.apply_background()
        self.win.present()
        for sig in (signal.SIGTERM,signal.SIGINT):
            GLibUnix.signal_add(GLib.PRIORITY_DEFAULT,sig,self.quit_app)
        self.render()
        try:
            self.refresh()
            if PEER_FILE.exists():
                self.entry.set_text(PEER_FILE.read_text().strip())
                self.ip_dirty=False
                self.save_note.set_text("")
                self.render()
                if not self.smoke and ("--setup" in sys.argv or not core_files_present()):
                    self.setup.open()
                elif "--no-wifi" not in sys.argv and not self.short:
                    self.start(validate(self.entry.get_text(),self.interfaces))
            else:
                if self.smoke:self.show_page("network")
                else:
                    self.confirm.set_active(True)
                    self.setup.open()
                self.notice(tr("Set up your headset"),tr("Enter the headset’s Wi-Fi IP address and start Wi-Fi."))
        except (ValueError,OSError,sp.SubprocessError) as e:
            self.show_page("network")
            self.fail(str(e))
        GLib.timeout_add_seconds(3,self.update_firewall)
        GLib.timeout_add_seconds(1,self.tick)
        if self.smoke:GLib.timeout_add(450,self.check_smoke)

    def checked_address(self,value):
        self.refresh()
        address=validate(value,self.interfaces)
        local_net(address)
        return address

    def save_address(self):
        try:
            self.refresh()
            ip=validate(self.entry.get_text(),self.interfaces)
            local_net(ip)
            atomic_text(PEER_FILE,ip+"\n")
            self.entry.set_text(ip)
            self.ip_dirty=False
            self.save_note.set_text(tr("Address saved"))
            self.fault=None
            self.render()
            return True
        except (OSError,ValueError,sp.SubprocessError) as err:
            self.save_note.set_text(tr("Check the address"))
            self.fail(str(err))
            return False

    def commit(self):
        self.pending=0
        try:
            if self.proc and self.proc.poll() is None and self.proc.stdin:
                opts={"settings":asdict(self.settings),"mic":self.mic.get_active(),"test":self.testbox.get_active()}
                self.proc.stdin.write("prefs "+json.dumps(opts,separators=(",",":"))+"\n")
                self.proc.stdin.flush()
        except (OSError,ValueError):
            self.stop()
            self.prepare()
            self.fail(tr("Wi-Fi stopped because the settings could not be sent."))
            return False
        try:
            self.settings.save(DATA/"stream-settings.json")
            self.save_note.set_text(tr("Saved automatically") if not self.ip_dirty else tr("Address changed"))
            self.render()
        except (OSError,ValueError) as e:
            self.save_note.set_text(tr("Could not save"))
            self.fail(str(e))
        return False

    def tick(self):
        self.desktop.tick()
        if self.streaming or self.requested:
            self.render()
        return True

    def open_file(self,name):
        try:launch_external(["xdg-open",str(HERE/name)])
        except OSError:self.save_note.set_text(tr("Open the file in the application folder."))

    def guide(self):
        self.open_file("GUIDE.md")

    def answer(self,approved):
        token=self.pending_request
        self.pending_request=None
        if not token or not self.proc or self.proc.poll() is not None:return
        try:
            self.proc.stdin.write(("allow " if approved else "deny ")+token+"\n")
            self.proc.stdin.flush()
        except (OSError,ValueError):
            self.fail(tr("Wi-Fi service unavailable."))
        self.render()

    def key_pressed(self,_controller,keyval,_code,_state):
        if keyval in (Gdk.KEY_q,Gdk.KEY_Q) and _state & Gdk.ModifierType.CONTROL_MASK:
            self.quit_app()
            return True
        if self.setup.shown():
            if keyval==Gdk.KEY_Escape:
                self.setup.back()
                return True
            return False
        if keyval==Gdk.KEY_comma and _state & Gdk.ModifierType.CONTROL_MASK:
            self.show_page("video")
            return True
        if keyval==Gdk.KEY_F1:
            self.show_page("help")
            return True
        if keyval==Gdk.KEY_Escape and self.root.get_visible_child_name()=="settings" and not self.requested:
            self.home()
            return True
        if keyval==Gdk.KEY_Escape and self.proc and self.proc.poll() is None:
            self.toggle()
            return True
        return False

    def check_smoke(self):
        self.ok = bool(self.proc and self.proc.poll() is None and self.listening and ready())
        print("GUI", self.ok, self.headline.get_text(), self.message.get_text(), self.pc.get_text(), flush=True)
        self.win.close()
        return False

    def change_background(self,*_):
        try:
            atomic_text(DATA/"close-to-tray","1\n" if self.background.get_active() else "0\n")
        except OSError:
            with self.background.handler_block(self.background_handler):
                self.background.set_active(not self.background.get_active())
            self.background_note.set_text(tr("Could not save this setting."))
            return
        self.apply_background()

    def apply_background(self):
        if self.tray:
            self.tray.close()
            self.tray=None
        if self.background.get_active() and not self.smoke:
            self.tray=Tray(self.win.present,self.tray_wifi,self.quit_app,self.tray_available)
            self.render()
        self.tray_available(bool(self.tray and self.tray.available))

    def tray_available(self,available):
        if self.closing:return
        if not available and not self.win.get_visible() and self.win.get_realized():
            self.win.present()
        tooltip=tr("Hide in system tray") if available else tr("Close")
        self.close_btn.set_tooltip_text(tooltip)
        self.close_btn.update_property([Gtk.AccessibleProperty.LABEL],[tooltip])
        if available:
            note=tr("Wi-Fi, microphone and desktop sharing keep their current state. Press Ctrl+Q to quit.")
        elif self.background.get_active():
            note=tr("No system tray detected. Closing the window will quit Linux VR.")
        else:
            note=tr("Keep Linux VR and Wi-Fi running when you close the window.")
        self.background_note.set_text(note)

    def tray_wifi(self):
        if self.closing:return
        if not self.proc and (self.setup.shown() or not self.entry.get_text().strip()):
            self.win.present()
            if not self.setup.shown():self.show_page("network")
            return
        self.network_action()
        if self.fault:self.win.present()

    def close(self,*_):
        if not self.closing and self.tray and self.tray.available:
            if self.pending_request:self.answer(False)
            self.win.set_visible(False)
            return True
        self.shutdown_session()
        return False

    def quit_app(self,*_):
        self.shutdown_session()
        self.quit()
        return False

    def shutdown_session(self):
        if self.closing:return
        self.closing=True
        if self.tray:
            self.tray.close()
            self.tray=None
        if self.pending:
            GLib.source_remove(self.pending)
            self.commit()
        self.stop()

    def stop(self):
        if hasattr(self,"desktop"):self.desktop.stop()
        self.revision+=1
        child,self.proc=self.proc,None
        if child and child.poll() is None:
            child.terminate()
            try:child.wait(timeout=5)
            except sp.TimeoutExpired:
                child.kill()
                child.wait()
        if child and child.stdin:child.stdin.close()
        if child:self.mic.set_active(False)

    def notice(self,title,message,error=False):
        self.headline.set_text(title)
        self.message.set_text(message)
        self.net_note.set_text(message)
        self.net_note.set_visible(bool(error or not self.listening))
        (self.headline.add_css_class if error else self.headline.remove_css_class)("err")

    def refresh(self):
        self.interfaces=network()
        address=str(self.interfaces[0].ip) if self.interfaces else tr("No network")
        self.pc.set_text("PC   ·   "+NAME+"   ·   "+address)

    def prepare(self):
        self.pending_request=None
        self.listening=self.driver=self.streaming=self.starting=False
        self.requested=self.accepted=self.tracking=self.seen=self.audio=False
        self.rate=self.kbps=self.video_ms=self.video_p95_ms=None
        self.mbps=self.feedback_ms=self.feedback_p95=None
        self.gap_ms=self.skipped=None
        self.last_stats=self.started=None
        self.no_capture=False
        self.charge=""
        self.fault=None

    def toggle(self):
        try:
            if self.proc and self.proc.poll() is None:
                self.stop()
                self.prepare()
                self.firewall.set_visible(False)
                self.render()
                return
            self.refresh()
            self.start(validate(self.entry.get_text(),self.interfaces))
        except (ValueError,OSError,sp.SubprocessError) as e:
            self.show_page("network")
            self.fault=str(e)
            self.render()
            self.entry.grab_focus()

    def start(self, ip):
        self.stop()
        self.prepare()
        if self.target!=ip:self.show_detected(None)
        self.target=ip
        self.ended=None
        self.action.set_label(tr("Stop Wi-Fi"))
        self.entry.set_sensitive(False)
        self.render()
        try:
            self.refresh()
            if not core_files_present():
                raise RuntimeError(installation_hint())
            address,_=local_net(ip)
            self.pc.set_text("PC   ·   " + NAME + "   ·   " + address)
            encoder_node=select_gpu(os.environ.get("PBS_VAAPI"))
            if process_exists("pbs-wlan"):
                raise RuntimeError(tr("A VR host is already running. Close it before restarting."))
            if not ready():
                if process_exists("vrserver"):
                    raise RuntimeError(tr("Close SteamVR so the driver can be updated."))
                result=sp.run([BIN,"--install-steamvr"], env={**os.environ,"PICO_CONNECT_DRIVER_DIR":str(BIN.parent)}, capture_output=True,text=True,timeout=15)
                if result.returncode or not ready():
                    raise RuntimeError(tr("Driver registration failed. {0}").format(result.stderr[-250:]))
            env={k:v for k,v in os.environ.items() if not k.startswith("PBS_")}
            env["PBS_VAAPI"]=encoder_node
            env.update(self.settings.env())
            env["PBS_MIC"]=str(int(self.mic.get_active()))
            atomic_text(PEER_FILE,ip+"\n")
            self.ip_dirty=False
            self.save_note.set_text("")
            self.blocked=ufw_warning(ip)
            self.firewall.set_visible(self.blocked)
            cmd=[sys.executable,"-Bu",HERE/"business1.py",ip,str(self.settings.bitrate*1000),self.settings.codec,"--control"]
            if self.testbox.get_active():cmd.append("--quick-test")
            self.proc=sp.Popen(cmd,env=env,cwd=HERE,stdout=sp.PIPE,stderr=sp.STDOUT,
                               stdin=sp.PIPE,text=True,errors="replace",bufsize=1)
            threading.Thread(target=self.read,args=(self.proc,self.revision),daemon=True).start()
            self.render()
        except (RuntimeError, ValueError, OSError, sp.SubprocessError) as e:
            self.fail(str(e))

    def fail(self,why):
        self.fault=why
        self.render()

    def update_firewall(self):
        if self.listening and self.target:
            self.blocked=ufw_warning(self.target)
            self.firewall.set_visible(self.blocked and not self.streaming)
        return True

    def rules(self):
        if not self.target:return
        try: lines=firewall_commands(self.target)
        except (ValueError, OSError, sp.SubprocessError) as e:
            self.notice(tr("Check your network"),str(e),True)
            return
        win=Gtk.Window(title=tr("UFW for the headset"),transient_for=self.win,modal=True)
        win.add_css_class("pbs")
        win.set_default_size(620,-1)
        contents=box(space=14)
        for side in ("top","bottom","start","end"):
            getattr(contents,"set_margin_"+side)(20)
        win.set_child(contents)
        contents.append(label(tr("Allow connections from your headset"),"title"))
        contents.append(label(tr("A firewall can prevent the headset from connecting even when it sees the PC. Run these commands in a terminal to allow control, audio and tracking from the specified IP address.")))
        content="\n".join(lines)
        rules=label(content)
        rules.set_selectable(True)
        contents.append(rules)
        def copy():
            win.get_clipboard().set(content)
            copy_btn.set_label(tr("Copied"))
        copy_btn=button(tr("Copy commands"),copy)
        contents.append(copy_btn)
        contents.append(label(tr("To remove the rules, replace “ufw allow” with “ufw delete allow” in each command.")))
        win.present()

    def read(self, child, generation):
        with child.stdout as stream:
            for line in stream:
                GLib.idle_add(self.event, generation, line.strip()[:750])
        GLib.idle_add(self.exited, generation, child.wait())

    def exited(self,generation,code):
        if generation==self.revision:
            self.desktop.stop()
            if self.proc and self.proc.stdin:self.proc.stdin.close()
            self.proc=None
            self.mic.set_active(False)
            self.prepare()
            self.firewall.set_visible(False)
            if code!=0:
                self.fault=tr("Service exited with code {0}. Open Diagnostics for details.").format(code)
            self.render()

    def event(self,generation,line):
        if generation!=self.revision:return
        if line.startswith("PBS1 CONFIRM "):
            key=line.removeprefix("PBS1 CONFIRM ")
            if not re.fullmatch(r"[a-f0-9]{24}",key) or not self.settings.confirm:return
            self.pending_request=key
            self.home()
            self.win.present()
            self.render()
            return
        if line in ("PBS1 CANCELLED","PBS1 REQUEST","PBS1 IDLE"):self.pending_request=None
        self.history.append(line)
        if line.startswith(("PBS1 ", "PBS_LEGACY ", "PBS_STARTING_STEAM", "PBS_DESKTOP ")):
            # Retain only the session state for diagnosis. No identifiers, poses, or audiovisual data.
            summary = " ".join(line.split()[:2])
            if line.startswith(("PBS_LEGACY STATS ", "PBS_LEGACY DRIVER ", "PBS1 SEEN ",
                                "PBS_LEGACY RATE ", "PBS_LEGACY ADAPT ", "PBS_LEGACY FEEDBACK ", "PBS_LEGACY PRIMING ", "PBS_LEGACY IDR ", "PBS_LEGACY CAPTURE ", "PBS_LEGACY PROFILE ")):
                summary = line
            self.recent.append(time.strftime("%H:%M:%S ") + summary)
            try:
                (DATA/"business-status.log").write_text("\n".join(self.recent)+"\n")
            except OSError:pass
        if line=="PBS1 CANCELLED":
            self.render()
            return
        if line in ("PBS1 DISCONNECT","PBS1 TEST_COMPLETE","PBS1 TIMEOUT","PBS1 NO_VIDEO"):
            self.ended=line.split()[1]
        if (line.startswith(("PBS_LEGACY DISCONNECTED","PBS1 ENGINE_EXIT")) or
            line in ("PBS1 DISCONNECT","PBS1 TEST_COMPLETE","PBS1 TIMEOUT","PBS1 NO_VIDEO") or
            (line=="PBS1 IDLE" and (self.requested or self.streaming))):
            self.desktop.stop()
        if (self.streaming and
                (line=="PBS_LEGACY DRIVER 0" or line.startswith("PBS_LEGACY VIDEO_RETRY"))):
            self.desktop.interrupted()
        if line=="PBS_LEGACY DASHBOARD":
            self.desktop.shortcut()
            return
        if line=="PBS1 MIC_CLOSED":
            self.mic.set_active(False)
            return
        if line.startswith("PBS1 MODEL "):
            self.show_detected(line.split()[-1])
        elif line.startswith("PBS1 BATTERY "):
            self.charge="   ".join(f"{key} {int(v)} %" for key,v in zip(("Battery","L","R"),line.split()[2:]) if v.isdigit() and int(v)<=100)
        elif line.startswith("PBS1 LISTEN"):
            self.listening=True
        elif line.startswith("PBS1 SEEN"):
            self.seen=True
            self.fault=None
        elif line=="PBS1 REQUEST":
            self.desktop.offered=False
            self.started=time.monotonic()
            self.ended=None
            self.requested=True
            self.seen=True
            self.fault=None
        elif line=="PBS1 ACCEPTED":self.accepted=True
        elif line.startswith("PBS1 ENGINE_EXIT") or line=="PBS1 TIMEOUT":
            self.fault=tr("No tracking data. Check your firewall and reconnect the headset.")
        elif line=="PBS1 IDLE":
            self.prepare()
            self.listening=True
        elif line in ("PBS_STARTING_STEAMVR","PBS_STARTING_STEAM"):self.starting=True
        elif line.startswith("PBS_LEGACY DRIVER "):
            self.driver=line.endswith(" 1")
            if self.driver:self.starting=False
        elif line.startswith("PBS_LEGACY DISCONNECTED"):
            self.desktop.offered=False
            self.streaming=self.tracking=self.audio=False
            self.rate=self.mbps=self.feedback_ms=self.feedback_p95=None
            self.video_ms=self.video_p95_ms=None
        elif line.startswith("PBS_LEGACY TRACKING"):self.tracking=True
        elif line.startswith("PBS_LEGACY STREAMING"):
            self.streaming=True
            self.no_capture=False
            self.last_stats=time.monotonic()
            self.desktop.recovered()
        elif line.startswith("PBS_LEGACY CAPTURE "):
            self.no_capture = " frames=0 " in line
        elif line.startswith("PBS_LEGACY FEEDBACK "):
            vals=dict(re.findall(r"(\w+)=(\d+)",line))
            self.feedback_ms=int(vals.get("median_ms",0))
            self.feedback_p95=int(vals.get("p95_ms",0))
        elif line.startswith("PBS_LEGACY RATE "):
            m=re.search(r"kbps=(\d+)",line)
            if m:self.kbps=int(m[1])
            self.video_ms=self.video_p95_ms=None
        elif line.startswith("PBS_LEGACY STATS"):
            m=re.search(r"frames=(\d+).*elapsed_ms=(\d+)",line)
            if m:self.rate=1000*int(m[1])/max(1,int(m[2]))
            self.last_stats=time.monotonic()
            # A stalled encoder or driver may recover without a new TCP session.
            if self.desktop.suspended and self.streaming and self.tracking and self.driver:
                self.desktop.recovered()
            vals=dict(re.findall(r"(\w+)=(\d+)",line))
            if "bytes" in vals:self.mbps=8*int(vals["bytes"])/max(1,int(vals.get("elapsed_ms",0)))/1000
            self.gap_ms=int(vals.get("gap_p95_us","0"))/1000
            self.skipped=int(vals.get("skipped","0"))
            timing=re.search(r"packet_median_us=(\d+) packet_p95_us=(\d+)",line)
            if timing:
                self.video_ms=int(timing[1])/1000
                self.video_p95_ms=int(timing[2])/1000
        elif "PICO Business 1.2 audio connected" in line:self.audio=True
        elif "PICO Business 1.2 audio interrupted" in line:self.audio=False
        elif "PICO Neo3 Mic unavailable" in line:
            self.mic_note.set_text(tr("Microphone unavailable. Check PipeWire in Diagnostics."))
            self.mic_note.set_visible(True)
        else:return
        self.render()

    def render(self):
        busy=self.listening or bool(self.proc and self.proc.poll() is None)
        self.action.set_label(tr("Stop Wi-Fi") if busy else tr("Start Wi-Fi"))
        (self.action.add_css_class if busy else self.action.remove_css_class)("stop")
        self.entry.set_sensitive(not busy)
        for ctl in self.locked:ctl.set_sensitive(not self.requested)
        self.vrbutton.set_sensitive(busy)
        self.battery.set_text(self.charge.replace("Battery",tr("Battery")))
        p=self.settings
        short=self.testbox.get_active()
        late=self.streaming and (self.desktop.suspended or not self.driver or (self.last_stats and time.monotonic()-self.last_stats>8))
        self.pill.remove_css_class("ok")
        self.pill.remove_css_class("err")
        if self.fault:
            self.pill.set_text(tr("Stopped"))
            self.pill.add_css_class("err")
            self.notice(tr("Check your connection"),self.fault,True)
        elif not busy:
            self.pill.set_text(tr("Wi-Fi off"))
            if self.ended=="TEST_COMPLETE":
                self.notice(tr("Quick test complete"),tr("Wi-Fi stopped after 20 seconds. For longer sessions, turn off Quick test under Wi-Fi."))
            elif self.ended=="TIMEOUT":
                self.notice(tr("Disconnected"),tr("The headset stopped sending tracking data. Start Wi-Fi for the next session."))
            elif not self.entry.get_text():
                self.notice(tr("Set up your headset"),tr("Enter the headset’s Wi-Fi IP address and start Wi-Fi."))
            else:self.notice(tr("Quick test ready") if short else tr("Ready for SteamVR"),tr("Start Wi-Fi and select “{0}” in PICO Business Streaming on your headset.").format(NAME))
        else:
            self.pill.set_text(tr("Connected") if self.streaming and not late else tr("Wi-Fi active"))
            self.pill.add_css_class("ok")
            if self.pending_request:
                self.notice(tr("Allow connection?"),
                    tr("The headset at {0} is requesting video and PC audio.").format(self.target))
            elif late:
                if not self.driver:self.notice(tr("SteamVR disconnected"),tr("Waiting for the SteamVR driver."),True)
                elif self.no_capture:self.notice(tr("SteamVR paused"),tr("Put on the headset and move your head slightly."),True)
                else:self.notice(tr("Waiting for video"),tr("Check the headset’s Wi-Fi connection."),True)
            elif self.streaming and self.tracking:
                duration=max(0,int(time.monotonic()-(self.started or time.monotonic())))
                if short: info=tr("Quick test ends in {0} s.").format(max(0,20-duration))
                else: info=f"{duration//60:02d}:{duration%60:02d}   ·   {p.hz} Hz   ·   {p.mode.title}   ·   {'HEVC' if p.codec=='h265' else 'H.264'}"
                if self.rate and self.rate<p.hz*.87:
                    self.notice(tr("Low frame rate"),tr("After disconnecting, select a lower profile or reduce the SteamVR resolution."),True)
                elif self.kbps and self.kbps<p.bitrate*900:
                    self.notice(tr("SteamVR running"),tr("{0:02d}:{1:02d}   ·   {2} Hz   ·   Wi-Fi reduced to {3} Mbps").format(duration//60,duration%60,p.hz,dot(self.kbps/1000)))
                else:self.notice(self.display_name,info)
            elif self.tracking and not self.driver:self.notice(tr("Headset connected"),tr("Tracking data received. Waiting for the SteamVR driver."))
            elif self.tracking and self.started and time.monotonic()-self.started>3:
                self.notice(tr("No video yet"),tr("Put on the headset and move your head slightly to wake SteamVR."))
            elif self.tracking:self.notice(tr("Tracking active"),tr("SteamVR is connected. Waiting for the first video frame."))
            elif self.requested:self.notice(tr("Connecting"),tr("Waiting for tracking data and SteamVR."))
            elif self.ended=="NO_VIDEO" and not self.seen:
                self.notice(tr("No video from SteamVR"),tr("Wi-Fi stays on. Wait for the headset or select “{0}” again.").format(NAME),True)
            elif self.ended=="TIMEOUT" and not self.seen:
                self.notice(tr("Ready to connect"),tr("Wi-Fi stays on. Select “{0}” again on the headset.").format(NAME))
            elif self.seen:self.notice(tr("Found {0}").format(self.display_name),tr("On your headset, select “{0}” and then “Connect”.").format(NAME))
            else:self.notice(tr("Ready to connect"),tr("In the PICO app on your headset, select “{0}” under Wi-Fi.").format(NAME))
        for item,ok,title in zip(self.states,[self.seen,self.driver,self.tracking,self.streaming and not late,self.audio],
                                 (tr("Headset"),"SteamVR","Tracking",tr("Stereo"),tr("Audio"))):
            item.set_text(("●  " if ok else "○  ")+title)
            (item.add_css_class if ok else item.remove_css_class)("ok")
        for item,v in zip(self.numbers,(self.rate,self.video_ms,self.mbps,self.feedback_ms)):
            item.set_text(dot(v) if not late and self.streaming and v is not None else "—")
        share=self.desktop.footer()
        (self.foot.add_css_class if self.desktop.error else self.foot.remove_css_class)("err")
        (self.foot.add_css_class if self.desktop.proc or self.desktop.choice else self.foot.remove_css_class)("ok")
        if share:
            self.foot.set_text(tr("Microphone on. {0}").format(share) if self.mic.get_active() else share)
        elif self.requested:
            self.foot.set_text(tr("Adjust sharpness and buffering while streaming. Esc stops Wi-Fi.") if not self.mic.get_active() else tr("Microphone enabled. Esc stops Wi-Fi and the microphone."))
        else:
            self.foot.set_text(f"{NAME}    ·    "+(tr("The quick test ends automatically after 20 seconds.") if short else tr("Settings are saved automatically.")))

        self.live_panel(busy,late)
        if self.tray:
            self.tray.update(busy,self.streaming and not late,bool(self.pending_request))

    def steam(self):
        if not self.listening:return
        try:
            if process_exists("vrserver"):
                if not process_exists("steam"):launch_external(["steam","-silent"])
                self.steam_status.set_text(tr("SteamVR is already running."))
            else:
                launch_external(["steam","steam://rungameid/250820"])
                self.steam_status.set_text(tr("Starting SteamVR."))
            self.steam_status.set_visible(True)
        except OSError:
            self.steam_status.set_text(tr("Could not open Steam."))
            self.steam_status.set_visible(True)

    def report(self):
        win = Gtk.Window(title=tr("Wi-Fi diagnostics"), transient_for=self.win, modal=True)
        win.add_css_class("pbs")
        win.set_default_size(710, 440)
        content = box(space=12)
        for side in ("top","bottom","start","end"):
            getattr(content, "set_margin_" + side)(18)
        win.set_child(content)
        content.append(label(tr("Check your connection"), "title"))
        if self.video_ms and self.video_p95_ms:
            content.append(label(tr("The median time from SteamVR frame to video packet on the PC was {0} ms. 95% of frames took at most {1} ms. Wi-Fi, decoding and display add more time.")
                                 .format(dot(self.video_ms), dot(self.video_p95_ms))))
        if self.kbps:
            info = tr("The encoder targets {0} Mbps. Your selected limit is {1} Mbps.").format(dot(self.kbps/1000), self.settings.bitrate)
            if self.kbps < self.settings.bitrate*900:
                info += " " + tr("The connection slowed down transmission. If Wi-Fi is unstable, try 72 Hz first.")
            content.append(label(info))
        if self.gap_ms:
            content.append(label(tr("95% of intervals between transmissions were at most {0} ms. Capture skipped {1} frames during the measurement period.")
                                 .format(dot(self.gap_ms), self.skipped)))
        if self.feedback_ms:
            content.append(label(tr("Median PICO response time was {0} ms. The 95th percentile was {1} ms. This excludes the time to display the frame.")
                                 .format(self.feedback_ms, self.feedback_p95)))
        content.append(label(tr("Recent messages may include local device information. Review them before sharing.")))
        hint=tr("The app does not change firewall rules.")
        if self.target:
            try:hint+="\n\n"+tr("If UFW blocks the connection, run these commands in a terminal.")+"\n"+"\n".join(firewall_commands(self.target))
            except (ValueError,OSError,sp.SubprocessError):pass
        scroll = Gtk.ScrolledWindow(vexpand=True)
        view = Gtk.TextView(editable=False, cursor_visible=False, monospace=True,
                           wrap_mode=Gtk.WrapMode.WORD_CHAR, left_margin=12, right_margin=12,
                           top_margin=12, bottom_margin=12)
        view.get_buffer().set_text(hint + "\n\n" + tr("Recent messages (newest first)") + "\n\n" + "\n".join(reversed(self.history)))
        scroll.set_child(view)
        content.append(scroll)
        win.present()

if __name__ == "__main__":
    os.umask(0o077)
    app = Control("--smoke-test" in sys.argv)
    try:
        status = app.run([sys.argv[0]])
    finally:
        app.shutdown_session()
    sys.exit(1 if app.smoke and not app.ok else status)

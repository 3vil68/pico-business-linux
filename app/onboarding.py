# SPDX-License-Identifier: AGPL-3.0-or-later
"""First run, local health check and user-initiated diagnostics."""
from pathlib import Path
import subprocess, threading
from gi.repository import Gtk, GLib
from view import box, label, button, row, grow, slab, text_block, switch, tool, middle
from ui_symbols import monitor, unit, set_units
from business1 import NAME
from language import tr
from headset import MODELS
import preflight

HERE=Path(__file__).resolve().parent
PROJECT="https://github.com/3vil68/pico-business-linux"
VERSION="1.0.0-beta.2"

def installation_hint():
    return tr("Check the required libraries. If application files are missing, open a terminal in the source folder and run “make install” again.")

def pad(item,n):
    for edge in ("start","end","top","bottom"):
        getattr(item,"set_margin_"+edge)(n)
    return item

def link(title,url):
    btn=Gtk.LinkButton.new_with_label(url,title)
    btn.add_css_class("link")
    return btn

def help_links(app,screen):
    screen.append(slab(text_block(tr("Setup"),tr("Check the PC and connect your headset.")),
                       button(tr("Open"),app.setup.open,"link")))
    screen.append(slab(text_block(tr("Report a bug"),tr("Review system details before sharing.")),
                       button(tr("Review report"),lambda:bug_report(app),"link")))
    screen.append(row(grow(label(tr("Source and license"),"title")),link("3vil68 ↗","https://github.com/3vil68")))
    screen.append(label(tr("Independent adaptation of xkeyC/pico-connect-linux. No warranty. Redistribution under AGPL-3.0-or-later."),"small"))
    screen.append(row(link("GitHub ↗",PROJECT),link("AGPL-3.0", (HERE/"LICENSE").as_uri()),link("NOTICE",(HERE/"NOTICE").as_uri()),grow(box()),label(VERSION,"small")))

def bug_report(app):
    win=Gtk.Window(title=tr("Report a bug"),transient_for=app.win,modal=True)
    win.set_default_size(620,490)
    win.add_css_class("pbs")
    panel=pad(box(space=14),22)
    win.set_child(panel)
    panel.append(label(tr("System details for GitHub"),"title"))
    panel.append(label(tr("Edit the preview if needed. Copy it and paste it into a GitHub issue. Nothing is sent automatically.")))
    text=Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR,monospace=True)
    for edge in ("left","right","top","bottom"):getattr(text,"set_"+edge+"_margin")(12)
    text.set_editable(False)
    scroll=Gtk.ScrolledWindow(vexpand=True)
    scroll.set_child(text)
    panel.append(scroll)
    def copy():
        buf=text.get_buffer()
        win.get_clipboard().set(buf.get_text(*buf.get_bounds(),False))
        copy_btn.set_label(tr("Copied"))
    copy_btn=button(tr("Copy"),copy,"main")
    copy_btn.set_sensitive(False)
    panel.append(row(button(tr("Close"),win.close),grow(box()),link("GitHub Issues ↗",PROJECT+"/issues/new/choose"),copy_btn))
    p=app.settings
    def done(data):
        if not win.get_visible():return False
        text.get_buffer().set_text(f"{data}\nApp {VERSION}\n{p.mode.render} × {p.mode.render} · {p.hz} Hz · {p.codec} · " + tr("{0} Mbps").format(p.bitrate))
        text.set_editable(True)
        copy_btn.set_sensitive(True)
        return False
    def spec_worker():
        try:data=preflight.bug_specs()
        except (ValueError,OSError,RuntimeError):data=tr("System details unavailable.")
        GLib.idle_add(done,data)
    win.present()
    threading.Thread(target=spec_worker,daemon=True).start()
    return win

class Setup:
    def __init__(self,app):
        self.app=app
        self.step=0
        self.generation=0
        self.checked=False
        self.header=box(False,10)
        mark=Gtk.Image.new_from_file(str(HERE/"pico-wlan.svg"))
        mark.set_pixel_size(30)
        mark.set_margin_start(10)
        self.header.append(mark)
        self.header.append(grow(label(tr("Set up Linux VR"),"appname")))
        self.header.append(tool("close",tr("Close setup"),self.leave))
        app.header.add_named(self.header,"setup")
        main=box(False,0,"surface")
        app.root.add_named(main,"setup")
        rail=box(space=12,style="rail")
        rail.set_size_request(193,-1)
        main.append(rail)
        self.steps=[]
        for i,name in enumerate((tr("Check PC"),tr("Set up Wi-Fi"),tr("Connect"))):
            line=row(label(str(i+1),"stepno",False),label(name,"stepname",False),space=12)
            line.add_css_class("step")
            rail.append(line)
            self.steps.append(line)
        rail.append(Gtk.Box(vexpand=True))
        self.drawing=Gtk.Stack()
        self.drawing.add_named(monitor(178,124),"pc")
        pics=[]
        self.drawing.add_named(unit(pics,178,124,0),"hmd")
        set_units(pics,MODELS["pro"])
        rail.append(self.drawing)
        rail.append(middle(label("Business Streaming 1.2.10","small")))
        content=box(space=0,style="options")
        main.append(grow(content))
        self.scroll=Gtk.ScrolledWindow(vexpand=True)
        self.scroll.set_policy(Gtk.PolicyType.NEVER,Gtk.PolicyType.AUTOMATIC)
        content.append(self.scroll)
        self.panel=box(space=12,style="setupbody")
        self.scroll.set_child(self.panel)
        self.prev=button(tr("Back"),self.back)
        self.next=button(tr("Next"),self.advance,"main")
        self.info=label("","small")
        self.info.set_max_width_chars(32)
        actions=row(self.prev,grow(self.info),self.next,space=14)
        actions.add_css_class("wizardactions")
        content.append(actions)

    def shown(self):
        return self.app.root.get_visible_child_name()=="setup"

    def open(self):
        self.ip=self.app.entry.get_text()
        self.confirm=self.app.confirm.get_active()
        self.app.header.set_visible_child_name("setup")
        self.app.root.set_visible_child_name("setup")
        self.show(0)

    def leave(self):
        self.generation+=1
        self.app.home()

    def back(self):
        if self.step==0:self.leave()
        else:
            if self.step==1:
                self.ip=self.address.get_text()
                self.confirm=self.approval.get_active()
            self.show(self.step-1)

    def show(self,step):
        self.step=step
        self.generation+=1
        self.info.set_text("")
        self.info.remove_css_class("err")
        self.prev.set_label(tr("Later") if step==0 else tr("Back"))
        self.next.set_label(tr("Start Wi-Fi") if step==2 else tr("Next"))
        self.next.set_sensitive(True)
        for i,item in enumerate(self.steps):
            item.remove_css_class("current")
            item.remove_css_class("finished")
            if i<=step:item.add_css_class("current" if i==step else "finished")
        self.drawing.set_visible_child_name("pc" if step==0 else "hmd")
        while item:=self.panel.get_first_child():self.panel.remove(item)
        self.scroll.get_vadjustment().set_value(0)
        if step==0:self.begin_checks()
        elif step==1:self.wifi()
        else:self.summary()

    def begin_checks(self):
        self.next.set_sensitive(False)
        self.checked=False
        self.recheck=button(tr("Check again"),lambda:self.show(0),"link")
        self.recheck.set_sensitive(False)
        self.panel.append(row(grow(label(tr("Is your PC ready?"),"wizardtitle")),self.recheck))
        self.panel.append(label(tr("Tested on CachyOS with Hyprland and a Radeon RX 9070 XT. Other systems, including Fedora, are unverified."),"small"))
        self.spinner=Gtk.Spinner(spinning=True)
        self.panel.append(self.spinner)
        generation=self.generation
        def run():
            try:results=preflight.checks()
            except Exception:
                results=[("check","error",tr("Check failed"),tr("See the installation guide."))]
            GLib.idle_add(self.finish_checks,generation,results)
        threading.Thread(target=run,daemon=True).start()

    def finish_checks(self,generation,results):
        if generation!=self.generation or self.app.closing:return False
        self.spinner.set_visible(False)
        self.recheck.set_sensitive(True)
        issues=[r for r in results if r[1]!="ok"]
        fatal=any(r[1]=="error" for r in issues)
        self.checked=bool(results) and not fatal
        active=bool(self.app.proc)
        self.only_codec=getattr(results,"only_codec",None)
        area=box(space=0,style="info_table")
        self.panel.append(area)
        for key,status,title,hint in sorted(results,key=lambda r:{"error":0,"warn":1,"ok":2}[r[1]]):
            if key=="binaries" and status!="ok":hint=installation_hint()
            dot=label("●",{"error":"err","warn":"warn","ok":"ok"}[status],False)
            text=label(title,"settingtitle")
            inner=box(space=3)
            inner.append(text)
            if status!="ok":inner.append(label(hint,"small"))
            line=row(dot,grow(inner),space=12)
            line.set_tooltip_text(hint)
            line.add_css_class("checkrow")
            area.append(line)
        if active:
            self.info.set_text(tr("Stop Wi-Fi to run setup."))
            self.next.set_label(tr("Wi-Fi settings"))
            self.next.set_sensitive(True)
        elif not self.checked:
            self.info.set_text(tr("Resolve the red items first."))
            self.next.set_sensitive(True)
            self.next.set_label(tr("Installation guide"))
        else:
            self.info.set_text(tr("Yellow items are advisory.") if issues else tr("All checks passed."))
            self.next.set_sensitive(True)
        return False

    def wifi(self):
        self.panel.append(label(tr("Headset address"),"wizardtitle"))
        self.panel.append(label(tr("Use the same home network. Ideally, connect your PC by Ethernet and use 5 GHz Wi-Fi on the headset.")))
        self.panel.append(slab(text_block(tr("Where is the address?"),
            tr("Open Wi-Fi settings on the headset and select the connected network. Your router’s device list also shows its IPv4 address."))))
        self.address=Gtk.Entry(placeholder_text="192.168.1.42",max_length=15)
        self.address.set_text(self.ip)
        self.address.connect("activate",lambda *_:self.advance())
        self.address.update_property([Gtk.AccessibleProperty.LABEL],[tr("Headset IP")])
        self.panel.append(row(label(tr("Headset IP"),"settingtitle"),grow(self.address),space=16))
        self.approval=switch(self.confirm,tr("Confirm on PC"))
        self.panel.append(slab(text_block(tr("Confirm on PC"),
           tr("When off, the headset can connect automatically. Its IP address alone cannot prove its identity.")),self.approval))
        self.panel.append(label(tr("Only use a trusted network. Desktop and microphone access require separate permission."),"small"))
        self.address.grab_focus()

    def summary(self):
        self.panel.append(label(tr("Connect to SteamVR"),"wizardtitle"))
        self.panel.append(slab(text_block(NAME,self.ip+"   ·   "+("HEVC" if (self.only_codec or self.app.settings.codec)=="h265" else "H.264"))))
        for index,desc in enumerate((
            tr("Start Steam. Keep SteamVR closed for the first driver registration."),
            tr("Click Start Wi-Fi below. This registers the OpenVR driver and saves the headset IP address."),
            tr("Open PICO Business Streaming on the headset. Select “{0}” under Wi-Fi.").format(NAME),
            tr("Approve the request on the PC. SteamVR starts automatically.") if self.confirm else
            tr("A reconnect may start SteamVR automatically."))):
            self.panel.append(row(label(str(index+1),"stepno",False),grow(label(desc)),space=13))
        self.panel.append(label(tr("Tested on Neo3 Pro with Business Streaming 1.2.10. PICO Connect for consumer headsets is unsupported."),"small"))

    def advance(self):
        if self.app.proc:
            self.app.show_page("network")
            return
        if self.step==0:
            if not self.next.get_sensitive():return
            if not self.checked:
                self.app.open_file("BUILD.md")
                return
            self.show(1)
        elif self.step==1:
            try:self.ip=self.app.checked_address(self.address.get_text())
            except (ValueError,OSError,subprocess.SubprocessError) as err:
                self.info.add_css_class("err")
                self.info.set_text(str(err))
                return
            self.confirm=self.approval.get_active()
            self.show(2)
        else:
            self.app.fault=None
            self.app.entry.set_text(self.ip)
            if self.only_codec:self.app.codec.set_selected(0 if self.only_codec=="h265" else 1)
            self.app.confirm.set_active(self.confirm)
            self.app.commit()
            if self.app.fault:return
            self.app.home()
            if not self.app.fault:self.app.network_action()

# SPDX-License-Identifier: AGPL-3.0-or-later
"""GTK controls for the local Neo3 Pro session."""
from pathlib import Path
import re
import sys
import gi
gi.require_version("Gtk","4.0")
from gi.repository import Gtk,GLib
from stream_settings import MODES,Settings
HERE=Path(__file__).resolve().parent

def box(vertical=True, space=10, style=None):
    item=Gtk.Box(orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL,spacing=space)
    if style:item.add_css_class(style)
    return item

def label(text="",style="sub",wrap=True):
    item=Gtk.Label(label=text,xalign=.5 if style=="stepno" else 0,wrap=wrap)
    if style:item.add_css_class(style)
    return item

def button(text,cb,style=None):
    item=Gtk.Button(label=text)
    item.connect("clicked",lambda *_: cb())
    if style:item.add_css_class(style)
    return item

def grow(item):
    item.set_hexpand(True)
    return item

def row(*items,space=8):
    line=box(False,space)
    for w in items:
        w.set_valign(Gtk.Align.CENTER)
        line.append(w)
    return line

def check(text,active,tip):
    widget=Gtk.CheckButton(label=text,active=active)
    widget.set_tooltip_text(tip)
    return widget

def slider(low,high,value):
    item=Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL,low,high,1)
    item.set_value(value)
    item.set_draw_value(False)
    item.set_round_digits(0)
    return item

def dot(value):
    return f"{value:.1f}".replace(".","," if language.LANG=="de" else ".")

from ui_symbols import icon, nav_icon, monitor, unit
import headset,language
from language import tr
from specs import Specs
from business1 import NAME
from gi.repository import Pango

def middle(item):
    item.set_halign(Gtk.Align.CENTER)
    return item

def centered(text="",style="sub",wrap=True):
    txt=label(text,style,wrap)
    txt.set_justify(Gtk.Justification.CENTER)
    txt.set_xalign(.5)
    return txt

def spacing(w,h):
    item=box()
    item.set_size_request(w,h)
    return item

def text_block(title,info=""):
    desc=box(space=3)
    desc.append(label(title,"settingtitle"))
    if info:
        desc.append(label(info,"small") if isinstance(info,str) else info)
    return grow(desc)

def switch(value,title):
    item=Gtk.Switch(active=value)
    item.set_valign(Gtk.Align.CENTER)
    item.update_property([Gtk.AccessibleProperty.LABEL],[title])
    return item

def slab(*items):
    item=row(*items,space=14)
    item.add_css_class("slab")
    return item

def page():
    frame=Gtk.ScrolledWindow(vexpand=True,hexpand=True)
    frame.set_policy(Gtk.PolicyType.NEVER,Gtk.PolicyType.AUTOMATIC)
    canvas=box(space=10,style="setcontent")
    frame.set_child(canvas)
    return frame,canvas

def tool(glyph,title,func):
    return nav_icon(button("",func),glyph,title)

def div():
    return Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)

def clipped(txt,width=19):
    txt.set_ellipsize(Pango.EllipsizeMode.END)
    txt.set_max_width_chars(width)
    return txt

def links(*widgets):
    band=box(False,8)
    for w in widgets:band.append(w)
    return band

class Panel(Specs):
    def create_panel(self,profile):
        self.updating=True
        self.pending=0
        self.initialized=False
        self.locked=[]
        self.choice_id=headset.selected()
        self.pics=[]
        self.settings=profile
        self.ip_dirty=False
        # A fixed 3:2 window keeps tiling compositors from stretching the panel
        # across an entire 4K workspace. --resizable opts back into tiling.
        self.win.set_default_size(900,600)
        self.win.set_resizable("--resizable" in sys.argv)
        self.win.set_size_request(716,458)
        self.root=Gtk.Stack()
        self.root.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.root.set_transition_duration(125)
        self.win.set_child(self.root)
        self.make_header()
        self.make_home()
        from onboarding import Setup
        self.setup=Setup(self)
        self.make_settings(profile)
        self.apply_profile(profile)
        for ctl in (self.rate_ctl,self.sharp,self.volume):ctl.connect("value-changed",self.change)
        for ctl in (self.codec,self.hz):ctl.connect("notify::selected",self.change)
        for ctl in (self.mic,self.lanes,self.haptics,self.buffer,self.testbox,self.confirm):ctl.connect("notify::active",self.change)
        self.initialized=True
        self.updating=False
        self.paint_settings()
        self.home()

    def make_header(self):
        handle=Gtk.WindowHandle()
        self.win.set_titlebar(handle)
        self.header=Gtk.Stack()
        handle.set_child(self.header)
        self.header.add_css_class("header")
        self.diag=tool("status",tr("Connection diagnostics"),lambda:self.show_page("diagnosis"))
        self.help=tool("help",tr("Help"),lambda:self.show_page("help"))
        self.more=tool("gear",tr("Settings"),lambda:self.show_page("video"))
        mark=Gtk.Image.new_from_file(str(HERE/"pico-wlan.svg"))
        mark.set_pixel_size(30)
        title=row(mark,grow(label("Linux VR   ·   PICO Business Streaming","appname",False)),space=14)
        title.set_margin_start(10)
        close=tool("close",tr("Close"),self.win.close)
        self.close_btn=close
        close.add_css_class("close")
        system=tool("system",tr("System"),lambda:self.go_spec("pc"))
        group=row(grow(title),self.help,system,self.diag,self.more,div(),tool("min",tr("Minimize"),self.win.minimize),close,space=3)
        self.header.add_named(group,"home")
        self.done=button(tr("Done"),self.home,"link")
        self.back=tool("back",tr("Back"),self.home)
        self.save_note=label("","small",False)
        self.header.add_named(row(self.back,grow(box()),self.save_note,self.done,space=14),"settings")

    def device_button(self,picture,key,title):
        target=button("",lambda:self.go_spec(key),"device")
        target.set_child(picture)
        target.set_tooltip_text(title)
        target.update_property([Gtk.AccessibleProperty.LABEL],[title])
        return target

    def make_home(self):
        area=box(space=0,style="surface")
        self.root.add_named(area,"home")
        self.home_scroll=Gtk.ScrolledWindow(vexpand=True)
        self.home_scroll.set_policy(Gtk.PolicyType.NEVER,Gtk.PolicyType.AUTOMATIC)
        area.append(self.home_scroll)
        main=box(space=0,style="home")
        main.set_valign(Gtk.Align.CENTER)
        self.home_scroll.set_child(main)
        self.main_area=main
        self.devices=Gtk.Stack()
        self.devices.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.devices.set_transition_duration(112)
        # One connection view while waiting, three battery readouts in a session.
        self.dots=[]
        link=box(False,11)
        for i in range(3):
            dot=spacing(8,8)
            dot.add_css_class("dot")
            self.dots.append(dot)
            link.append(dot)
        self.link=link
        link.set_valign(Gtk.Align.CENTER)
        link.set_margin_bottom(20)
        self.pcname=clipped(centered(NAME,"devicename",False),21)
        self.pcname.set_tooltip_text(NAME)
        self.pcname.set_selectable(True)
        a,b=box(space=8),box(space=8)
        a.append(self.device_button(monitor(208,142),"pc",tr("System")))
        a.append(self.pcname)
        b.append(self.device_button(unit(self.pics,208,142,0),"hmd",tr("Headset")))
        self.hmd_name=clipped(centered("PICO Neo3 Pro","devicename",False),26)
        b.append(self.hmd_name)
        pair=middle(row(a,link,b,space=40))
        self.devices.add_named(pair,"waiting")
        linked=box(False,20)
        self.levels=[]
        for i,(name,width,t) in enumerate((("left",148,tr("Left")),("neo",202,"Neo3 Pro"),("control",148,tr("Right")))):
            body=box(space=8)
            body.append(self.device_button(unit(self.pics,width,136,(1,0,2)[i]),"hmd",tr("Headset")))
            caption=centered(t,"devicename",False)
            body.append(caption)
            self.levels.append((caption,t))
            linked.append(body)
        self.devices.add_named(middle(linked),"live")
        main.append(self.devices)
        self.headline=centered("","hero")
        self.headline.set_margin_top(32)
        self.message=centered()
        self.message.set_margin_top(7)
        self.message.set_max_width_chars(72)
        self.message.set_selectable(True)
        self.live_hint=label("","badge",False)
        self.live_hint.set_margin_top(32)
        main.append(middle(row(self.headline,self.live_hint,space=12)))
        main.append(self.message)
        self.battery=label("","small",False)
        self.battery.set_visible(False)
        self.action=button(tr("Start Wi-Fi"),self.toggle,"main")
        self.action.set_size_request(154,44)
        self.desktop.open_btn.add_css_class("main")
        self.desktop.open_btn.set_size_request(154,44)
        self.desktop.stop_btn.set_size_request(-1,44)
        self.prefer_settings=button(tr("Settings"),lambda:self.show_page("video"),"main")
        self.prefer_settings.set_size_request(154,44)
        self.allow_btn=button(tr("Allow"),lambda:self.answer(True),"main")
        self.deny_btn=button(tr("Decline"),lambda:self.answer(False))
        self.actions=middle(row(self.allow_btn,self.deny_btn,self.prefer_settings,self.desktop.open_btn,self.desktop.stop_btn,self.action,space=12))
        self.actions.set_margin_top(26)
        main.append(self.actions)
        self.foot=centered("","small")
        self.foot.set_margin_top(14)
        self.foot.set_max_width_chars(80)
        main.append(self.foot)
        self.trouble=button(tr("Can’t see your PC?"),lambda:self.show_page("network" if self.blocked else "help"),"subtle")
        main.append(middle(self.trouble))
        self.footer=row(icon("wifi",18),space=9)
        self.footer.add_css_class("footer")
        self.pill=label("","status",False)
        self.footer.append(self.pill)
        self.quick=button("",lambda:self.show_page("video"),"profile")
        self.quick_text=clipped(label("","quicktext",False),31)
        self.quick.set_child(row(self.quick_text,icon("next",15),space=8))
        self.quick.update_property([Gtk.AccessibleProperty.LABEL],[tr("Video settings")])
        self.quick.set_tooltip_text(tr("Open video settings"))
        self.footer.append(div())
        self.session_text=clipped(label("","small",False),34)
        self.footer.append(self.session_text)
        self.quality_indicator=label("","small",False)
        self.footer.append(self.quality_indicator)
        self.footer.append(grow(box()))
        self.footer.append(self.quick)
        area.append(self.footer)
        self.home_scroll.get_vadjustment().connect("notify::page-size",self.fit_home)

    def fit_home(self,adjustment,*_):
        small=0<adjustment.get_page_size()<422
        (self.main_area.add_css_class if small else self.main_area.remove_css_class)("compact")
        for w in (self.headline,self.live_hint):w.set_margin_top(13 if small else 32)
        self.actions.set_margin_top(13 if small else 26)
        self.foot.set_margin_top(7 if small else 14)

    def make_settings(self,p):
        body=box(False,0,"surface")
        self.root.add_named(body,"settings")
        side=box(space=4,style="side")
        side.set_size_request(182,-1)
        title=label(tr("Settings"),"settingshead",False)
        side.append(title)
        body.append(side)
        self.options=Gtk.Stack(hexpand=True,vexpand=True)
        self.options.add_css_class("options")
        self.options.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.options.set_transition_duration(105)
        body.append(self.options)
        self.nav={}
        self.pages={}
        for key,text,glyph in (
            ("video",tr("Video"),"video"),("audio",tr("Audio"),"audio"),
            ("controller",tr("Controller"),"controls"),("network",tr("Wi-Fi"),"wifi"),
            ("system",tr("System"),"system"),("diagnosis",tr("Diagnostics"),"status"),("help",tr("Help"),"help")):
            item=Gtk.ToggleButton()
            item.set_child(row(icon(glyph,19),label(text,"navtext",False),space=13))
            item.add_css_class("nav")
            if self.nav:item.set_group(self.nav["video"])
            self.nav[key]=item
            side.append(item)
            frame,inner=page()
            self.pages[key]=inner
            self.options.add_named(frame,key)
            item.connect("toggled",self.select_page,key)
        space=box()
        space.set_vexpand(True)
        side.append(space)
        info=label(tr("Linux  ·  Unofficial"),"info",False)
        info.set_margin_start(14)
        side.append(info)
        self.video_panel(p)
        self.audio_panel(p)
        self.controller_panel(p)
        self.network_panel(p)
        self.system_panel()
        self.diagnostic_panel()
        self.help_panel()

    def video_panel(self,p):
        screen=self.pages["video"]
        self.mode_info=label("","small",True)
        self.reset_btn=button(tr("Reset"),self.defaults,"link")
        self.reset_btn.set_tooltip_text(tr("Reset video settings only"))
        self.locked.append(self.reset_btn)
        screen.append(row(grow(label(tr("Resolution per eye"),"title")),self.reset_btn))
        sets=box(False,6)
        sets.set_homogeneous(True)
        self.modes={}
        for k,m in MODES.items():
            btn=Gtk.ToggleButton()
            btn.add_css_class("mode")
            if k>1:btn.set_group(self.modes[1])
            lines=box(space=4)
            lines.append(centered(m.title,"modehead",False))
            lines.append(centered(f"{m.render} × {m.render}","modesize",False))
            btn.set_child(lines)
            btn.set_tooltip_text(tr("{0} × {0} per eye in SteamVR. Video at {1} × {2}, up to {3} Mbps.").format(m.render,m.encoded*2,m.encoded,m.mbps))
            btn.update_property([Gtk.AccessibleProperty.LABEL],[tr("{0}, {1} × {1} per eye").format(m.title,m.render)])
            self.modes[k]=btn
            sets.append(btn)
            btn.connect("toggled",self.mode_changed,k)
        self.locked.append(sets)
        screen.append(sets)
        screen.append(self.mode_info)
        self.hz=Gtk.DropDown.new_from_strings(["72 Hz","90 Hz"])
        self.codec=Gtk.DropDown.new_from_strings(["HEVC","H.264"])
        self.hz.update_property([Gtk.AccessibleProperty.LABEL],[tr("Refresh rate")])
        self.codec.update_property([Gtk.AccessibleProperty.LABEL],[tr("Video codec")])
        self.locked.extend([self.hz,self.codec])
        screen.append(slab(grow(label(tr("Refresh rate"),"settingtitle")),self.hz,spacing(8,1),
                           grow(label(tr("Codec"),"settingtitle")),self.codec))
        self.rate_ctl=slider(8,100,p.bitrate)
        self.sharp=slider(0,100,p.sharpness)
        self.locked.append(self.rate_ctl)
        self.rate_txt=label("","value",False)
        self.sharp_txt=label("","value",False)
        for name,value,ctl,tip in (
            (tr("Max bitrate"),self.rate_txt,self.rate_ctl,tr("More data preserves fine detail. Reduce this limit if Wi-Fi stutters.")),
            (tr("Sharpness"),self.sharp_txt,self.sharp,tr("Adjustable while streaming."))):
            value.set_width_chars(10)
            value.set_xalign(1)
            key=label(name,"settingtitle",False)
            key.set_width_chars(12)
            screen.append(slab(key,grow(ctl),value))
            ctl.set_tooltip_text(tip)
            ctl.update_property([Gtk.AccessibleProperty.LABEL],[name])
        self.buffer=switch(p.buffered,tr("Frame buffering"))
        screen.append(slab(text_block(tr("Frame buffering"),tr("Smooths out uneven frame delivery. May increase latency.")),self.buffer))
        self.warning=label("","small")
        screen.append(self.warning)
        self.lock_note=label(tr("You can adjust sharpness and buffering while streaming. Disconnect to change other settings."),"small")
        screen.append(self.lock_note)

    def audio_panel(self,p):
        screen=self.pages["audio"]
        screen.append(label(tr("Audio"),"title"))
        self.volume=slider(0,100,p.volume)
        self.volume.update_property([Gtk.AccessibleProperty.LABEL],[tr("Volume")])
        self.volume_txt=label("","value",False)
        self.mic=switch(False,tr("Share microphone"))
        self.locked.extend([self.volume,self.mic])
        screen.append(slab(label(tr("Volume"),"settingtitle",False),grow(self.volume),self.volume_txt))
        screen.append(label(tr("This does not change the PC volume."),"small"))
        screen.append(slab(text_block(tr("Share microphone"),tr("For the next session. Select “PICO Neo3 Mic” in your voice app.")),self.mic))
        self.mic_note=label(tr("The microphone stays off on a direct reconnect."),"small")
        screen.append(self.mic_note)
        screen.append(label(tr("Change these settings before connecting."),"small"))

    def controller_panel(self,p):
        screen=self.pages["controller"]
        screen.append(label(tr("Controller"),"title"))
        self.haptics=switch(p.haptics,tr("Vibration"))
        self.locked.append(self.haptics)
        screen.append(slab(text_block(tr("Vibration"),tr("Send SteamVR haptics to your controllers.")),self.haptics))
        self.pc_desktop=button(tr("Desktop in VR"),self.desktop.dialog,"link")
        screen.append(row(grow(label(tr("Desktop in the headset"),"title")),self.pc_desktop))
        for title,sub in ((tr("Open Linux VR"),tr("Press both thumbsticks for two seconds and release.")),
                          (tr("Using the mouse"),tr("Select “Mouse control” with the trigger. Hold the trigger to drag.")),
                          (tr("Zoom in 2.5×"),tr("Point at text and press both sticks for two seconds. Repeat to zoom out."))):
            screen.append(slab(text_block(title,sub)))

    def network_panel(self,p):
        screen=self.pages["network"]
        screen.append(label(tr("Wi-Fi connection"),"title"))
        self.pc=label("","small",True)
        self.pc.set_selectable(True)
        self.entry=Gtk.Entry(placeholder_text="192.0.2.46",max_length=45)
        self.entry.set_width_chars(17)
        self.entry.update_property([Gtk.AccessibleProperty.LABEL],[tr("Headset IP address")])
        self.entry.connect("activate",lambda *_:self.network_action())
        self.entry.connect("changed",self.address_changed)
        screen.append(slab(text_block(tr("Headset IP"),tr("Stop Wi-Fi to edit.")),self.entry))
        self.net_toggle=button(tr("Start Wi-Fi"),self.network_action,"main")
        screen.append(row(grow(self.pc),self.net_toggle))
        self.net_note=label("","small")
        screen.append(self.net_note)
        self.lanes=switch(p.dual,tr("Dual video channels"))
        self.testbox=switch(self.short,tr("20-second quick test"))
        self.confirm=switch(p.confirm,tr("Confirm on PC"))
        self.locked.extend([self.lanes,self.testbox,self.confirm])
        screen.append(slab(text_block(tr("Confirm on PC"),
            tr("Ask before each new session. Turning this off allows direct reconnection.")),self.confirm))
        self.background=switch(False,tr("Close to system tray"))
        self.background_note=label("","small")
        screen.append(slab(text_block(tr("Close to system tray"),self.background_note),self.background))
        screen.append(slab(text_block(tr("Dual video channels"),tr("Alternate frames between two connections.")),self.lanes))
        screen.append(slab(text_block(tr("20-second quick test"),tr("Wi-Fi stops after 20 seconds or when you disconnect.")),self.testbox))
        self.firewall=button(tr("Check UFW and show rules"),self.rules)
        self.firewall.set_visible(False)
        screen.append(self.firewall)
        self.vrbutton=button(tr("Open SteamVR"),self.steam)
        self.steam_status=label(tr("Starts automatically when you connect."),"small")
        screen.append(slab(text_block("SteamVR",self.steam_status),self.vrbutton))

    def diagnostic_panel(self):
        screen=self.pages["diagnosis"]
        screen.append(row(grow(label(tr("Connection"),"title")),button(tr("Log"),self.report,"link")))
        self.states=[]
        stage=box(False,10)
        stage.add_css_class("slab")
        stage.set_homogeneous(False)
        for what in (tr("Headset"),"SteamVR",tr("Tracking"),tr("Stereo"),tr("Audio")):
            item=label(what,"lamp",False)
            self.states.append(item)
            stage.append(grow(item))
        screen.append(stage)
        self.numbers=[]
        for name,unit,tip in (
            (tr("Frame rate"),"FPS",tr("Stereo frames sent per second.")),
            (tr("PC processing"),"ms",tr("From SteamVR frame to video packet.")),
            (tr("Bitrate"),tr("Mbps"),tr("Video data sent over Wi-Fi.")),
            (tr("PICO feedback"),"ms",tr("Headset timing. Excludes part of the display latency."))):
            v=label("—","value",False)
            self.numbers.append(v)
            screen.append(slab(text_block(name,tip),v,label(unit,"small",False)))
        screen.append(self.battery)
        self.diag_note=label(tr("Readings appear about five seconds after streaming starts."),"small")
        screen.append(self.diag_note)

    def help_panel(self):
        screen=self.pages["help"]
        from onboarding import help_links
        screen.append(label("Linux VR   ·   PICO Business Streaming","title"))
        help_links(self,screen)
        self.language=Gtk.DropDown.new_from_strings([tr("System"),tr("German"),tr("English")])
        self.language.update_property([Gtk.AccessibleProperty.LABEL],[tr("Language")])
        self.language.set_selected(("system","de","en").index(language.CHOICE))
        self.language.connect("notify::selected",self.language_changed)
        self.lang_note=label(tr("Changes take effect on the next launch."),"small")
        screen.append(slab(text_block(tr("Language"),self.lang_note),self.language))
        screen.append(slab(text_block(tr("Can’t see your PC?"),tr("Select “{0}” in PICO Business Streaming under Wi-Fi. Connect both devices to the same network.").format(NAME)),button(tr("Wi-Fi"),lambda:self.show_page("network"))))
        screen.append(slab(text_block(tr("Stuck on “Starting SteamVR”"),tr("Put on the headset and move your head slightly. If the screen stays blank, reopen the PICO app and reconnect."))))
        screen.append(slab(text_block(tr("View the desktop"),tr("Select the “Linux VR” tab in the SteamVR dashboard.")),button(tr("Controls"),lambda:self.show_page("controller"))))
        screen.append(slab(text_block(tr("Disconnect"),tr("Press Esc in the main window to stop Wi-Fi. Press Ctrl+Q to quit, even with the tray enabled."))))
        screen.append(row(grow(label(tr("Independent Linux host for PICO Neo3 Pro."),"small")),button(tr("Open guide"),self.guide,"link")))

    def language_changed(self,btn,*_):
        try:
            language.save_choice(("system","de","en")[btn.get_selected()])
            self.lang_note.set_text(tr("Saved. Reopen the app to change languages."))
        except OSError:
            self.lang_note.set_text(tr("Could not save"))

    def select_page(self,btn,key):
        if btn.get_active():
            self.options.set_visible_child_name(key)
            if key=="system":self.start_details()
            self.options.get_visible_child().get_vadjustment().set_value(0)

    def show_page(self,key):
        self.nav[key].set_active(True)
        self.root.set_visible_child_name("settings")
        self.header.set_visible_child_name("settings")
        self.nav[key].grab_focus()

    def address_changed(self,*args):
        self.ip_dirty=True
        self.save_note.set_text(tr("Address changed"))

    def network_action(self):
        self.toggle()
        if self.proc and self.proc.poll() is None:
            self.home()

    def home(self):
        if self.ip_dirty and not self.listening and not self.save_address():
            self.show_page("network")
            self.entry.grab_focus()
            return
        if self.pending:
            GLib.source_remove(self.pending)
            self.commit()
        self.root.set_visible_child_name("home")
        self.header.set_visible_child_name("home")
        self.home_scroll.get_vadjustment().set_value(0)

    def live_panel(self,busy,late):
        online=bool(self.streaming and self.tracking and not late)
        self.devices.set_visible_child_name("live" if online else "waiting")
        self.net_toggle.set_label(self.action.get_label())
        self.net_note.set_text(self.message.get_text() if self.fault or not busy else tr("Keep the app open so your headset can find this PC."))
        self.net_note.set_visible(bool(self.fault or not busy))
        self.pc_desktop.set_sensitive(bool(busy and (not self.desktop.suspended or not self.streaming)))
        self.lock_note.set_visible(self.requested)
        for i,d in enumerate(self.dots):
            (d.add_css_class if busy else d.remove_css_class)("ready")
        self.link.set_opacity(1 if busy else .35)
        (self.net_toggle.add_css_class if busy else self.net_toggle.remove_css_class)("stop")
        self.action.set_sensitive(not self.closing)
        self.net_toggle.set_sensitive(not self.closing)
        self.entry.set_sensitive(not busy and not self.closing)
        self.desktop.open_btn.set_sensitive((not self.desktop.suspended or not self.streaming)
            and (not self.desktop.proc or self.desktop.state in ("OPEN","VIEW_ONLY","CONTROL","PAUSED","CARD","READY")))
        self.live_hint.set_text(tr("Connected") if online else "")
        self.live_hint.set_visible(online)
        asks=bool(self.pending_request and busy and not self.requested)
        self.allow_btn.set_visible(asks)
        self.deny_btn.set_visible(asks)
        self.prefer_settings.set_visible(busy and not self.requested and not self.desktop.choice and not asks)
        if asks:self.confirm.set_sensitive(False)
        self.desktop.open_btn.set_visible(self.desktop.choice is None and self.streaming and not late)
        self.trouble.set_label(tr("Can’t see your PC?") if not self.blocked else tr("Check firewall"))
        self.diag_note.set_visible(not self.streaming or not self.rate)
        self.quality_indicator.set_visible(bool(online and self.mbps))
        if online and self.mbps:
            self.quality_indicator.set_text(tr("{0} Mbps").format(dot(self.mbps)))
        if self.requested:
            self.desktop.stop_btn.set_visible(bool(self.desktop.choice or (self.desktop.proc and (not self.desktop.remote or self.desktop.state not in ("READY", "")))))
        self.battery.set_visible(bool(self.charge))
        levels=dict(re.findall(r"(Battery|L|R) (\d+) %",self.charge))
        for (caption,t),key in zip(self.levels,["L","Battery","R"]):
            if key=="Battery": t=self.display_name.removeprefix("PICO ")
            caption.set_text(t+("   "+levels[key]+" %" if key in levels else ""))
        self.trouble.set_visible(busy and not self.requested and not self.desktop.choice and not asks)
        self.foot.set_visible(bool(self.desktop.footer() or (self.requested and self.mic.get_active())))
        self.session_text.set_text(
            (dot(self.rate)+" FPS" if self.rate and online else "SteamVR") if online else
            (tr("20-second test") if self.testbox.get_active() else "PICO Business Streaming 1.2.10"))
        if self.fault or (self.requested and late):
            self.session_text.set_text(tr("Check your connection"))
    def apply_profile(self,p):
        self.updating=True
        self.modes[p.quality].set_active(True)
        self.hz.set_selected(int(p.hz==90))
        self.codec.set_selected(int(p.codec=="h264"))
        self.rate_ctl.set_value(p.bitrate)
        self.sharp.set_value(p.sharpness)
        self.volume.set_value(p.volume)
        self.lanes.set_active(p.dual)
        self.confirm.set_active(p.confirm)
        self.buffer.set_active(p.buffered)
        self.haptics.set_active(p.haptics)
        self.updating=False

    def defaults(self):
        from dataclasses import replace
        p=self.settings
        self.apply_profile(replace(Settings(),volume=p.volume,haptics=p.haptics,dual=p.dual,confirm=p.confirm))
        self.change()

    def mode_changed(self,btn,key):
        if self.updating or not btn.get_active():return
        self.updating=True
        self.rate_ctl.set_value(MODES[key].mbps)
        self.sharp.set_value(MODES[key].sharpness)
        self.updating=False
        self.change()

    def change(self,*_):
        if self.updating or not self.initialized:return
        q=next((k for k,btn in self.modes.items() if btn.get_active()),self.settings.quality)
        self.settings=Settings(quality=q,hz=(72,90)[self.hz.get_selected()],bitrate=round(self.rate_ctl.get_value()),
            sharpness=round(self.sharp.get_value()),codec=("h265","h264")[self.codec.get_selected()],
            dual=self.lanes.get_active(),buffered=self.buffer.get_active(),haptics=self.haptics.get_active(),
            volume=round(self.volume.get_value()),confirm=self.confirm.get_active())
        self.paint_settings()
        if self.pending:GLib.source_remove(self.pending)
        if _ and _[0] in (self.rate_ctl,self.sharp,self.volume):
            self.pending=GLib.timeout_add(110,self.commit)
        else:
            self.commit()

    def paint_settings(self):
        p=self.settings
        self.rate_txt.set_text(tr("{0} Mbps").format(p.bitrate))
        self.sharp_txt.set_text(f"{p.sharpness} %")
        self.volume_txt.set_text(f"{p.volume} %")
        self.paint_stream(p)
        self.mode_info.set_text(tr("Combined video resolution of {0} × {1} pixels").format(2*p.mode.encoded,p.mode.encoded))
        self.quick_text.set_text(f"{p.mode.title}   ·   {p.hz} Hz   ·   {'HEVC' if p.codec=='h265' else 'H.264'}")
        hints=[]
        if p.hz==90:hints.append(tr("Set the headset to 90 Hz as well."))
        if p.quality==4:hints.append(tr("Ultra at 90 Hz may drop frames.") if p.hz==90 else tr("Ultra uses more GPU power."))
        if p.bitrate>=65:hints.append(tr("Try a lower bitrate if the wireless signal is unstable."))

        self.warning.set_text("  ".join(hints))
        self.warning.set_visible(bool(hints))

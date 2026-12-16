# SPDX-License-Identifier: AGPL-3.0-or-later
"""Presentation only. Driver settings and headset identity are independent."""
import threading
from gi.repository import Gtk,GLib,Pango
from language import tr
import headset, techinfo
from ui_symbols import set_units, unit

def text(name,css="small"):
    item=Gtk.Label(label=name,xalign=0,wrap=True,wrap_mode=Pango.WrapMode.WORD_CHAR)
    item.add_css_class(css)
    return item

def group(container,title,values):
    if title:container.append(text(title,"title"))
    table=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=0)
    table.add_css_class("info_table")
    fields=[]
    for n,(key,val) in enumerate(values):
        line=Gtk.Box(spacing=10)
        line.add_css_class("data_row")
        if n:line.add_css_class("ruled")
        k=text(key)
        k.set_size_request(134,-1)
        v=text(val,"data_value")
        v.set_hexpand(True)
        v.set_xalign(1)
        v.set_justify(Gtk.Justification.RIGHT)
        v.set_selectable(True)
        v.set_max_width_chars(38)
        line.append(k)
        line.append(v)
        table.append(line)
        fields.append(v)
    container.append(table)
    return fields

def clear(container):
    while child:=container.get_first_child():container.remove(child)

class Specs:
    def system_panel(self):
        screen=self.pages["system"]
        tabs=Gtk.Box(spacing=6,homogeneous=True)
        self.spec_stack=Gtk.Stack()
        self.spec_stack.set_vhomogeneous(False)
        self.spec_tabs={}
        self.spec_areas={}
        for key,title in [("pc","PC"),("hmd",tr("Headset")),("stream",tr("Streaming"))]:
            btn=Gtk.ToggleButton(label=title)
            btn.add_css_class("mode")
            if self.spec_tabs:btn.set_group(self.spec_tabs["pc"])
            self.spec_tabs[key]=btn
            tabs.append(btn)
            area=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=10)
            self.spec_stack.add_named(area,key)
            self.spec_areas[key]=area
            btn.connect("toggled",self.choose_spec,key)
        self.spec_tabs["pc"].set_active(True)
        self.details_started=False
        screen.append(tabs)
        screen.append(self.spec_stack)
        area=self.spec_areas["hmd"]
        top=Gtk.Box(spacing=12)
        top.append(unit(self.pics,124,82,0))
        choices=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=5,hexpand=True,valign=Gtk.Align.CENTER)
        self.model_keys=["auto",*headset.MODELS]
        self.selector=Gtk.DropDown.new_from_strings([tr("Automatic")]+[m.name for m in headset.MODELS.values()])
        self.selector.set_selected(self.model_keys.index(self.choice_id))
        self.selector.update_property([Gtk.AccessibleProperty.LABEL],[tr("Display model")])
        self.selector.connect("notify::selected",self.model_changed)
        choices.append(self.selector)
        self.model_note=text("")
        choices.append(self.model_note)
        top.append(choices)
        area.append(top)
        self.hmd_info=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=10)
        area.append(self.hmd_info)
        self.show_detected(None)
        self.stream_info=group(self.spec_areas["stream"],tr("Stream settings"),[
            (n,"—") for n in (tr("Profile"),"SteamVR",tr("Video frame"),tr("Encoding"),
                           tr("Max bitrate"),tr("Sharpness"),tr("Video channels"),tr("Audio"),tr("Desktop"))])
        self.spec_areas["stream"].append(text(tr("Configured values. Open Diagnostics for live readings.")))
        self.spec_areas["stream"].append(text(tr("Only Neo3 Pro with Business Streaming 1.2.10 has been tested. Model selection is a preview. PICO Connect is unsupported.")))

    def choose_spec(self,btn,key):
        if btn.get_active():
            self.spec_stack.set_visible_child_name(key)
            if self.options.get_visible_child_name()=="system":
                self.options.get_visible_child().get_vadjustment().set_value(0)

    def start_details(self):
        if self.details_started:return
        self.details_started=True
        def worker():
            try:info=techinfo.details()
            except Exception:info=[]
            GLib.idle_add(self.fill_details,info)
        threading.Thread(target=worker,daemon=True).start()

    def fill_details(self,info):
        if self.closing:return False
        area=self.spec_areas["pc"]
        if not info:area.append(text(tr("System details unavailable.")))
        for title,values in reversed(info):group(area,title,values)
        return False

    def go_spec(self,key):
        self.show_page("system")
        self.spec_tabs[key].set_active(True)

    def model_changed(self,btn,*_):
        prev=self.choice_id
        self.choice_id=self.model_keys[btn.get_selected()]
        try:headset.choose(self.choice_id)
        except OSError:
            self.choice_id=prev
            self.save_note.set_text(tr("Could not save"))
        self.show_detected(self.detected)
        self.render()

    def show_detected(self,detected):
        self.detected=detected if detected in headset.MODELS else None
        auto=self.choice_id=="auto"
        key=(self.detected or "pro") if auto else self.choice_id
        m=headset.MODELS[key]
        self.display_name=m.name
        self.hmd_name.set_text(m.name)
        set_units(self.pics,m)
        if self.detected:
            note=tr("Reported by headset: {0}").format(headset.MODELS[self.detected].name)
        else:note=tr("Preview. No model reported yet.") if auto else tr("Manual preview")
        self.model_note.set_text(note)
        clear(self.hmd_info)
        neo=m.family=="neo3"
        ultra=m.family=="pico4ultra"
        specs=[(tr("Chip"),"Snapdragon XR2 Gen 2" if ultra else "Snapdragon XR2"),
               (tr("Display per eye"),"1832 × 1920" if neo else "2160 × 2160"),
               (tr("Refresh rate"),"90 Hz" if ultra else "72 / 90 Hz"),
               (tr("Optics"),"Fresnel · 98°" if neo else "Pancake · 105°"),
               (tr("Controller"),"2 × 6DoF")]
        if m.memory:specs.insert(1,(tr("RAM / storage"),m.memory))
        if m.battery:specs.append((tr("Battery"),m.battery))
        if key in ("pro","eye"):specs.append(("IPD","55–71 mm" if key=="eye" else tr("58 / 63.5 / 69 mm")))
        group(self.hmd_info,m.name,specs)
        self.hmd_info.append(text(tr("Manufacturer specifications. Model selection only changes the images and details. Streaming has been tested on Neo3 Pro with 1.2.10.")))

    def paint_stream(self,p):
        for label,value in zip(self.stream_info,[p.mode.title,
               tr("{0} × {0} per eye").format(p.mode.render),f"{2*p.mode.encoded} × {p.mode.encoded}",
               f"{'HEVC' if p.codec=='h265' else 'H.264'} · {p.hz} Hz · VA-API",
               tr("{0} Mbps").format(p.bitrate),f"{p.sharpness} %","2" if p.dual else "1",
               "PipeWire · 48 kHz · Stereo",tr("Up to 2560 × 1440 · 24 Hz · 2.5×")]):
            label.set_text(value)

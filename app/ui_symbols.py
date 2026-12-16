# SPDX-License-Identifier: AGPL-3.0-or-later
"""Resolution independent toolbar and navigation glyphs for GTK."""
from pathlib import Path
import gi
import os
gi.require_version("Gtk","4.0")
gi.require_version("Gdk","4.0")
from gi.repository import Gtk, Gdk, GLib

ASSETS=Path(__file__).resolve().parent/"ui"
GLYPHS={
    "back": 'M20 12H4m7-7-7 7 7 7',
    "next": 'M9 5l7 7-7 7',
    "close": 'M6 6l12 12M6 18 18 6',
    "min": 'M5 12h14',
    "wifi": 'M2 8q10-8.5 20 0M5.5 12q6.5-5.8 13 0M9 16q3-2.6 6 0M12 19h.1',
    "help": 'M21.5 12a9.5 9.5 0 1 1-19 0 9.5 9.5 0 1 1 19 0M9.3 9a2.8 2.8 0 1 1 4.7 2c-1.6 1.3-2 1.4-2 2.7M12 17h.1',
    "gear": '<path d="M12 1 22 6.5v11L12 23 2 17.5v-11zM12 7.3a4.7 4.7 0 1 0 .01 9.4 4.7 4.7 0 1 0-.01-9.4" fill="currentColor" stroke="none" fill-rule="evenodd"/><circle cx="12" cy="12" r="2" fill="currentColor" stroke="none"/>',
    "video": '<path d="M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M10 7v10l7-5z" fill="currentColor" stroke="none" fill-rule="evenodd"/>',
    "audio": '<path d="M4 10v4m5-9v14m6-14v14m5-9v4" stroke-width="3.1"/>',
    "controls": 'M9 7h6c5-2 6 4 7 10 .4 3-2 4-4 2l-3.5-3h-5L6 19c-2 2-4.4 1-4-2C3 11 4 5 9 7zM6 12h4M8 10v4M17 11h.2M15 13h.2',
    "status": 'M3 12h4l3-8 4 16 3-8h4',
    "system": "M5 5h14v14H5zM9 9h6v6H9zM9 2v3M15 2v3M9 19v3M15 19v3M2 9h3M2 15h3M19 9h3M19 15h3",
    "info": 'M21.5 12a9.5 9.5 0 1 1-19 0 9.5 9.5 0 1 1 19 0M12 11v5m0-9h.1',
    "check": 'M4 12l5 5L20 6',
    "book": 'M6 4h13v16H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2M4 18q0-2 2-2h13M8 8h7',
}
def icon(name,size=20,color="#b7b7b7"):
    paths=GLYPHS[name]
    if not paths.startswith("<"):paths=f'<path d="{paths}"/>'
    data=(f'<svg xmlns="http://www.w3.org/2000/svg" width="{size*3}" height="{size*3}" viewBox="0 0 24 24" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.85" fill="none" color="{color}" stroke="{color}">{paths}</svg>')
    tex=Gdk.Texture.new_from_bytes(GLib.Bytes.new(data.encode()))
    item=Gtk.Image.new_from_paintable(tex)
    item.set_pixel_size(size)
    return item

def nav_icon(btn, name, title, size=20):
    btn.set_child(icon(name,size))
    btn.set_tooltip_text(title)
    btn.update_property([Gtk.AccessibleProperty.LABEL],[title])
    btn.add_css_class("tool")
    return btn

def _frame(width,height):
    stage=Gtk.Overlay()
    stage.set_child(Gtk.Box())
    stage.set_size_request(width,height)
    stage.set_halign(Gtk.Align.CENTER)
    stage.set_valign(Gtk.Align.CENTER)
    return stage

def _picture(source):
    pic=Gtk.Picture.new_for_filename(str(source))
    pic.set_content_fit(Gtk.ContentFit.CONTAIN)
    pic.set_can_shrink(True)
    return pic

def monitor(width,height):
    from techinfo import distro
    from devices import system_icon,short_name,logo_names
    info=distro()
    stage=_frame(width,height)
    stage.add_overlay(_picture(ASSETS/"pc.svg"))
    stack=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=2,halign=Gtk.Align.CENTER,valign=Gtk.Align.CENTER)
    stack.set_margin_bottom(round(height*.175))
    stage.add_overlay(stack)
    file=system_icon(info)
    size=round(height*.32)
    logo=None
    if file:
        logo=Gtk.Image.new_from_file(str(file))
    else:
        theme=Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
        names=logo_names(info)+["distributor-logo","linux","linux-symbolic"]
        key=next((key for key in names if theme.has_icon(key)),None)
        if key:logo=Gtk.Image.new_from_icon_name(key)
    if logo:
        logo.set_pixel_size(size)
        stack.append(logo)
    title=Gtk.Label(label=short_name(info))
    title.add_css_class("osname")
    stack.append(title)
    stage.set_tooltip_text(info["name"])
    return stage

def unit(pics,width,height,index):
    stage=_frame(width,height)
    pic=Gtk.Picture()
    pic.set_can_shrink(True)
    pic.set_content_fit(Gtk.ContentFit.CONTAIN)
    stage.add_overlay(pic)
    pics.append((pic,index))
    return stage

def local_artwork(name):
    """Allow private per-user PNG overrides without bundling vendor images."""
    base=Path(os.environ.get("XDG_DATA_HOME") or Path.home()/".local/share")
    path=base/"pico-business-linux"/"artwork"/(name+".png")
    try:
        if base.is_absolute() and path.is_file() and path.stat().st_size<=4*1024*1024:
            return Gdk.Texture.new_from_filename(str(path))
    except (OSError, GLib.Error):
        pass
    return None

def set_units(pics,model):
    family=model.family
    svgs={"neo3":("neo","left","control"),
          "pico4pro":("pico4pro","phoenix_l","phoenix_r"),
          "pico4ultra":("pico4ultra","ultra_l","ultra_r")}[family]
    for pic,index in pics:
        name=svgs[index]
        custom=local_artwork(name)
        if custom:pic.set_paintable(custom)
        else:pic.set_filename(str(ASSETS/(name+".svg")))
        pic.set_alternative_text(model.name if not index else ("L" if index==1 else "R"))

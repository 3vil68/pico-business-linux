# SPDX-License-Identifier: AGPL-3.0-or-later
"""Only local distribution icons. No external artwork is loaded from the network."""
from pathlib import Path
import re

ALIASES={"arch":"archlinux","opensuse-tumbleweed":"opensuse","opensuse-leap":"opensuse",
         "linuxmint":"mint","pop":"pop-os","elementary":"elementaryos"}
def logo_names(info):
    ident=info["id"].lower()
    keys=[info["logo"],ident,ALIASES.get(ident,"")]
    names=[]
    for val in keys:
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,80}",val):continue
        for key in (val,"distributor-logo-"+val,val+"-logo"):
            if key not in names:names.append(key)
    return names

def system_icon(info):
    for name in logo_names(info):
        for folder in ("/usr/share/icons","/usr/share/pixmaps","/usr/share/icons/hicolor/scalable/apps",
                       "/usr/share/icons/hicolor/128x128/apps","/usr/share/icons/hicolor/256x256/apps"):
            for suffix in (".svg",".png"):
                path=Path(folder)/(name+suffix)
                if path.is_file():return path
    return None

def short_name(info):
    name=info["name"].split(" (")[0].strip()
    if name.startswith("Arch Linux"):return "Arch Linux"
    if len(name)>19:name=info["id"].capitalize()
    return name[:19] or "Linux"

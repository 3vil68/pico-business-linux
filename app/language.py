# SPDX-License-Identifier: AGPL-3.0-or-later
"""English source strings, German translation, no global locale mutation."""
import json
import os
from pathlib import Path
import re
from functools import lru_cache

LOCATION = Path.home()/".local/share/pico-connect-linux/language"
def system_language(env=None):
    e=os.environ if env is None else env
    names=(e.get("LANGUAGE","").split(":") +
           [e.get("LC_ALL") or e.get("LC_MESSAGES") or e.get("LANG") or "en"])
    for name in names:
        if not name:continue
        key=re.split("[_.@-]",name.lower(),maxsplit=1)[0]
        if key in ("de","en"):return key
    return "en"

def preference():
    value=os.getenv("PBS_LANGUAGE")
    if value is None:
        try:value=LOCATION.read_text().strip()
        except (OSError,ValueError):value="system"
    return value if value in ("de","en") else "system"

def save_choice(choice):
    if choice not in ("system","de","en"):raise ValueError(choice)
    LOCATION.parent.mkdir(exist_ok=True,parents=True)
    tmp=LOCATION.with_suffix(".tmp")
    tmp.write_text(choice+"\n")
    tmp.replace(LOCATION)

CHOICE=preference()
LANG=system_language() if CHOICE=="system" else CHOICE

@lru_cache(maxsize=1)
def _catalog():
    try:return json.loads(Path(__file__).with_name("de.json").read_text())
    except (OSError,ValueError):return {}

def tr(text):
    return _catalog().get(text,text) if LANG=="de" else text

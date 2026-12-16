# SPDX-License-Identifier: AGPL-3.0-or-later
"""Display models. Never select a driver, protocol or a render pose from this table."""
import re
from pathlib import Path
from typing import NamedTuple

class Model(NamedTuple):
    name: str
    family: str
    memory: str
    battery: str

MODELS={
    "pro":Model("PICO Neo3 Pro","neo3","6 GB · 256 GB","5300 mAh"),
    "eye":Model("PICO Neo3 Pro Eye","neo3","8 GB · 256 GB","5300 mAh"),
    "4e":Model("PICO 4 Enterprise","pico4pro","8 GB · 256 GB","5300 mAh"),
    "ultrae":Model("PICO 4 Ultra Enterprise","pico4ultra","12 GB · 256 GB","5700 mAh"),
}
ALIAS={"neo3pro":"pro","neo3proeye":"eye","neo3eye":"eye",
       "4e":"4e","4enterprise":"4e","4ultraenterprise":"ultrae","4ultrae":"ultrae"}

def identify(model):
    if not isinstance(model,str) or len(model)>80:return None
    key=re.sub(r"[ ._-]","",model.lower()).removeprefix("pico")
    return ALIAS.get(key)

CHOICE_FILE=Path.home()/".local/share/pico-connect-linux/display-model"
def selected():
    try:choice=CHOICE_FILE.read_text().strip()
    except (OSError,ValueError):return "auto"
    return choice if choice in MODELS else "auto"

def choose(value):
    if value not in MODELS and value!="auto":raise ValueError(value)
    CHOICE_FILE.parent.mkdir(exist_ok=True,parents=True)
    tmp=CHOICE_FILE.with_suffix(".tmp")
    tmp.write_text(value+"\n")
    tmp.replace(CHOICE_FILE)

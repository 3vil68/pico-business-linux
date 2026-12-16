# SPDX-License-Identifier: AGPL-3.0-or-later
"""Validated display and transport choices for PICO Business 1.2.10."""
from dataclasses import asdict, dataclass, fields
from language import tr
import json
import os
from pathlib import Path
import tempfile

@dataclass(frozen=True)
class Mode:
    title: str
    render: int
    encoded: int
    # Width and cut reported by the Windows application in command 2001.
    # The Android 1.2.10 decoder uses a separate native table for the texture.
    config_size: int
    cut: int
    mbps: int
    sharpness: int

MODES = {
    1: Mode(tr("Smooth"),1664,1120,1280,384,22,30),
    2: Mode(tr("Balanced"),1920,1280,1472,448,35,45),
    3: Mode(tr("Sharp"),2160,1440,1536,624,45,55),
    4: Mode("Ultra",2560,1696,1792,768,60,55),
}

@dataclass(frozen=True)
class Settings:
    quality: int = 3
    hz: int = 72
    bitrate: int = 45
    sharpness: int = 55
    codec: str = "h265"
    dual: bool = True
    buffered: bool = False
    haptics: bool = True
    volume: int = 100
    confirm: bool = True
    def __post_init__(self):
        if any(type(getattr(self,f.name)) is not f.type for f in fields(self)):
            raise ValueError(tr("Invalid profile format"))
        if (self.quality not in MODES or self.hz not in (72,90) or
            not 8<=self.bitrate<=100 or not 0<=self.sharpness<=100 or
            not 0<=self.volume<=100 or self.codec not in ('h265','h264')):
            raise ValueError(tr("Values outside the allowed range"))
    @property
    def mode(self):
        return MODES[self.quality]
    def env(self):
        return dict(PBS_CONFIRM=str(int(self.confirm)),PBS_RENDER_SIZE=str(self.mode.render), PBS_REFRESH=str(self.hz),
                    PBS_SHARPEN=str(self.sharpness), PBS_BUFFER=str(int(self.buffered)),
                    PBS_HAPTICS=str(int(self.haptics)), PBS_VOLUME=str(self.volume),
                    PBS_LEGACY_LAYOUT="alternate" if self.dual else "sbs")
    def save(self,path):
        atomic_text(path,json.dumps(asdict(self),ensure_ascii=False,indent=2)+"\n")
    @classmethod
    def load(cls,path):
        try:
            if path.stat().st_size>4096:
                raise ValueError(tr("Profile too large"))
            values=json.loads(path.read_text())
            # Only a complete pre-beta profile retains its original auto-resume setting.
            if isinstance(values,dict) and set(values)=={f.name for f in fields(cls)}-{"confirm"}:
                values["confirm"]=False
            return cls(**values)
        except (ValueError,TypeError,OSError,RecursionError):
            return cls()

def atomic_text(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w",dir=path.parent,encoding="utf-8",delete=False) as fp:
        tmp=Path(fp.name)
        try:
            fp.write(data)
            fp.flush()
            os.replace(tmp,path)
        finally:
            tmp.unlink(missing_ok=True)

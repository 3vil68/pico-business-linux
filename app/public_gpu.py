# SPDX-License-Identifier: AGPL-3.0-or-later
"""Choose an accessible AMD render device without a fixed PCI address."""
import os
from pathlib import Path
import re
from language import tr


def select_gpu(override=None, *, dri=Path("/dev/dri"), drm=Path("/sys/class/drm"),
               accessible=lambda node: node.is_char_device() and os.access(node, os.R_OK | os.W_OK)):
    def value(entry):
        try:
            return int(entry.read_text().strip(), 0)
        except (OSError, ValueError):
            return 0
    devices = []
    for path in sorted(dri.glob("renderD*")):
        if not re.fullmatch(r"renderD[0-9]+", path.name) or not accessible(path):
            continue
        card = drm / path.name / "device"
        if value(card / "vendor") == 0x1002:
            devices.append((value(card / "mem_info_vram_total"), value(card / "boot_vga"), path))
    if override:
        requested = Path(override).resolve()
        for _, _, path in devices:
            if path.resolve() == requested:
                return str(path)
        raise ValueError(tr("PBS_VAAPI must point to an accessible AMD render node under /dev/dri."))
    if not devices:
        raise ValueError(tr("No accessible AMD render node found. Check Mesa, VA-API and permissions in /dev/dri."))
    return str(max(devices, key=lambda entry: entry[:2])[2])


if __name__ == "__main__":
    try:
        print(select_gpu(os.environ.get("PBS_VAAPI")))
    except (ValueError, OSError, RuntimeError) as err:
        raise SystemExit(str(err))

# SPDX-License-Identifier: AGPL-3.0-or-later
"""Local PC facts. Call details() on a worker; no device opens, logs or network."""
import os
from pathlib import Path
import platform
import re
import shlex
import subprocess
from datetime import datetime, timezone
from language import tr


def _read(path, limit=4096):
    try:
        with Path(path).open(errors="replace") as f:
            return f.read(limit).strip()
    except OSError:
        return ""


def distro():
    try:
        info = platform.freedesktop_os_release()
    except (OSError, AttributeError, ValueError):
        info = {}
    return {"id": info.get("ID") or "linux",
            "name": info.get("PRETTY_NAME") or info.get("NAME") or "Linux",
            "logo": info.get("LOGO", ""), "like": info.get("ID_LIKE", "")}


def _pci_models():
    try:
        text = subprocess.check_output(
            ["/usr/bin/lspci", "-Dmm", "-d", "::03xx"], env={"LC_ALL": "C"},
            stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=.35,
            text=True, errors="replace")
        models = {}
        for line in text.splitlines():
            slot, _, vendor, name, *_ = shlex.split(line)
            if not name.startswith("Device "):
                short = re.search(r"\[([^]]+)\]", name)
                name = short[1] if short else name
                models[slot] = ("NVIDIA " if "NVIDIA" in vendor else "") + name
        return models
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def _gpus():
    try:
        cards = [p/"device" for p in Path("/sys/class/drm").iterdir()
                 if re.fullmatch(r"card\d+", p.name) and (p/"device").exists()]
    except OSError:
        cards = []
    cards.sort(key=lambda d: _read(d/"boot_vga") == "1", reverse=True)
    names = _read("/usr/share/libdrm/amdgpu.ids", 512*1024) if cards else ""
    pci = None
    for d in cards:
        driver = (d/"driver").resolve().name if (d/"driver").is_symlink() else ""
        model = ""
        if _read(d/"vendor") == "0x1002":
            chip = _read(d/"device").removeprefix("0x")
            rev = _read(d/"revision").removeprefix("0x")
            if re.fullmatch(r"[a-fA-F0-9]{6}", chip+rev):
                hit = re.search(rf"^{chip},\s*{rev},\s*(.+)", names, re.I | re.M)
                if hit:
                    model = hit[1].strip()
        if not model:
            if pci is None:
                pci = _pci_models()
            model = pci.get(d.resolve().name, "")
        if model or driver:
            yield " · ".join(filter(None, (model, driver)))
    if not cards:
        yield from _pci_models().values()


def _packages():
    # Arch and derivatives keep package versions in directory names.
    versions = {}
    try:
        for name in os.listdir("/var/lib/pacman/local"):
            m = re.fullmatch(r"(mesa|gtk4|vulkan-icd-loader)-(?:\d+:)?([\d.]+)-[\d.]+", name)
            if m:
                versions[m[1]] = m[2]
    except OSError:
        pass
    return versions


def _steam():
    home = os.getenv("HOME")
    if not home:
        return ""
    for folder in (".local/share/Steam", ".steam/root"):
        value = _read(Path(home)/folder/"steamapps/common/SteamVR/bin/version.txt", 64)
        if re.fullmatch(r"\d+\.\d+\.\d+", value):
            return value
        if re.fullmatch(r"1\d{9}", value):
            date = datetime.fromtimestamp(int(value), timezone.utc).date()
            return tr("Build from {date}").format(date=date.isoformat())
    return ""


def details():
    cpu = re.search(r"^(?:model name|Hardware|cpu model)\s*:\s*(.+)", _read("/proc/cpuinfo"), re.M)
    ram = re.search(r"MemTotal:\s*(\d+) kB", _read("/proc/meminfo"))
    desktop = os.getenv("XDG_CURRENT_DESKTOP", "").split(":")[0]
    session = os.getenv("XDG_SESSION_TYPE", "")
    if not re.fullmatch(r"[a-zA-Z0-9 ._+-]{1,32}", desktop):
        desktop = ""
    environment = " · ".join(filter(None, (desktop, {"wayland":"Wayland", "x11":"X11"}.get(session))))
    packages = _packages()
    memory = "—"
    if ram:
        whole, fraction = f"{int(ram[1])/1048576:.1f}".split(".")
        memory = tr("{whole}.{fraction} GiB").format(whole=whole, fraction=fraction)
    hardware = [(tr("CPU"), cpu[1].strip() if cpu else os.uname().machine),
                (tr("Logical CPUs"), str(os.cpu_count() or "—")),
                (tr("Memory"), memory)]
    try:
        graphics = list(_gpus())
    except (OSError, RuntimeError):
        graphics = []
    hardware.extend((tr("Graphics") + (f" {i+1}" if i else ""), name)
                    for i, name in enumerate(graphics or ["—"]))
    system = [(tr("Distribution"), distro()["name"]), (tr("Kernel"), os.uname().release),
              (tr("Session"), environment), ("Mesa", packages.get("mesa")),
              (tr("Vulkan loader"), packages.get("vulkan-icd-loader")),
              ("GTK", packages.get("gtk4")), ("SteamVR", _steam())]
    return [(tr("System"), [(k, v) for k, v in system if v]), (tr("Hardware"), hardware)]

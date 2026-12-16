#!/usr/bin/python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Install an independent copy for the current user without opening Steam or the network."""
from pathlib import Path
import argparse
import filecmp
import fcntl
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
NAME = "pico-business-linux"
APP_ID = "io.github._3vil68.LinuxVR"
HOME = Path.home()
PREFIX = HOME / ".local"
DATA = Path(os.environ.get("XDG_DATA_HOME") or PREFIX / "share")
TARGET = PREFIX / "lib" / NAME
COMMAND = PREFIX / "bin" / NAME
MENU = DATA / "applications" / (APP_ID + ".desktop")
ICON = DATA / "icons/hicolor/scalable/apps" / (APP_ID + ".svg")
STAMP = ".linux-vr-install"
DRIVER = "driver_pico_linux.so"
BINARIES = ("pbs-wlan", DRIVER, "pbs-screen", "pbs-pointer", "pbs-desktop-overlay")
MENU_MARK = "X-LinuxVR-Managed=true"


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def prerequisites():
    try:
        import gi, cairo
        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk, GLibUnix
        require((Gtk.get_major_version(), Gtk.get_minor_version()) >= (4, 8),
                "GTK 4.8 or newer is required.")
    except (ImportError, ValueError) as error:
        raise SystemExit("Install PyGObject, Cairo and GTK 4.8+. See BUILD.md. " + str(error))
    print("GTK and Python bindings found.")


def desktop_file():
    return "\n".join((
        "[Desktop Entry]", "Type=Application", "Name=Linux VR",
        "Comment=Connect PICO Business Streaming to SteamVR over Wi-Fi",
        f'Exec="{COMMAND}"', f"Icon={APP_ID}", "Terminal=false",
        "Categories=Game;", "Keywords=PICO;Business;Neo3;SteamVR;Wi-Fi;",
        "StartupNotify=true", MENU_MARK, ""
    ))


def validate_paths():
    require(DATA.is_absolute() and HOME.is_absolute(), "Use absolute home and data directories.")
    require(not any(ord(c) < 32 or c in '%"\\`$' for c in str(COMMAND)),
            "The home path contains a character unsupported in desktop entries.")
    if os.path.lexists(TARGET):
        stamp = TARGET / STAMP
        require(not TARGET.is_symlink() and stamp.is_file() and not stamp.is_symlink()
                and stamp.read_text().strip() == APP_ID, f"Unmanaged installation at {TARGET}.")
    for path, dest in ((COMMAND, TARGET / NAME), (ICON, TARGET / "pico-wlan.svg")):
        if os.path.lexists(path):
            require(path.is_symlink() and path.readlink() == dest, f"Unmanaged file at {path}.")
    if os.path.lexists(MENU):
        require(not MENU.is_symlink() and MENU.is_file() and MENU_MARK in MENU.read_text().splitlines(),
                f"Unmanaged desktop entry at {MENU}.")
    for proc in Path("/proc").glob("[0-9]*/cwd"):
        try:
            if proc.readlink() == TARGET:
                raise SystemExit("Close Linux VR before changing the installation.")
        except OSError:
            pass


def populate(stage):
    # Copy only distribution files. Never pick up credentials, captures or project caches.
    (stage / "bin").mkdir()
    (stage / "ui").mkdir()
    (stage / "LICENSES").mkdir()
    for name in BINARIES:
        source = APP / "bin" / name
        require(source.is_file() and os.access(source, os.X_OK), f"Missing {name}. Run make install.")
        shutil.copy2(source, stage / "bin" / name)
    for name in ("BUILD.md", "GUIDE.md", "LICENSE", "NOTICE", "TESTING.md"):
        shutil.copy2(ROOT / name, stage / name)
    for source in (ROOT / "LICENSES").glob("*.txt"):
        shutil.copy2(source, stage / "LICENSES" / source.name)
    for source in (APP / "ui").glob("*.svg"):
        shutil.copy2(source, stage / "ui" / source.name)
    for name in (NAME, "style.css", "pico-wlan.svg", "de.json"):
        shutil.copy2(APP / name, stage / name)
    for source in APP.glob("*.py"):
        compile(source.read_bytes(), str(source), "exec")
        shutil.copy2(source, stage / source.name)
    (stage / STAMP).write_text(APP_ID + "\n")


def install():
    prerequisites()
    for dest in (TARGET, COMMAND, MENU, ICON):
        dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".linux-vr-", dir=TARGET.parent) as temp:
        stage, backup = Path(temp) / "new", Path(temp) / "old"
        stage.mkdir()
        populate(stage)
        if TARGET.exists():
            TARGET.rename(backup)
        created = []
        try:
            stage.rename(TARGET)
            for path, dest in ((COMMAND, TARGET / NAME), (ICON, TARGET / "pico-wlan.svg")):
                if not path.is_symlink():
                    path.symlink_to(dest)
                    created.append(path)
            with tempfile.TemporaryDirectory(dir=MENU.parent) as d:
                item = Path(d) / MENU.name
                item.write_text(desktop_file())
                item.chmod(0o644)
                item.replace(MENU)
        except BaseException:
            for path in created:
                path.unlink(missing_ok=True)
            if TARGET.exists():
                TARGET.rename(stage)
            if backup.exists():
                backup.rename(TARGET)
            raise
    print(f"Installed Linux VR in {TARGET}")
    print(f"Open Linux VR in your app menu or run {COMMAND}")


def unregister():
    paths = HOME / ".config/openvr/openvrpaths.vrpath"
    driver = PREFIX / "share/pico-connect-linux/driver"
    if not paths.is_file() or str(driver) not in (json.loads(paths.read_text()).get("external_drivers") or []):
        return
    so = driver / "bin/linux64" / DRIVER
    if so.is_file() and not filecmp.cmp(so, TARGET / "bin" / DRIVER, shallow=False):
        print("Another driver version is registered. Leaving it unchanged.")
        return
    for name in ("vrserver", "pbs-wlan"):
        require(subprocess.run(["pgrep", "-x", "-u", str(os.getuid()), name],
                               stdout=subprocess.DEVNULL).returncode == 1,
                "Close Linux VR and SteamVR before uninstalling.")
    subprocess.run([TARGET / "bin/pbs-wlan", "--unregister-steamvr"], check=True)


def uninstall():
    if TARGET.is_dir():
        unregister()
    for path in (MENU, ICON, COMMAND):
        path.unlink(missing_ok=True)
    if TARGET.is_dir():
        shutil.rmtree(TARGET)
    print("Linux VR removed. Headset settings and driver files were preserved.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "uninstall", "check"))
    args = parser.parse_args()
    if args.action == "check":
        prerequisites()
        return
    require(os.geteuid() != 0, "Run make as your regular user without sudo.")
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    lock = os.open(TARGET.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        validate_paths()
        if args.action == "install":
            install()
        else:
            uninstall()
    finally:
        os.close(lock)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"Linux VR installation failed: {error}")

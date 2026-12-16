#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Exercise the actual tray with a fake panel on a private, activation-free bus."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock

WATCHER = "org.kde.StatusNotifierWatcher"
ITEM = "org.kde.StatusNotifierItem"
MENU = "com.canonical.dbusmenu"
XML = f"""<node><interface name="{WATCHER}">
    <method name="RegisterStatusNotifierItem"><arg type="s" direction="in"/></method>
    <property name="IsStatusNotifierHostRegistered" type="b" access="read"/>
    <property name="RegisteredStatusNotifierItems" type="as" access="read"/>
    <property name="ProtocolVersion" type="i" access="read"/>
    <signal name="StatusNotifierHostRegistered"/>
    <signal name="StatusNotifierHostUnregistered"/>
</interface></node>"""


class TrayTest(unittest.TestCase):
    def test_tray(self):
        # Never inherit a session bus, display, home directory or service search path.
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            config = Path(tmp) / "bus.conf"
            config.write_text(f"""<busconfig><type>session</type><listen>unix:path={tmp}/bus</listen>
                <policy context="default"><allow user="*"/><allow own="*"/>
                <allow send_destination="*"/><allow receive_sender="*"/></policy></busconfig>""")
            child = subprocess.run([
                "dbus-run-session", "--config-file=" + str(config), "--", sys.executable, "-IB",
                "-c", "import runpy,sys; runpy.run_path(sys.argv[1])['TrayTest']().exercise()",
                str(Path(__file__).resolve()),
            ], env=dict(HOME=tmp, XDG_RUNTIME_DIR=tmp, PBS_LANGUAGE="en", PATH="/usr/bin"),
                text=True, capture_output=True, timeout=20)
            self.assertEqual(child.returncode, 0, child.stdout + child.stderr)

    def exercise(self):
        address = os.environ["DBUS_SESSION_BUS_ADDRESS"]
        self.assertEqual(address.split(",")[0], "unix:path=" + os.environ["HOME"] + "/bus")
        from gi.repository import Gio, GLib
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
        from tray import Tray

        flags = Gio.DBusConnectionFlags
        panel = Gio.DBusConnection.new_for_address_sync(
            address, flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION, None, None)
        registrations, availability = [], []
        host = True

        def register(bus, sender, path, interface, method, params, invocation):
            service, = params.unpack()
            registrations.append((sender, service) if service.startswith("/")
                                 else (service, "/StatusNotifierItem"))
            invocation.return_value(None)

        def prop(bus, sender, path, interface, name):
            return {"IsStatusNotifierHostRegistered": GLib.Variant("b", host),
                    "RegisteredStatusNotifierItems": GLib.Variant("as", []),
                    "ProtocolVersion": GLib.Variant("i", 0)}[name]

        def own(enable):
            method = "RequestName" if enable else "ReleaseName"
            params = GLib.Variant("(su)", (WATCHER, 0)) if enable else GLib.Variant("(s)", (WATCHER,))
            result = panel.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus",
                                     "org.freedesktop.DBus", method, params, None, 0, 1000, None)
            self.assertEqual(result.unpack(), (1,))

        def wait(predicate, what):
            context = GLib.MainContext.default()
            deadline = time.monotonic() + 3
            while not predicate():
                if time.monotonic() > deadline:
                    self.fail(f"Timeout waiting for {what}: {registrations=}, {availability=}")
                if not context.iteration(False):
                    time.sleep(.002)

        def call(path, interface, method, params=None):
            reply = []
            panel.call(registrations[-1][0], path, interface, method, params, None,
                       Gio.DBusCallFlags.NO_AUTO_START, 2000, None, lambda _, res: reply.append(res))
            wait(lambda: reply, method)
            return panel.call_finish(reply[0]).unpack()

        def layout():
            revision, root = call(menu, MENU, "GetLayout", GLib.Variant("(iias)", (0, -1, [])))
            return revision, {props["label"]: key for key, props, _ in root[2] if "label" in props}

        def property_value(name):
            return call(item, "org.freedesktop.DBus.Properties", "Get", GLib.Variant("(ss)", (ITEM, name)))[0]

        def click(label, callback):
            key = entries[label]
            event = GLib.Variant("(isvu)", (key, "clicked", GLib.Variant("i", 0), 0))
            call(menu, MENU, "Event", event)
            wait(lambda: callback.called, label)
            callback.assert_called_once_with()

        info = Gio.DBusNodeInfo.new_for_xml(XML)
        panel.register_object("/StatusNotifierWatcher", info.interfaces[0], register, prop, None)
        own(True)
        opened, wifi, quit_app = Mock(), Mock(), Mock()
        tray = Tray(opened, wifi, quit_app, availability.append)
        wait(lambda: registrations and tray.available and availability and availability[-1], "registration")
        item = registrations[-1][1]
        self.assertEqual(item, "/StatusNotifierItem")
        properties, = call(item, "org.freedesktop.DBus.Properties", "GetAll", GLib.Variant("(s)", (ITEM,)))
        self.assertEqual(len(properties["ToolTip"]), 4)
        # Avoid a theme lookup on hosts that prefer IconName to IconPixmap.
        pixels = properties["IconPixmap"]
        self.assertEqual(properties["AttentionIconPixmap"],pixels)
        self.assertEqual(properties["ToolTip"][1],pixels)
        self.assertEqual(properties["AttentionIconName"],properties["IconName"])
        self.assertEqual(properties["ToolTip"][0],properties["IconName"])
        if pixels:
            self.assertEqual(properties["IconName"],"")
            for width,height,argb in pixels:
                self.assertEqual(len(argb),width*height*4)
                self.assertIn(255,argb[::4])
                self.assertIn(0,argb[::4])
        else:
            tray.pixmap = [(1,1,bytes([255,15,175,245]))]
            self.assertEqual(property_value("IconName"),"")
        tray.pixmap = []
        fallback = Path(property_value("IconName"))
        self.assertTrue(fallback.is_absolute() and fallback.is_file())
        self.assertEqual(fallback.name,"pico-wlan.svg")
        tray.pixmap = pixels
        menu = properties["Menu"]
        call(item, ITEM, "Activate", GLib.Variant("(ii)", (12, 14)))
        wait(lambda: opened.called, "Activate")
        opened.assert_called_once_with()
        opened.reset_mock()
        revision, entries = layout()
        click("Open Linux VR", opened)
        click("Start Wi-Fi", wifi)
        wifi.reset_mock()
        layouts = []
        subscription = panel.signal_subscribe(
            registrations[-1][0], MENU, "LayoutUpdated", menu, None, Gio.DBusSignalFlags.NONE,
            lambda bus, sender, path, interface, signal, params: layouts.append(params.unpack()))
        tray.update(True, False, True)
        self.assertEqual(property_value("Status"), "NeedsAttention")
        self.assertIn("Connection request", property_value("ToolTip"))
        tray.update(True, True, False)
        self.assertEqual(property_value("Status"), "Active")
        self.assertIn("Streaming", property_value("ToolTip"))
        updated, entries = layout()
        self.assertNotEqual(updated, revision)
        wait(lambda: (updated, 0) in layouts, "LayoutUpdated")
        panel.signal_unsubscribe(subscription)
        self.assertNotIn("Start Wi-Fi", entries)
        click("Stop Wi-Fi", wifi)
        click("Quit", quit_app)

        host = False
        panel.emit_signal(None, "/StatusNotifierWatcher", WATCHER, "StatusNotifierHostUnregistered", None)
        wait(lambda: not tray.available and not availability[-1], "panel exit")
        host = True
        panel.emit_signal(None, "/StatusNotifierWatcher", WATCHER, "StatusNotifierHostRegistered", None)
        wait(lambda: tray.available and availability[-1], "panel return")
        own(False)
        wait(lambda: not tray.available and not availability[-1], "watcher exit")
        count = len(registrations)
        own(True)
        wait(lambda: len(registrations) > count and tray.available, "re-registration")
        tray.close()
        self.assertFalse(tray.available)
        for path, interface, method, params in (
            (item, ITEM, "Activate", GLib.Variant("(ii)", (0, 0))),
            (menu, MENU, "GetLayout", GLib.Variant("(iias)", (0, -1, []))),
        ):
            with self.assertRaises(GLib.Error) as caught:
                call(path, interface, method, params)
            self.assertRegex(str(caught.exception), "UnknownMethod|UnknownObject|ServiceUnknown|NameHasNoOwner")
        panel.close_sync(None)


if __name__ == "__main__":
    unittest.main()

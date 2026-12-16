# SPDX-License-Identifier: AGPL-3.0-or-later
"""StatusNotifierItem and a small D-Bus menu on GTK's GLib main loop."""
import os
from pathlib import Path
import gi
from gi.repository import Gio, GLib
from language import tr

WATCHER = "org.kde.StatusNotifierWatcher"
WATCH_PATH = "/StatusNotifierWatcher"
ITEM = "org.kde.StatusNotifierItem"
ITEM_PATH = "/StatusNotifierItem"
MENU = "com.canonical.dbusmenu"
MENU_PATH = "/MenuBar"
ICON_PATH = str(Path(__file__).resolve().with_name("pico-wlan.svg"))
PROPS = "org.freedesktop.DBus.Properties"
V = GLib.Variant

# Keep the interface definitions and the property getters in one place.
ITEM_TYPES = dict(Category="s", Id="s", Title="s", Status="s", WindowId="u", IconName="s",
                  IconPixmap="a(iiay)", IconThemePath="s", OverlayIconName="s", OverlayIconPixmap="a(iiay)",
                  AttentionIconName="s", AttentionIconPixmap="a(iiay)", AttentionMovieName="s",
                  ToolTip="(sa(iiay)ss)", ItemIsMenu="b", Menu="o")
MENU_TYPES = dict(Version="u", TextDirection="s", Status="s", IconThemePath="as")


def interface(name, properties, methods, signals):
    xml = [f'<node><interface name="{name}">']
    for key, kind in properties.items():
        xml.append(f'<property name="{key}" type="{kind}" access="read"/>')
    for key, (inputs, outputs) in methods.items():
        xml.append(f'<method name="{key}">')
        for direction, args in (("in",inputs), ("out",outputs)):
            xml.extend(f'<arg type="{kind}" direction="{direction}"/>' for kind in args)
        xml.append('</method>')
    for key, args in signals.items():
        xml.append(f'<signal name="{key}">')
        xml.extend(f'<arg type="{kind}"/>' for kind in args)
        xml.append('</signal>')
    xml.append('</interface></node>')
    return Gio.DBusNodeInfo.new_for_xml(''.join(xml)).interfaces[0]


ITEM_INFO = interface(ITEM, ITEM_TYPES, {
    "Activate": ("ii",()), "SecondaryActivate": ("ii",()), "ContextMenu": ("ii",()), "Scroll": ("is",())
}, {"NewTitle": (), "NewIcon": (), "NewAttentionIcon": (), "NewToolTip": (), "NewStatus": "s"})
MENU_INFO = interface(MENU, MENU_TYPES, {
    "GetLayout": (("i","i","as"),("u","(ia{sv}av)")),
    "GetGroupProperties": (("ai","as"),("a(ia{sv})",)),
    "GetProperty": ("is","v"),
    "Event": ("isvu",()), "EventGroup": (("a(isvu)",),("ai",)),
    "AboutToShow": ("i","b"), "AboutToShowGroup": (("ai",),("ai","ai"))
}, {"LayoutUpdated": "ui", "ItemsPropertiesUpdated": ("a(ia{sv})","a(ias)"),
    "ItemActivationRequested": "iu"})


def icon_pixmap():
    # The wire format is network-order ARGB. Some hosts ignore icon theme names.
    try:
        gi.require_version("GdkPixbuf","2.0")
        from gi.repository import GdkPixbuf
        icon = GdkPixbuf.Pixbuf.new_from_file_at_scale(ICON_PATH,32,32,True)
        pixels = icon.get_pixels()
        if icon.get_n_channels() == 4 and icon.get_rowstride() == 4*icon.get_width():
            argb = bytearray(len(pixels))
            for i in range(4):
                argb[i::4] = pixels[(i-1)%4::4]
            return [(icon.get_width(),icon.get_height(),bytes(argb))]
    except (GLib.Error, ImportError, ValueError):
        pass
    return []


class Tray:
    def __init__(self, on_open, on_wifi, on_quit, on_available):
        self.actions = {1:on_open, 2:on_wifi, 4:on_quit}
        self.on_available = on_available
        self.available = self.closed = False
        self.bus = self.owner = self.watch = None
        self.subscriptions = []
        self.objects = []
        self.closed_handler = None
        self.epoch = self.probe = 0
        self.revision = 0
        self.state = None
        self.pixmap = icon_pixmap()
        self.update(False,False,False)
        # Use a private connection. Closing it removes the icon without disconnecting GTK.
        address = os.environ.get("DBUS_SESSION_BUS_ADDRESS")
        if not address:
            return
        flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
        try:
            Gio.DBusConnection.new_for_address(address,flags,None,None,self._connected)
        except GLib.Error:
            self._availability(False)

    def _connected(self, _source, result):
        try:
            bus = Gio.DBusConnection.new_for_address_finish(result)
            bus.set_exit_on_close(False)
            if self.closed:
                bus.close(None,None)
                return
            self.bus = bus
            self.closed_handler = bus.connect("closed",lambda *_: self._availability(False))
            for path, info in ((ITEM_PATH,ITEM_INFO),(MENU_PATH,MENU_INFO)):
                self.objects.append(bus.register_object(path,info,self._call,self._get,None))
            self.watch = Gio.bus_watch_name_on_connection(bus,WATCHER,Gio.BusNameWatcherFlags.NONE,
                                                          self._appeared,self._vanished)
        except GLib.Error:
            self._availability(False)

    def _availability(self, ready):
        if not self.closed and self.available != ready:
            self.available = ready
            self.on_available(ready)

    def _vanished(self, *_):
        self.epoch += 1
        self.owner = None
        for sub in self.subscriptions:
            self.bus.signal_unsubscribe(sub)
        self.subscriptions.clear()
        self._availability(False)

    def _appeared(self, bus, _name, owner):
        if self.closed:
            return
        self._vanished()
        self.owner = owner
        epoch = self.epoch
        def registered(conn, result):
            try:
                conn.call_finish(result)
            except GLib.Error:
                return
            if self.closed or self.epoch != epoch:
                return
            for iface, signal in ((WATCHER,"StatusNotifierHostRegistered"),
                                  (WATCHER,"StatusNotifierHostUnregistered"),(PROPS,"PropertiesChanged")):
                self.subscriptions.append(bus.signal_subscribe(owner,iface,signal,WATCH_PATH,None,
                    Gio.DBusSignalFlags.NONE,self._check_host))
            self._check_host()
        bus.call(owner,WATCH_PATH,WATCHER,"RegisterStatusNotifierItem",V("(s)",(ITEM_PATH,)),
                 None,Gio.DBusCallFlags.NONE,2500,None,registered)

    def _check_host(self, *_):
        if self.closed or not self.owner:
            return
        self.probe += 1
        token = self.epoch,self.probe
        def checked(conn, result):
            try:
                ready = conn.call_finish(result).unpack()[0] is True
            except GLib.Error:
                ready = False
            if token == (self.epoch,self.probe):
                self._availability(ready)
        self.bus.call(self.owner,WATCH_PATH,PROPS,"Get",V("(ss)",(WATCHER,"IsStatusNotifierHostRegistered")),
                      GLib.VariantType.new("(v)"),Gio.DBusCallFlags.NONE,2000,None,checked)

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.available = False
        if self.watch:
            Gio.bus_unwatch_name(self.watch)
        self._vanished()
        if self.bus:
            if self.closed_handler:
                self.bus.disconnect(self.closed_handler)
            for obj in self.objects:
                self.bus.unregister_object(obj)
            if not self.bus.is_closed():
                self.bus.close(None,None)
            self.bus = None

    def update(self, wifi, streaming, pending):
        state = (bool(wifi), bool(streaming), bool(pending))
        if self.state == state:
            return
        self.state = state
        self.revision += 1
        self.status = "NeedsAttention" if pending else "Active"
        self.tip = (tr("Connection request") if pending else tr("Streaming") if streaming else
                    tr("Wi-Fi active") if wifi else tr("Wi-Fi off"))
        self.menu = {
            0: {"children-display":V("s","submenu")},
            1: {"label":V("s",tr("Open Linux VR"))},
            2: {"label":V("s",tr("Stop Wi-Fi") if wifi else tr("Start Wi-Fi"))},
            3: {"type":V("s","separator")},
            4: {"label":V("s",tr("Quit"))}
        }
        if self.bus and not self.closed and not self.bus.is_closed():
            self.bus.emit_signal(None,ITEM_PATH,ITEM,"NewToolTip",None)
            self.bus.emit_signal(None,ITEM_PATH,ITEM,"NewStatus",V("(s)",(self.status,)))
            self.bus.emit_signal(None,MENU_PATH,MENU,"LayoutUpdated",V("(ui)",(self.revision,0)))

    def _get(self, _bus, _sender, _path, iface, key):
        if iface == MENU:
            data = dict(Version=3,TextDirection="ltr",Status="normal",IconThemePath=[])
            return V(MENU_TYPES[key],data[key])
        # Quickshell prioritizes any nonempty theme name over the supplied
        # pixels, even if its theme cache has no entry for the application.
        icon_name = "" if self.pixmap else ICON_PATH
        data = dict(Category="ApplicationStatus", Id="pico-business-linux", Title="Linux VR",
                    Status=self.status, WindowId=0, IconName=icon_name, IconPixmap=self.pixmap,
                    IconThemePath="", OverlayIconName="", OverlayIconPixmap=[],
                    AttentionIconName=icon_name, AttentionIconPixmap=self.pixmap, AttentionMovieName="",
                    ToolTip=(icon_name,self.pixmap,"Linux VR",self.tip), ItemIsMenu=False, Menu=MENU_PATH)
        return V(ITEM_TYPES[key],data[key])

    def _dispatch(self, index):
        if not self.closed:
            self.actions[index]()
        return False

    def _call(self, _bus, _sender, _path, iface, method, params, invocation):
        args = params.unpack()
        answer = None
        clicks = []
        if iface == ITEM:
            if method in ("Activate","SecondaryActivate","ContextMenu"):
                clicks.append(1)
        elif method in ("GetLayout","GetGroupProperties"):
            names = args[-1]
            def properties(i):
                return {k:v for k,v in self.menu[i].items() if not names or k in names}
            if method=="GetLayout":
                root, depth, _ = args
                if root in self.menu:
                    children = [V("(ia{sv}av)",(i,properties(i),[])) for i in self.menu
                                if i and root==0 and depth!=0]
                    answer = V("(u(ia{sv}av))",(self.revision,(root,properties(root),children)))
            else:
                items = [(i,properties(i)) for i in args[0] or self.menu if i in self.menu]
                answer = V("(a(ia{sv}))",(items,))
        elif method == "GetProperty":
            prop = self.menu.get(args[0],{}).get(args[1])
            if prop is not None:
                answer = V("(v)",(prop,))
        elif method in ("Event","EventGroup"):
            events = args[0] if method=="EventGroup" else [args]
            clicks = [i for i,event,*_ in events if event=="clicked" and i in self.actions]
            if method=="EventGroup":
                answer = V("(ai)",([e[0] for e in events if e[0] not in self.menu],))
        elif method == "AboutToShow":
            answer = V("(b)",(False,))
        elif method == "AboutToShowGroup":
            answer = V("(aiai)",([],[i for i in args[0] if i not in self.menu]))
        if answer is None and method in ("GetLayout","GetProperty"):
            invocation.return_dbus_error("com.canonical.dbusmenu.Error.InvalidMenuItem","Unknown menu entry")
            return
        invocation.return_value(answer)
        for index in clicks:
            GLib.idle_add(self._dispatch,index)

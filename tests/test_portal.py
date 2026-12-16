#!/usr/bin/python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Exercise the actual PC dialog, screen selection and broker using only Python fakes."""
import io
from pathlib import Path
import signal
import sys
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"app"))
# Never import real GTK, GStreamer or D-Bus, even on a logged-in desktop.
gi = Mock()
gi.repository.GLib.Variant = lambda kind, value: Mock(unpack=lambda: value)
gi.repository.GLib.Error = OSError
gi.repository.GLib.configure_mock(IO_IN=1, IO_OUT=4, IO_ERR=8, IO_HUP=16)
with patch.dict(sys.modules, {"gi": gi, "gi.repository": gi.repository, "view": Mock()}):
    import desktop_bridge as bridge
    import desktop_view as view
    import portal_capture as portal


class PortalTests(unittest.TestCase):
    def setUp(self):
        self.launch = patch.object(bridge.sp, "Popen", side_effect=AssertionError("unexpected process")).start()
        self.addCleanup(patch.stopall)

    def test_only_a_current_pc_click_can_request_sharing(self):
        actions = []
        def button(text, callback, style=None):
            if style == "main":
                actions.append(callback)
            return Mock()
        patch.object(view, "button", button).start()
        desktop = view.Desktop(Mock(streaming=False, started=1))
        desktop.start_viewer = Mock()
        probe = patch.object(bridge, "portal_available", return_value=True).start()
        # Run the availability check and UI callback synchronously.
        patch.object(view, "threading", Mock(Thread=lambda target, **kw: Mock(start=target))).start()
        patch.object(view, "GLib", Mock(idle_add=lambda fn, value: fn(value))).start()
        desktop.portal_dialog(Mock(), Mock())
        probe.assert_not_called()
        desktop.app.streaming = True
        desktop.app.proc.poll.return_value = None
        desktop.portal_dialog(Mock(), Mock())
        click, = actions
        desktop.start_viewer.assert_not_called()
        desktop.generation += 1  # A disconnect invalidates the first dialog.
        click()
        desktop.start_viewer.assert_not_called()
        desktop.portal_dialog(Mock(), Mock())
        actions[-1]()
        desktop.start_viewer.assert_called_once_with(["--portal"])

    def test_probe_does_not_activate_or_request_a_session(self):
        bus = Mock()
        bus.call_sync.return_value.unpack.return_value = (1,)
        self.assertTrue(portal.available(bus))
        self.assertEqual([c.args[3] for c in bus.call_sync.call_args_list], ["NameHasOwner", "Get"])
        for c in bus.call_sync.call_args_list:
            self.assertEqual(c.args[6], portal.NO_START)
        self.assertEqual(portal.main([]), 2)

    def test_one_monitor_no_restore_and_no_remote_before_consent(self):
        bus = Mock()
        bus.get_unique_name.return_value = ":1.5"
        bus.call_sync.return_value.unpack.return_value = (3,)
        capture = portal.Capture(bus)
        session = portal.OBJECT + "/session/1_5/"
        def answer(method, signature, args, options):
            if method == "CreateSession":
                return {"session_handle": session + options["session_handle_token"].unpack()}
            if method == "SelectSources":
                self.assertEqual({k:v.unpack() for k,v in options.items()},
                                 {"types":1, "multiple":False, "cursor_mode":2})
                return {}
            self.assertEqual(method, "Start")
            raise PermissionError()
        capture.ask = answer
        with patch.object(portal, "os"), self.assertRaises(PermissionError):
            capture.run()
        bus.call_with_unix_fd_list_sync.assert_not_called()
        self.assertEqual(bus.call_sync.call_args.args[1:4], (capture.session, portal.SESSION, "Close"))

    def test_unanswered_prompt_times_out_and_closes_the_request(self):
        bus = Mock()
        bus.get_unique_name.return_value = ":1.5"
        capture = portal.Capture(bus)
        # Return the request handle but withhold its Response signal.
        bus.call_sync.side_effect = lambda *_: portal.V("(o)", (capture.request,))
        timer = patch.object(portal.GLib, "timeout_add_seconds").start()
        capture.loop = Mock()
        capture.loop.run.side_effect = lambda: timer.call_args.args[1]()
        with patch.object(portal, "os"):
            self.assertEqual(capture.run(), 2)
        self.assertEqual(timer.call_args.args[0], 120)
        self.assertEqual([x.args[3] for x in bus.call_sync.call_args_list], ["CreateSession", "Close"])
        bus.call_with_unix_fd_list_sync.assert_not_called()

    def test_partial_frame_survives_pause(self):
        bus = Mock()
        bus.get_unique_name.return_value = ":1.5"
        capture = portal.Capture(bus)
        capture.pipeline = Mock()
        capture.pending = memoryview(b"abcdefgh")
        with patch.object(portal, "os") as system:
            system.write.side_effect = [3, BlockingIOError(), 5]
            self.assertTrue(capture.write(None, 0))
            capture.pause(True)
            capture.pump()
            self.assertEqual(bytes(capture.pending), b"defgh")
            capture.pause(False)
            self.assertFalse(capture.write(None, 0))
            self.assertIsNone(capture.pending)

    def test_portal_excludes_pointer_zoom_and_standby(self):
        for opts in ({"standby": True}, {"pc_mouse": True}):
            self.assertEqual(bridge.run(None, 1920, 1080, portal=True, **opts), 6)
        self.launch.assert_not_called()
        overlay = Mock(stdin=io.BytesIO(), stdout=Mock())
        capture = Mock(stdin=io.BytesIO(), stdout=None)
        overlay.poll.return_value = capture.poll.return_value = None
        overlay.stdout.fileno.return_value = -2
        self.launch.side_effect = [overlay, capture]
        patch.object(bridge, "runtime", return_value="test").start()
        for method in ("start", "zoom", "event"):
            patch.object(bridge.Pointer, method, side_effect=AssertionError(method)).start()

        # Drive the broker with fake pipes, including VR input and a tab switch.
        control = -1
        events = iter([(overlay.stdout, b"READY\nFRAME\nVISIBLE 1\nLIVE\nD 1 2 3\n"),
                       (control, b"hold\n"), (overlay.stdout, b"VISIBLE 0\n"),
                       (overlay.stdout, b"VISIBLE 1\nLIVE\n"), (control, b"")])
        def ready(*_):
            channel, data = next(events)
            read.return_value = data
            return [channel], [], []
        read = patch.object(bridge.os, "read").start()
        patch.object(bridge.select, "select", side_effect=ready).start()
        with patch.object(sys, "stdout", io.StringIO()) as status:
            self.assertEqual(bridge.run(None, 1920, 1080, control, portal=True), 0)
        self.assertEqual(self.launch.call_args.args[0][-2:], [bridge.PORTAL, "--approved"])
        self.assertEqual(status.getvalue().split(), ["PICK", "OPEN", "PAUSED", "OPEN"])
        self.assertEqual(capture.send_signal.call_args_list,
                         [call(signal.SIGUSR2), call(signal.SIGUSR1), call(signal.SIGUSR2)])
        capture.terminate.assert_called_once()
        overlay.terminate.assert_called_once()


if __name__ == "__main__":
    unittest.main()

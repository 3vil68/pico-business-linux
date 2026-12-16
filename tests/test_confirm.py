#!/usr/bin/python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""PC confirmation tests with a simulated headset, process, clock and UI. No sockets or GTK."""
import ast
from dataclasses import asdict
import io
import json
import os
from pathlib import Path
import re
import sys
import time
import unittest
from unittest.mock import Mock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]/"app"
sys.path.insert(0, str(ROOT))
with patch("socket.gethostname", return_value="Test"):
    import business1 as api


def control_methods():
    # Import just the real event and reply handlers without starting GTK or loading a driver.
    tree = ast.parse((ROOT / "launcher.py").read_text())
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Control")
    cls.bases = []
    cls.body = [node for node in cls.body if isinstance(node, ast.FunctionDef)
                and node.name in ("prepare", "event", "answer")]
    scope = dict(re=re, time=time, DATA=MagicMock(), tr=lambda s:s)
    exec(compile(ast.Module([cls], type_ignores=[]), "launcher.py", "exec"), scope)
    return scope["Control"]


Control = control_methods()


class ConfirmTest(unittest.TestCase):
    def setUp(self):
        def fake(target, field, **kw):
            wrapper = patch.object(target, field, **kw)
            self.addCleanup(wrapper.stop)
            return wrapper.start()

        self.clock = fake(api, "CLOCK", return_value=100.)
        self.report = fake(api, "report")
        fake(api, "identifier", return_value="123456")
        fake(api, "local_net", return_value=("192.0.2.1", None))
        self.udp = fake(api.socket, "socket").return_value
        self.listen = fake(api.socket, "create_server", side_effect=AssertionError("real listener"))
        self.spawn = fake(api.sp, "Popen")
        self.spawn.return_value.poll.return_value = None
        fake(api.threading, "Thread")
        with patch.dict(os.environ, api.Settings(confirm=True).env(), clear=True):
            self.host = api.Wireless("192.0.2.2", 45000, "h265")
        self.assertTrue(self.host.confirm)
        self.app = Control()
        self.app.prepare()
        self.app.revision = 8
        self.app.settings = api.Settings(confirm=True)
        self.app.history = []
        self.app.recent = []
        self.app.win = Mock()
        self.app.home = Mock()
        self.app.desktop = Mock()
        self.app.render = Mock()
        self.app.fail = Mock()
        self.app.proc = Mock(stdin=io.StringIO())
        self.app.proc.poll.return_value = None

    def request(self, cmd=3002, peer=None, version="1.2.10"):
        msg = dict(cmdType=cmd, cmdObject=dict(app_version=version, connection_mode=1))
        self.host.receive(b"\x8b\x2a"+json.dumps(msg).encode(), (peer or self.host.peer, 1111))
        return self.host.pending_token

    def test_only_selected_peer_can_prompt_and_repeats_keep_deadline(self):
        self.assertIsNone(self.request(peer="192.0.2.3"))
        self.assertIsNone(self.request(version="2.2.0"))
        self.assertIsNone(self.request(3001))
        token = self.request()
        self.assertRegex(token, r"^[a-f0-9]{24}$")
        expires = self.host.expires
        self.clock.return_value += 20
        self.assertEqual(self.request(), token)
        self.assertEqual(self.host.expires, expires)
        self.assertEqual(sum(call.args[0]=="CONFIRM" for call in self.report.call_args_list), 1)
        self.udp.sendto.assert_not_called()
        self.spawn.assert_not_called()

    def test_allow_once_and_negotiate_only_after_engine_ready(self):
        token = self.request()
        for raw in (b"allow ", b"allow stale", b"deny stale", b"allow \xff"):
            self.host.update_live(raw)
        self.spawn.assert_not_called()
        self.assertEqual(self.host.pending_token, token)
        self.app.event(8, "PBS1 CONFIRM "+token)
        self.assertEqual(self.app.pending_request, token)
        self.app.answer(True)
        self.app.answer(True)
        command = self.app.proc.stdin.getvalue().encode()
        self.assertEqual(command, b"allow "+token.encode()+b"\n")
        self.host.control = 123
        with patch.object(api.select, "select", return_value=([123], [], [])), \
                patch.object(api.os, "read", side_effect=[command[:9], command[9:], command]):
            self.host.poll_input()
            self.spawn.assert_not_called()
            self.host.poll_input()
            self.host.poll_input()
        self.assertIsNone(self.host.pending_token)
        self.assertIsNone(self.request())
        self.spawn.assert_called_once()
        self.udp.sendto.assert_not_called()
        self.host.queue.put((self.host.engine, "PBS_LEGACY READY"))
        with patch("builtins.print"):
            self.host.events()
        self.udp.sendto.assert_any_call(self.host.response, (self.host.peer, api.VR_PORT))
        self.assertNotIn(token, repr(self.app.history)+repr(self.app.recent))
        self.assertNotIn(token, repr(self.spawn.call_args))
        self.assertEqual(self.spawn.call_args.kwargs["env"]["PBS_CONFIRM"], "1")

    def test_denial_cooldown_and_stale_answers(self):
        old = self.request()
        self.app.event(8,"PBS1 CONFIRM "+old)
        self.app.answer(False)
        cmd = self.app.proc.stdin.getvalue().strip()
        self.assertEqual(cmd, "deny "+old)
        self.host.update_live(cmd.encode())
        self.assertIsNone(self.request())
        self.clock.return_value += 11
        new = self.request()
        self.assertIsNotNone(new)
        self.assertNotEqual(new, old)
        self.host.update_live(("allow "+old).encode())
        self.assertEqual(self.host.pending_token, new)
        self.spawn.assert_not_called()

    def test_timeout_and_expired_answer_do_not_start(self):
        token = self.request()
        self.clock.return_value = self.host.expires
        self.host.update_live(("allow "+token).encode())
        self.assertIsNone(self.host.pending_token)
        self.clock.return_value += 11
        token = self.request()
        self.assertIsNotNone(token)
        self.clock.return_value = self.host.expires
        self.host.check_resume(self.clock())
        self.assertIsNone(self.host.pending_token)
        self.report.assert_called_with("CANCELLED")
        self.spawn.assert_not_called()
        self.listen.assert_not_called()

    def test_cancel_from_headset_clears_pc_request(self):
        token = self.request()
        self.app.event(8, "PBS1 CONFIRM "+token)
        self.assertEqual(self.request(3003,peer="192.0.2.3"),token)
        self.assertIsNone(self.request(3003))
        self.report.assert_called_with("CANCELLED")
        self.app.render.reset_mock()
        self.app.event(8, "PBS1 CANCELLED")
        self.app.render.assert_called_once_with()
        self.app.answer(True)
        self.assertFalse(self.app.proc.stdin.getvalue())
        self.host.update_live(("allow "+token).encode())
        self.spawn.assert_not_called()

    def test_controls_reject_obsolete_process_and_malformed_prompt(self):
        token = self.request()
        self.app.event(7,"PBS1 CONFIRM "+token)
        self.app.event(8,"PBS1 CONFIRM "+token+" extra")
        self.app.event(8,"PBS1 CONFIRM abc")
        self.assertIsNone(self.app.pending_request)
        self.assertEqual(self.app.history,[])
        self.app.settings = api.Settings(confirm=False)
        self.app.event(8,"PBS1 CONFIRM "+token)
        self.assertIsNone(self.app.pending_request)
        self.app.win.present.assert_not_called()

    def test_enabling_confirmation_closes_automatic_resume(self):
        self.host.confirm = False
        listener = self.host.idle_sensor = Mock()
        candidate = self.host.candidate = Mock()
        settings = dict(settings=asdict(api.Settings(confirm=True)),mic=False,test=False)
        self.host.update_live(b"prefs "+json.dumps(settings).encode())
        self.assertTrue(self.host.confirm)
        listener.close.assert_called_once()
        candidate.close.assert_called_once()
        self.host.check_resume(self.clock())
        self.listen.assert_not_called()
        self.assertIsNotNone(self.request())
        self.spawn.assert_not_called()

    def test_new_session_needs_fresh_approval(self):
        old = self.request()
        self.host.update_live(("allow "+old).encode())
        self.spawn.assert_called_once()
        self.request(3003)
        self.assertIsNone(self.host.engine)
        self.clock.return_value += 12
        self.assertNotEqual(self.request(),old)
        self.assertIsNotNone(self.host.pending_token)
        self.host.update_live(("allow "+old).encode())
        self.spawn.assert_called_once()

    def _active(self):
        token = self.request()
        if token:
            self.host.update_live(("allow "+token).encode())
        for event in ("READY", "TRACKING", "STREAMING"):
            self.host.queue.put((self.host.engine, "PBS_LEGACY "+event))
        with patch("builtins.print"):
            self.host.events()
        self.assertTrue(self.host.ready and self.host.active)
        self.udp.sendto.reset_mock()
        self.host.queue.put((self.host.engine, "PBS_LEGACY DISCONNECTED reason=tracking lost"))
        with patch("builtins.print"):
            self.host.events()
        return token

    def test_tracking_loss_cannot_reuse_pc_approval(self):
        old = self._active()
        self.assertIsNone(self.host.engine)
        self.assertFalse(self.host.ready or self.host.active)
        self.host.check_resume(self.clock())
        self.listen.assert_not_called()
        self.request()
        self.clock.return_value += 1
        new = self.request()
        self.assertIsNotNone(new)
        self.assertNotEqual(new, old)
        self.host.update_live(("allow "+old).encode())
        self.spawn.assert_called_once()
        for call in self.udp.sendto.call_args_list:
            payload = call.args[0]
            if payload.startswith(b"/>"):
                self.assertNotEqual(json.loads(payload[2:])["cmdType"], 2001)
        self.host.update_live(("allow "+new).encode())
        self.assertEqual(self.spawn.call_count, 2)

    def test_automatic_mode_can_retry_transient_tracking_loss(self):
        self.host.confirm = False
        self._active()
        self.assertIsNotNone(self.host.engine)
        self.request()
        self.udp.sendto.assert_any_call(self.host.response,(self.host.peer,api.VR_PORT))
        self.spawn.assert_called_once()

    def test_automatic_mode_remains_available(self):
        self.host.confirm = False
        with patch.dict(os.environ, {"PBS_CONFIRM":"1"}):
            self.assertIsNone(self.request())
        self.spawn.assert_called_once()
        self.assertEqual(self.spawn.call_args.kwargs["env"]["PBS_CONFIRM"], "0")

    def test_control_pipe_closure_stops_waiting_host(self):
        token = self.request()
        self.host.control = 123
        with patch.object(api.select, "select", return_value=([123], [], [])), \
                patch.object(api.os, "read", side_effect=[b"allow "+token.encode(), b""]):
            self.host.poll_input()
            self.host.poll_input()
        self.assertFalse(self.host.running)
        self.spawn.assert_not_called()


if __name__=="__main__":
    unittest.main()

#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""After make, exercise the installer with a private home and a synthetic OpenVR registry."""
from contextlib import redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class InstallTests(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = tmp / "test home"
        self.data = tmp / "desktop data"
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(self.home), "XDG_DATA_HOME": str(self.data),
            "PATH": "/usr/bin", "TOKIO_WORKER_THREADS": "1",
        }, clear=True))
        spec = importlib.util.spec_from_file_location("installer", ROOT / "scripts/install.py")
        self.app = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.app)
        self.assertEqual(self.app.TARGET, self.home / ".local/lib/pico-business-linux")
        self.assertEqual(self.app.COMMAND, self.home / ".local/bin/pico-business-linux")
        self.assertTrue(self.app.MENU.is_relative_to(self.data))
        self.assertTrue(self.app.ICON.is_relative_to(self.data))
        self.settings = self.home / ".local/share/pico-connect-linux/stream-settings.json"
        self.registry = self.home / ".config/openvr/openvrpaths.vrpath"
        self.driver = self.settings.parent / "driver"
        self.enterContext(patch.object(self.app, "prerequisites"))  # no GTK or display
        # Do not inspect real processes. Only permit the host's file-only unregister operation.
        glob, run = Path.glob, subprocess.run
        def private_glob(path, pattern):
            return iter(()) if path == Path("/proc") else glob(path, pattern)
        def private_run(cmd, **kwargs):
            if cmd[0] == "pgrep":
                return subprocess.CompletedProcess(cmd, 1)
            self.assertEqual(cmd, [self.app.TARGET / "bin/pbs-wlan", "--unregister-steamvr"])
            return run(cmd, cwd=self.home, env=dict(os.environ), timeout=5,
                       capture_output=True, check=True)
        self.enterContext(patch.object(Path, "glob", private_glob))
        self.process = self.enterContext(patch.object(subprocess, "run", side_effect=private_run))

    def action(self, name):
        with patch.object(sys, "argv", ["install.py", name]), redirect_stdout(io.StringIO()):
            self.app.main()

    def test_independent_copy_and_update(self):
        self.action("install")
        app = self.app
        self.assertEqual(app.COMMAND.resolve(strict=True), app.TARGET / app.NAME)
        self.assertTrue(os.access(app.COMMAND, os.X_OK))
        self.assertIn(f'Exec="{app.COMMAND}"', app.MENU.read_text())
        self.assertEqual(app.ICON.resolve(strict=True), app.TARGET / "pico-wlan.svg")
        for item in ["launcher.py", "de.json", "style.css", "ui/neo.svg",
                     "GUIDE.md", "LICENSE", *(f"bin/{name}" for name in app.BINARIES)]:
            src = (app.APP if (app.APP / item).exists() else ROOT) / item
            dst = app.TARGET / item
            self.assertFalse(dst.samefile(src), item)
            self.assertEqual(dst.read_bytes(), src.read_bytes(), item)
        (app.TARGET / "style.css").write_text("old version")
        self.action("install")
        self.assertEqual((app.TARGET / "style.css").read_bytes(), (app.APP / "style.css").read_bytes())
        self.assertFalse(self.registry.exists())
        self.process.assert_not_called()

    def test_unmanaged_paths_are_never_replaced_or_deleted(self):
        app = self.app
        for path in (app.COMMAND, app.MENU, app.ICON, app.TARGET):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("unrelated")
            for action in ("install", "uninstall"):
                with self.subTest(path=path, action=action), self.assertRaisesRegex(SystemExit, "Unmanaged"):
                    self.action(action)
                self.assertEqual(path.read_text(), "unrelated")
            path.unlink()
        self.process.assert_not_called()

    def register_fixture(self):
        self.action("install")
        self.registry.parent.mkdir(parents=True)
        self.registry.write_text(json.dumps({"external_drivers": ["other", str(self.driver)], "version": 1}))
        self.so = self.driver / "bin/linux64" / self.app.DRIVER
        self.so.parent.mkdir(parents=True)
        shutil.copyfile(self.app.TARGET / "bin" / self.app.DRIVER, self.so)
        self.settings.write_text('{"confirm":true}')

    def test_unregister_only_our_driver_and_keep_settings(self):
        self.register_fixture()
        self.action("uninstall")
        self.assertEqual(json.loads(self.registry.read_text()), {"external_drivers": ["other"], "version": 1})
        self.assertEqual(self.settings.read_text(), '{"confirm":true}')
        self.assertTrue(self.so.is_file())
        for path in (self.app.TARGET, self.app.COMMAND, self.app.MENU, self.app.ICON):
            self.assertFalse(os.path.lexists(path), path)
        self.action("uninstall")  # already removed

    def test_different_driver_is_left_registered(self):
        self.register_fixture()
        self.so.write_bytes(b"another build")
        before = self.registry.read_bytes()
        self.action("uninstall")
        self.assertEqual(self.registry.read_bytes(), before)
        self.assertEqual(self.so.read_bytes(), b"another build")
        self.process.assert_not_called()


if __name__ == "__main__":
    unittest.main()

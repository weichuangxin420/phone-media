"""Windows integration: set PHONE_MEDIA_TEST_PACKAGE to a freshly built folder."""
from __future__ import annotations

import importlib.util
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("startup_under_test", REPO / "launch_app.py")
startup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(startup)


class LoggingTests(unittest.TestCase):
    def test_log_handler_failure_cannot_recurse_through_stderr(self):
        stream = startup.LogStream(logging.ERROR)
        calls = []

        class RecursiveHandler(logging.Handler):
            def emit(self, record):
                calls.append(record)
                stream.write("handler error on stderr")

        handler = RecursiveHandler()
        startup.LOGGER.addHandler(handler)
        try:
            stream.write("original error")
        finally:
            startup.LOGGER.removeHandler(handler)
        self.assertEqual(len(calls), 1)

    def test_large_writes_rotate_and_runtime_messages_remain_private(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "startup.log"
            handler = RotatingFileHandler(log, maxBytes=20000, backupCount=2, encoding="utf-8")
            startup.LOGGER.addHandler(handler)
            startup.LOGGER.setLevel(logging.INFO)
            try:
                stream = startup.LogStream(logging.INFO)
                for _ in range(20):
                    self.assertEqual(stream.write("x" * 100000), 100000)
                try:
                    raise ValueError("PRIVATE_" + "DEVICE_MEDIA_CONTENT")
                except ValueError as exc:
                    startup.log_runtime_exception(type(exc), exc, exc.__traceback__)
            finally:
                startup.LOGGER.removeHandler(handler)
                handler.close()
            logs = list(Path(directory).glob("startup.log*"))
            self.assertLessEqual(len(logs), 3)
            self.assertTrue(all(p.stat().st_size < 20000 for p in logs))
            self.assertIn("ValueError", log.read_text(encoding="utf-8"))
            self.assertNotIn("PRIVATE_DEVICE_MEDIA_CONTENT", log.read_text(encoding="utf-8"))


@unittest.skipUnless(sys.platform == "win32", "Windows PowerShell 5.1 required")
class WindowsLauncherTests(unittest.TestCase):
    def setUp(self):
        validation = REPO / "dist" / "windows" / "validation"
        validation.mkdir(parents=True, exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(prefix="启动 日志 ", dir=validation)
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.log_dir = self.root / "logs"
        self.env = os.environ.copy()
        self.env["PHONE_MEDIA_LOG_DIR"] = str(self.log_dir)
        self.ps = str(Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe")

    def run_launcher(self, folder):
        return subprocess.run(
            [self.ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
             str(folder / "launch_windows.ps1"), "-SmokeTest", "-NoErrorDialog", "-Diagnostic"],
            capture_output=True, env=self.env, timeout=30,
        )

    def test_missing_runtime_logs_before_python(self):
        shutil.copy2(REPO / "packaging/windows/launch_windows.ps1", self.root)
        result = self.run_launcher(self.root)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Missing package file: python.exe", (self.log_dir / "launcher.log").read_text(encoding="utf-8"))

    def test_invalid_executable_is_reported_by_launcher(self):
        shutil.copy2(REPO / "packaging/windows/launch_windows.ps1", self.root)
        (self.root / "runtime").mkdir()
        (self.root / "runtime/python.exe").write_bytes(b"corrupted executable")
        (self.root / "launch_app.py").touch()
        (self.root / "app.py").touch()
        result = self.run_launcher(self.root)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("FAILED", (self.log_dir / "launcher.log").read_text(encoding="utf-8"))

    def test_powershell_unicode_packaging_literals(self):
        # Parse the real script with PS 5.1's file encoding rules, without building.
        script = REPO / "scripts/build_windows_portable.ps1"
        self.assertTrue(script.read_bytes().startswith(b"\xef\xbb\xbf"))
        command = ('$t=$null; $e=$null; $a=[Management.Automation.Language.Parser]::ParseFile('
                   '$env:STARTUP_TEST_SCRIPT,[ref]$t,[ref]$e); '
                   'if($e.Count){exit 1}; '
                   '$f=@($a.FindAll({param($n) $n -is [Management.Automation.Language.StringConstantExpressionAst] '
                   '-and $n.Value.EndsWith(".cmd")},$true)); '
                   'if($f.Count -ne 4){exit 2}; foreach($n in $f){'
                   'if(-not(Test-Path -LiteralPath (Join-Path $env:STARTUP_TEST_FILES $n.Value))){exit 3}}')
        self.env['STARTUP_TEST_SCRIPT'] = str(script)
        self.env['STARTUP_TEST_FILES'] = str(REPO / 'packaging/windows')
        result = subprocess.run([self.ps, "-NoProfile", "-Command", command], env=self.env, timeout=15)
        self.assertEqual(result.returncode, 0)

    @unittest.skipUnless(os.environ.get("PHONE_MEDIA_TEST_PACKAGE"), "Set PHONE_MEDIA_TEST_PACKAGE")
    def test_actual_package_isolates_host_environment(self):
        package = Path(os.environ["PHONE_MEDIA_TEST_PACKAGE"]).resolve()
        for name in ("PYTHONHOME", "PYTHONPATH", "TCL_LIBRARY", "TK_LIBRARY"):
            self.env[name] = str(self.root / "nonexistent-host-runtime")
        result = self.run_launcher(package)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        log = (self.log_dir / "startup.log").read_text(encoding="utf-8")
        self.assertIn("APP_IMPORTED", log)
        self.assertIn("UI_READY", log)
        self.assertIn("EXIT_OK", log)
        self.assertIn("PYTHON_EXIT code=0", (self.log_dir / "launcher.log").read_text(encoding="utf-8"))

    @unittest.skipUnless(os.environ.get("PHONE_MEDIA_TEST_PACKAGE"), "Set PHONE_MEDIA_TEST_PACKAGE")
    def test_import_failure_has_traceback(self):
        package = Path(os.environ["PHONE_MEDIA_TEST_PACKAGE"]).resolve()
        shutil.copy2(REPO / "launch_app.py", self.root)
        (self.root / "app.py").write_text('raise ImportError("missing_startup_dependency")\n', encoding="utf-8")
        result = subprocess.run(
            [str(package / "runtime/python.exe"), "-I", str(self.root / "launch_app.py")],
            capture_output=True, env=self.env, timeout=15,
        )
        self.assertEqual(result.returncode, 1)
        log = (self.log_dir / "startup.log").read_text(encoding="utf-8")
        self.assertIn("STARTUP_FAILED", log)
        self.assertIn("Traceback", log)
        self.assertIn("missing_startup_dependency", log)

    @unittest.skipUnless(os.environ.get("PHONE_MEDIA_TEST_PACKAGE"), "Set PHONE_MEDIA_TEST_PACKAGE")
    def test_double_click_entry_reaches_clean_exit(self):
        package = Path(os.environ["PHONE_MEDIA_TEST_PACKAGE"]).resolve()
        result = subprocess.run(
            [str(Path(os.environ["SYSTEMROOT"]) / "System32/cmd.exe"), "/d", "/c",
             str(package / "启动应用.cmd"), "-SmokeTest", "-NoErrorDialog"],
            cwd=self.root, env=self.env, capture_output=True, timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        deadline = time.monotonic() + 15
        log = self.log_dir / "launcher.log"
        while time.monotonic() < deadline:
            if log.exists() and "PYTHON_EXIT code=0" in log.read_text(encoding="utf-8"):
                break
            time.sleep(0.1)
        else:
            self.fail("Double-click entry did not finish; inspect launcher logs")
        self.assertIn("EXIT_OK", (self.log_dir / "startup.log").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()

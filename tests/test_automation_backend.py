"""automation_backend 模块的单元测试。"""

from __future__ import annotations

import csv
import io
import json
import os
import platform
import re
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import tracemalloc
import unittest
from pathlib import Path
from unittest import mock

import automation_backend as backend

PROJECT_ROOT = Path(__file__).resolve().parents[1]
HOST_SYSTEM = platform.system()
POSIX_HOST = os.name == "posix"
WINDOWS_HOST = os.name == "nt"

ANDROID_DEVICE = backend.AutomationDevice(
    platform="android",
    identifier="TEST-SERIAL-0001",
    name="测试 Android 手机",
)
IOS_DEVICE = backend.AutomationDevice(
    platform="ios",
    identifier="00008110-001A2B3C4D5E6F70",
    name="测试 iPhone",
)


def _write_script(directory: Path, name: str, source: str) -> Path:
    script = directory / name
    script.write_text(textwrap.dedent(source).lstrip("\n"), encoding="utf-8")
    return script


_PROCESS_TREE_SCRIPT = """
import subprocess
import sys
import time

child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
print(child.pid, flush=True)
time.sleep(60)
"""


_STUBBORN_CHILD_TREE_SCRIPT = """
import subprocess
import sys
import time

child = subprocess.Popen(
    [
        sys.executable,
        "-c",
        "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)",
    ]
)
print(child.pid, flush=True)
time.sleep(60)
"""


def _posix_pid_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class _FakeProcess:
    """_reader_loop/stop 测试用的假 Popen 对象。"""

    def __init__(
        self,
        *,
        pid: int = 424242,
        returncode: int = 0,
        stdout: object | None = None,
        stdin: object | None = None,
        alive: bool = False,
    ) -> None:
        self.pid = pid
        self.stdout = stdout
        self.stdin = stdin if stdin is not None else io.StringIO()
        self._returncode = None if alive else returncode
        self.signals: list[int] = []
        self.terminated = False
        self.killed = False
        self.waited = False

    def poll(self) -> int | None:
        return self._returncode

    def wait(self, timeout: float | None = None) -> int | None:
        self.waited = True
        if self._returncode is None:
            self._returncode = 0
        return self._returncode

    def send_signal(self, signum: int) -> None:
        self.signals.append(signum)

    def terminate(self) -> None:
        self.terminated = True
        self._returncode = -15

    def kill(self) -> None:
        self.killed = True
        self._returncode = -9


class _GeneratedLongLineStream:
    """不预先分配整行内容的假输出流，用于验证读取有界。

    readline(size) 必须带正的长度上限；否则与旧实现一样会一次性把
    整行读入内存，测试直接失败。
    """

    def __init__(self, payload_chars: int, tail: str) -> None:
        self._remaining = payload_chars
        self._tail = tail
        self.sizes: list[int] = []

    def readline(self, size: int = -1) -> str:
        if size is None or size < 1:
            raise AssertionError("readline 必须带正的长度上限")
        self.sizes.append(size)
        if self._remaining:
            count = min(size, self._remaining)
            self._remaining -= count
            return "x" * count
        if self._tail:
            tail = self._tail
            self._tail = ""
            return tail
        return ""


class _OneShotStream:
    """按顺序返回预置片段，随后返回空串。"""

    def __init__(self, *chunks: str) -> None:
        self._chunks = list(chunks)

    def readline(self, size: int = -1) -> str:
        if size is None or size < 1:
            raise AssertionError("readline 必须带正的长度上限")
        if not self._chunks:
            return ""
        return self._chunks.pop(0)


def _windows_pid_exists(pid: int) -> bool:
    try:
        completed = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return True
    for row in csv.reader(io.StringIO(completed.stdout)):
        if len(row) >= 2 and row[1].strip() == str(pid):
            return True
    return False


class RunnerTestBase(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self._runners: list[backend.AutomationScriptRunner] = []
        self.addCleanup(self._close_runners)

    def _close_runners(self) -> None:
        for runner in self._runners:
            runner.close()
        self._runners.clear()

    def _runner(self, **kwargs: object) -> backend.AutomationScriptRunner:
        runner = backend.AutomationScriptRunner(**kwargs)
        self._runners.append(runner)
        return runner

    def _wait_until(
        self,
        predicate: object,
        *,
        timeout: float = 15.0,
        message: str = "等待自动化脚本状态变化超时。",
    ) -> object:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = predicate()  # type: ignore[operator]
            if value:
                return value
            time.sleep(0.02)
        self.fail(message)

    def _wait_for_result(
        self,
        runner: backend.AutomationScriptRunner,
        *,
        timeout: float = 15.0,
    ) -> backend.ScriptRunResult:
        result = self._wait_until(
            runner.poll_result,
            timeout=timeout,
            message="等待自动化脚本结束超时。",
        )
        assert isinstance(result, backend.ScriptRunResult)
        return result

    def _collect_output(
        self,
        runner: backend.AutomationScriptRunner,
        *,
        timeout: float = 15.0,
    ) -> tuple[backend.ScriptRunResult, list[str]]:
        result = self._wait_for_result(runner, timeout=timeout)
        return result, runner.drain_output()

    def _wait_for_output(
        self,
        runner: backend.AutomationScriptRunner,
        *,
        timeout: float = 15.0,
    ) -> list[str]:
        lines: list[str] = []
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            lines.extend(runner.drain_output())
            if lines:
                return lines
            time.sleep(0.02)
        self.fail("等待自动化脚本输出超时。")


class ModuleContractTests(unittest.TestCase):
    def test_public_constants_match_contract(self) -> None:
        self.assertEqual(backend.MAX_OUTPUT_LINE_CHARS, 4000)
        self.assertEqual(backend.DEFAULT_MAX_PENDING_LINES, 400)
        self.assertEqual(backend.STOP_GRACE_SECONDS, 3.0)
        self.assertEqual(backend.NEXT_SIGNAL_MARKER, "@@PMD_NEXT@@")
        self.assertEqual(backend.NEXT_SIGNAL_COMMAND, "next")
        for name in ("NEXT_SIGNAL_MARKER", "NEXT_SIGNAL_COMMAND"):
            self.assertIn(name, backend.__all__)

    def test_automation_device_rejects_unknown_platform(self) -> None:
        for platform_name in ("harmonyos", "", "ANDROID", "windows"):
            with self.subTest(platform_name=platform_name):
                with self.assertRaises(ValueError):
                    backend.AutomationDevice(
                        platform=platform_name,
                        identifier="identifier",
                        name="设备",
                    )

    def test_script_run_result_properties(self) -> None:
        result = backend.ScriptRunResult(
            script_name="hello.py",
            device_platform="ios",
            device_name="测试 iPhone",
            returncode=0,
            stopped=False,
            started_at=100.0,
            finished_at=101.5,
        )
        self.assertAlmostEqual(result.elapsed_seconds, 1.5)
        self.assertTrue(result.succeeded)
        self.assertFalse(
            backend.ScriptRunResult(
                script_name="hello.py",
                device_platform="ios",
                device_name="测试 iPhone",
                returncode=1,
                stopped=False,
                started_at=100.0,
                finished_at=101.5,
            ).succeeded
        )
        self.assertFalse(
            backend.ScriptRunResult(
                script_name="hello.py",
                device_platform="ios",
                device_name="测试 iPhone",
                returncode=0,
                stopped=True,
                started_at=100.0,
                finished_at=101.5,
            ).succeeded
        )
        self.assertFalse(
            backend.ScriptRunResult(
                script_name="hello.py",
                device_platform="ios",
                device_name="测试 iPhone",
                returncode=None,
                stopped=False,
                started_at=100.0,
                finished_at=101.5,
            ).succeeded
        )
        self.assertEqual(
            backend.ScriptRunResult(
                script_name="hello.py",
                device_platform="ios",
                device_name="测试 iPhone",
                returncode=0,
                stopped=False,
                started_at=101.0,
                finished_at=100.0,
            ).elapsed_seconds,
            0.0,
        )

    def test_module_import_has_no_stdout_or_stderr(self) -> None:
        completed = subprocess.run(
            [sys.executable, "-c", "import automation_backend"],
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout, "")
        self.assertEqual(completed.stderr, "")

    def test_module_does_not_import_tkinter_or_print(self) -> None:
        source = (PROJECT_ROOT / "automation_backend.py").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("tkinter", source)
        self.assertNotIn("print(", source)
        self.assertNotIn("logging", source)

    def test_stop_uses_platform_specific_tree_termination(self) -> None:
        source = (PROJECT_ROOT / "automation_backend.py").read_text(
            encoding="utf-8"
        )
        self.assertIsNotNone(
            re.search(r"taskkill.*?/T.*?/F.*?/PID", source, re.DOTALL),
            "Windows 停止逻辑应优先使用 taskkill /T /F /PID 结束整棵进程树",
        )
        self.assertIn("CREATE_NO_WINDOW", source)
        self.assertIsNotNone(
            re.search(
                r"os\.name == \"posix\".*?"
                r"_signal_process_group\(process, signal\.SIGTERM\)",
                source,
                re.DOTALL,
            ),
            "POSIX 停止逻辑应继续向进程组发送 SIGTERM",
        )
        self.assertIn("signal.SIGKILL", source)


class BoundedOutputReaderTests(unittest.TestCase):
    def test_overlong_line_is_discarded_incrementally(self) -> None:
        stream = _GeneratedLongLineStream(5_000_000, "\ntail\n")
        tracemalloc.start()
        try:
            lines = list(backend._iter_bounded_output_lines(stream))
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

        self.assertEqual(lines, ["x" * backend.MAX_OUTPUT_LINE_CHARS + "…", "tail"])
        self.assertTrue(stream.sizes)
        self.assertTrue(
            all(0 < size <= 4096 for size in stream.sizes),
            f"出现无界读取请求: {sorted(set(stream.sizes))[:10]}",
        )
        # 假流不保存 500 万字符原文；若实现累积整行，峰值会远高于此值。
        self.assertLess(peak, 1_000_000, f"读取超长行时内存峰值过高: {peak}")

    def test_lines_after_overlong_line_are_preserved(self) -> None:
        stream = _GeneratedLongLineStream(5_000, "\nline2\nline3\n")

        lines = list(backend._iter_bounded_output_lines(stream))

        self.assertEqual(lines, ["x" * backend.MAX_OUTPUT_LINE_CHARS + "…", "line2", "line3"])

    def test_truncation_boundary_and_line_endings(self) -> None:
        data = (
            "a" * backend.MAX_OUTPUT_LINE_CHARS
            + "\r\n"
            + "b" * backend.MAX_OUTPUT_LINE_CHARS
            + "\n"
            + "c" * (backend.MAX_OUTPUT_LINE_CHARS + 1)
            + "\n"
            + "d" * (backend.MAX_OUTPUT_LINE_CHARS + 1)
            + "\r\n"
            + "短行"
        )
        lines = list(backend._iter_bounded_output_lines(io.StringIO(data)))

        self.assertEqual(
            lines,
            [
                "a" * backend.MAX_OUTPUT_LINE_CHARS,
                "b" * backend.MAX_OUTPUT_LINE_CHARS,
                "c" * backend.MAX_OUTPUT_LINE_CHARS + "…",
                "d" * backend.MAX_OUTPUT_LINE_CHARS + "…",
                "短行",
            ],
        )

    def test_blank_lines_and_crlf_are_preserved(self) -> None:
        lines = list(
            backend._iter_bounded_output_lines(
                io.StringIO("第一行\r\n\n第三行\r第四\n")
            )
        )
        self.assertEqual(lines, ["第一行", "", "第三行\r第四"])


class ExitedRootCleanupTests(RunnerTestBase):
    def _fake_exited_runner(self) -> tuple[backend.AutomationScriptRunner, _FakeProcess]:
        runner = self._runner()
        process = _FakeProcess(returncode=0)
        runner._process = process  # type: ignore[assignment]
        runner._generation = 1
        return runner, process

    @unittest.skipUnless(POSIX_HOST, "仅 POSIX 宿主有进程组语义")
    @mock.patch.object(backend, "_wait_for_process_group_exit", return_value=True)
    @mock.patch.object(backend, "_posix_process_exists", return_value=False)
    @mock.patch.object(backend.os, "killpg")
    def test_stop_after_root_exit_terminates_process_group(
        self,
        killpg: mock.Mock,
        _pid_exists: mock.Mock,
        _wait_group: mock.Mock,
    ) -> None:
        runner, process = self._fake_exited_runner()

        runner.stop(timeout=0.0)

        killpg.assert_called_once_with(process.pid, signal.SIGTERM)
        self.assertTrue(runner._process_tree_cleaned)
        self.assertIsNone(runner.poll_result())

        # 重复 stop 必须安全，且不能再次向可能已被复用的进程组发信号。
        runner.stop(timeout=0.0)
        killpg.assert_called_once()

    @unittest.skipUnless(POSIX_HOST, "仅 POSIX 宿主有进程组语义")
    @mock.patch.object(
        backend,
        "_wait_for_process_group_exit",
        side_effect=[False, True],
    )
    @mock.patch.object(backend, "_posix_process_exists", return_value=False)
    @mock.patch.object(backend.os, "killpg")
    def test_stop_after_root_exit_escalates_to_sigkill(
        self,
        killpg: mock.Mock,
        _pid_exists: mock.Mock,
        _wait_group: mock.Mock,
    ) -> None:
        runner, process = self._fake_exited_runner()

        runner.stop(timeout=0.0)

        self.assertEqual(
            killpg.call_args_list,
            [
                mock.call(process.pid, signal.SIGTERM),
                mock.call(process.pid, signal.SIGKILL),
            ],
        )

    @unittest.skipUnless(POSIX_HOST, "仅 POSIX 宿主有进程组语义")
    @mock.patch.object(backend, "_posix_process_exists", return_value=True)
    @mock.patch.object(backend.os, "killpg")
    def test_stop_skips_group_when_root_pid_was_reused(
        self,
        killpg: mock.Mock,
        _pid_exists: mock.Mock,
    ) -> None:
        runner, _process = self._fake_exited_runner()

        runner.stop(timeout=0.0)

        killpg.assert_not_called()
        self.assertTrue(runner._process_tree_cleaned)

    @mock.patch.object(backend, "_terminate_windows_process_tree", return_value=False)
    def test_stop_after_root_exit_uses_windows_tree_cleanup(
        self,
        terminate_tree: mock.Mock,
    ) -> None:
        runner, process = self._fake_exited_runner()
        with mock.patch.object(backend.os, "name", "nt"):
            runner.stop(timeout=0.0)

        terminate_tree.assert_called_once_with(process)

    def test_stop_after_root_exit_terminates_windows_job(self) -> None:
        runner, _process = self._fake_exited_runner()
        job = mock.Mock()
        runner._windows_job = job  # type: ignore[assignment]

        with mock.patch.object(backend.os, "name", "nt"):
            runner.stop(timeout=0.0)

        job.terminate.assert_called_once()
        job.close.assert_called_once()
        self.assertIsNone(runner._windows_job)

        # 重复 stop 安全：Job 已释放，不能再次操作。
        with mock.patch.object(backend.os, "name", "nt"):
            runner.stop(timeout=0.0)
        job.terminate.assert_called_once()
        job.close.assert_called_once()

    @unittest.skipUnless(POSIX_HOST, "仅 POSIX 宿主验证真实进程组清理")
    def test_stop_cleans_orphan_child_after_root_exits(self) -> None:
        script = _write_script(
            self.root,
            "orphan.py",
            """
            import subprocess
            import sys

            child = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(60)"]
            )
            print(child.pid, flush=True)
            """,
        )
        runner = self._runner()
        runner.start(script, ANDROID_DEVICE)
        lines = self._wait_for_output(runner)
        child_pid = int(lines[0])
        self.addCleanup(self._kill_pid, child_pid)

        self._wait_until(
            lambda: runner.running is False,
            message="根脚本没有按预期退出。",
        )
        self.assertIsNone(runner.poll_result())

        runner.stop(timeout=1.0)

        self._wait_until(
            lambda: not _posix_pid_exists(child_pid),
            timeout=10.0,
            message="根脚本退出后，stop() 没有清理进程组中的子进程。",
        )
        result = self._wait_for_result(runner, timeout=5.0)
        self.assertEqual(result.returncode, 0)
        self.assertFalse(result.stopped)

    @staticmethod
    def _kill_pid(pid: int) -> None:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except OSError:
            pass


class WindowsJobCreationTests(unittest.TestCase):
    @mock.patch.object(backend, "_WindowsJob")
    def test_returns_assigned_job(self, job_class: mock.Mock) -> None:
        process = _FakeProcess()
        job = job_class.return_value
        job.assign.return_value = True

        with mock.patch.object(backend.os, "name", "nt"):
            created = backend._create_windows_job(process)  # type: ignore[arg-type]

        job.assign.assert_called_once_with(process)
        self.assertIs(created, job)

    @mock.patch.object(backend, "_WindowsJob")
    def test_closes_job_when_assignment_fails(self, job_class: mock.Mock) -> None:
        process = _FakeProcess()
        job = job_class.return_value
        job.assign.return_value = False

        with mock.patch.object(backend.os, "name", "nt"):
            created = backend._create_windows_job(process)  # type: ignore[arg-type]

        self.assertIsNone(created)
        job.close.assert_called_once()

    def test_returns_none_off_windows(self) -> None:
        self.assertIsNone(
            backend._create_windows_job(_FakeProcess())  # type: ignore[arg-type]
        )


class SupportedScriptSuffixesTests(unittest.TestCase):
    def test_darwin_suffixes(self) -> None:
        self.assertEqual(
            backend.supported_script_suffixes("Darwin"),
            (".py", ".sh", ".command"),
        )

    def test_linux_suffixes(self) -> None:
        self.assertEqual(
            backend.supported_script_suffixes("Linux"),
            (".py", ".sh"),
        )

    def test_windows_suffixes(self) -> None:
        self.assertEqual(
            backend.supported_script_suffixes("Windows"),
            (".py", ".bat", ".cmd", ".ps1"),
        )

    def test_unknown_system_only_supports_python(self) -> None:
        self.assertEqual(
            backend.supported_script_suffixes("FreeBSD"),
            (".py",),
        )

    def test_default_platform_is_current_system(self) -> None:
        by_system = {
            "Darwin": (".py", ".sh", ".command"),
            "Linux": (".py", ".sh"),
            "Windows": (".py", ".bat", ".cmd", ".ps1"),
        }
        expected = by_system.get(HOST_SYSTEM, (".py",))
        self.assertEqual(backend.supported_script_suffixes(), expected)


class ValidateScriptPathTests(RunnerTestBase):
    def test_missing_script_is_rejected(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "请选择有效的自动化脚本文件。"):
            backend.validate_script_path(self.root / "missing.py")

    def test_directory_is_rejected(self) -> None:
        directory = self.root / "fake.py"
        directory.mkdir()
        with self.assertRaisesRegex(RuntimeError, "请选择有效的自动化脚本文件。"):
            backend.validate_script_path(directory)

    def test_unsupported_suffix_is_rejected(self) -> None:
        script = _write_script(self.root, "notes.txt", "自动化脚本\n")
        with self.assertRaises(RuntimeError) as context:
            backend.validate_script_path(script)
        message = str(context.exception)
        self.assertIn("当前系统不支持 .txt 脚本", message)
        self.assertIn("可用类型：", message)
        for suffix in backend.supported_script_suffixes():
            self.assertIn(suffix, message)

    def test_valid_script_returns_resolved_absolute_path(self) -> None:
        script = _write_script(self.root, "hello.py", "print('hello')\n")
        validated = backend.validate_script_path(script)
        self.assertTrue(validated.is_absolute())
        self.assertEqual(validated, script.resolve())
        self.assertEqual(validated.suffix, ".py")

    def test_suffix_matching_is_case_insensitive(self) -> None:
        script = _write_script(self.root, "upper.PY", "print('hello')\n")
        self.assertEqual(
            backend.validate_script_path(script),
            script.resolve(),
        )

    @unittest.skipIf(WINDOWS_HOST, "Windows 上 .bat/.cmd/.ps1 是受支持脚本")
    def test_windows_only_suffixes_are_rejected_here(self) -> None:
        for name in ("install.bat", "run.cmd", "setup.ps1"):
            with self.subTest(name=name):
                script = _write_script(self.root, name, "echo demo\n")
                suffix = Path(name).suffix
                with self.assertRaisesRegex(
                    RuntimeError,
                    re.escape(f"当前系统不支持 {suffix} 脚本"),
                ):
                    backend.validate_script_path(script)

    @unittest.skipUnless(POSIX_HOST, "仅 POSIX 系统直接支持 shell 脚本")
    def test_posix_shell_script_is_accepted(self) -> None:
        script = _write_script(self.root, "demo.sh", "echo demo\n")
        self.assertEqual(backend.validate_script_path(script), script.resolve())

    @unittest.skipUnless(WINDOWS_HOST, "仅 Windows 宿主检查 Windows 脚本")
    def test_windows_host_accepts_windows_suffixes(self) -> None:
        for name in ("install.bat", "run.cmd", "setup.ps1"):
            with self.subTest(name=name):
                script = _write_script(self.root, name, "echo demo\n")
                self.assertEqual(
                    backend.validate_script_path(script),
                    script.resolve(),
                )


class BuildScriptCommandTests(RunnerTestBase):
    def test_python_command_uses_current_interpreter_and_android_env(self) -> None:
        script = _write_script(self.root, "hello.py", "print('hello')\n")
        validated = backend.validate_script_path(script)
        command = backend.build_script_command(validated, ANDROID_DEVICE)

        self.assertEqual(command.argv, (sys.executable, str(validated)))
        self.assertIsInstance(command.argv, tuple)
        self.assertEqual(command.cwd, self.root)

        env = command.env
        self.assertEqual(env["PHONE_DEVICE_PLATFORM"], "android")
        self.assertEqual(env["PHONE_DEVICE_ID"], ANDROID_DEVICE.identifier)
        self.assertEqual(env["PHONE_DEVICE_NAME"], ANDROID_DEVICE.name)
        self.assertEqual(env["PHONE_DEVICE_SERIAL"], ANDROID_DEVICE.identifier)
        self.assertEqual(env["ANDROID_SERIAL"], ANDROID_DEVICE.identifier)
        self.assertEqual(env["PYTHONUNBUFFERED"], "1")
        self.assertEqual(env["PYTHONIOENCODING"], "utf-8")
        self.assertEqual(env["PHONE_MEDIA_AUTOMATION_CONTROL"], "1")
        if "PHONE_DEVICE_UDID" not in os.environ:
            self.assertNotIn("PHONE_DEVICE_UDID", env)

    def test_ios_command_environment(self) -> None:
        script = _write_script(self.root, "hello.py", "print('hello')\n")
        validated = backend.validate_script_path(script)
        command = backend.build_script_command(validated, IOS_DEVICE)

        env = command.env
        self.assertEqual(env["PHONE_DEVICE_PLATFORM"], "ios")
        self.assertEqual(env["PHONE_DEVICE_ID"], IOS_DEVICE.identifier)
        self.assertEqual(env["PHONE_DEVICE_NAME"], IOS_DEVICE.name)
        self.assertEqual(env["PHONE_DEVICE_UDID"], IOS_DEVICE.identifier)
        self.assertEqual(env["UDID"], IOS_DEVICE.identifier)
        self.assertEqual(env["PHONE_MEDIA_AUTOMATION_CONTROL"], "1")
        if "PHONE_DEVICE_SERIAL" not in os.environ:
            self.assertNotIn("PHONE_DEVICE_SERIAL", env)

    def test_parent_environment_is_copied(self) -> None:
        script = _write_script(self.root, "hello.py", "print('hello')\n")
        validated = backend.validate_script_path(script)
        env = backend.build_script_command(validated, ANDROID_DEVICE).env
        for key in ("PATH", "HOME"):
            if key in os.environ:
                self.assertEqual(env.get(key), os.environ[key])

    def test_extra_env_is_injected_for_script(self) -> None:
        script = _write_script(self.root, "hello.py", "print('hello')\n")
        validated = backend.validate_script_path(script)
        command = backend.build_script_command(
            validated,
            ANDROID_DEVICE,
            extra_env={"PDD_GOODS_IDS": "123,456", "PDD_EXPECTED_TEXT": "后天达"},
        )
        self.assertEqual(command.env.get("PDD_GOODS_IDS"), "123,456")
        self.assertEqual(command.env.get("PDD_EXPECTED_TEXT"), "后天达")
        self.assertEqual(command.env.get("PHONE_DEVICE_PLATFORM"), "android")
        self.assertEqual(command.env.get("PHONE_MEDIA_AUTOMATION_CONTROL"), "1")

    def test_control_flag_cannot_be_disabled_by_extra_env(self) -> None:
        script = _write_script(self.root, "hello.py", "print('hello')\n")
        validated = backend.validate_script_path(script)
        command = backend.build_script_command(
            validated,
            ANDROID_DEVICE,
            extra_env={
                "PHONE_MEDIA_AUTOMATION_CONTROL": "0",
                "PDD_EXPECTED_TEXT": "保留",
            },
        )
        self.assertEqual(command.env["PHONE_MEDIA_AUTOMATION_CONTROL"], "1")
        self.assertEqual(command.env["PDD_EXPECTED_TEXT"], "保留")
        self.assertEqual(command.env["PHONE_DEVICE_PLATFORM"], "android")

    def test_spawn_script_uses_writable_stdin_pipe(self) -> None:
        script = _write_script(self.root, "hello.py", "print('hello')\n")
        validated = backend.validate_script_path(script)
        command = backend.build_script_command(validated, ANDROID_DEVICE)
        fake_process = mock.Mock()
        with mock.patch.object(
            backend.subprocess, "Popen", return_value=fake_process
        ) as popen:
            returned = backend._spawn_script(command)

        self.assertIs(returned, fake_process)
        kwargs = popen.call_args.kwargs
        self.assertIs(kwargs["stdin"], subprocess.PIPE)
        self.assertIs(kwargs["stdout"], subprocess.PIPE)
        self.assertIs(kwargs["stderr"], subprocess.STDOUT)
        self.assertTrue(kwargs["text"])
        self.assertEqual(kwargs["encoding"], "utf-8")

    def test_working_directory_is_script_parent(self) -> None:
        scripts_dir = self.root / "自动化脚本"
        scripts_dir.mkdir()
        script = _write_script(scripts_dir, "run.py", "print('hello')\n")
        validated = backend.validate_script_path(script)
        command = backend.build_script_command(validated, ANDROID_DEVICE)
        self.assertEqual(command.cwd, scripts_dir.resolve())

    @unittest.skipUnless(POSIX_HOST, "仅 POSIX 系统直接支持 shell 脚本")
    def test_posix_shell_command_uses_bin_sh(self) -> None:
        script = _write_script(self.root, "demo.sh", "echo demo\n")
        validated = backend.validate_script_path(script)
        command = backend.build_script_command(validated, ANDROID_DEVICE)
        self.assertEqual(command.argv, ("/bin/sh", str(validated)))

    def test_darwin_command_script_uses_bin_sh(self) -> None:
        script = _write_script(self.root, "demo.command", "echo demo\n")
        validated = backend.validate_script_path(
            script,
            platform_name="Darwin",
        )
        command = backend.build_script_command(
            validated,
            IOS_DEVICE,
            platform_name="Darwin",
        )
        self.assertEqual(command.argv, ("/bin/sh", str(validated)))

    def test_windows_script_commands(self) -> None:
        cases = {
            "install.bat": ("cmd.exe", "/c"),
            "run.cmd": ("cmd.exe", "/c"),
            "setup.ps1": (
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
            ),
        }
        for name, prefix in cases.items():
            with self.subTest(name=name):
                script = _write_script(self.root, name, "echo demo\n")
                validated = backend.validate_script_path(
                    script,
                    platform_name="Windows",
                )
                command = backend.build_script_command(
                    validated,
                    ANDROID_DEVICE,
                    platform_name="Windows",
                )
                self.assertEqual(
                    command.argv,
                    (*prefix, str(validated)),
                )

    def test_build_rejects_currently_unsupported_suffix(self) -> None:
        if HOST_SYSTEM == "Windows":
            self.skipTest("Windows 上 .bat 是受支持脚本")
        script = _write_script(self.root, "install.bat", "echo demo\n")
        with self.assertRaisesRegex(RuntimeError, "当前系统不支持 .bat 脚本"):
            backend.build_script_command(script, ANDROID_DEVICE)


class AutomationScriptRunnerTests(RunnerTestBase):
    def test_streams_output_and_reports_success(self) -> None:
        script = _write_script(
            self.root,
            "stream.py",
            """
            import time
            print("第一行", flush=True)
            time.sleep(1.0)
            print("第二行", flush=True)
            """,
        )
        runner = self._runner()
        runner.start(script, ANDROID_DEVICE)

        lines: list[str] = []
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            lines.extend(runner.drain_output())
            if "第一行" in lines:
                break
            time.sleep(0.02)
        else:
            self.fail("没有在脚本结束前收到流式输出。")
        self.assertIn("第一行", lines)
        self.assertTrue(runner.running)

        result = self._wait_for_result(runner)
        lines.extend(runner.drain_output())
        self.assertEqual(lines, ["第一行", "第二行"])
        self.assertEqual(result.returncode, 0)
        self.assertFalse(result.stopped)
        self.assertTrue(result.succeeded)
        self.assertEqual(result.script_name, "stream.py")
        self.assertEqual(result.device_platform, "android")
        self.assertEqual(result.device_name, ANDROID_DEVICE.name)
        self.assertGreaterEqual(result.elapsed_seconds, 0.0)
        self.assertLessEqual(result.started_at, result.finished_at)
        self.assertFalse(runner.running)
        self.assertIsNone(runner.process_id)
        self.assertEqual(runner.drain_output(), [])

    def test_non_zero_exit_code_marks_failure(self) -> None:
        script = _write_script(
            self.root,
            "fail.py",
            """
            import sys
            print("即将失败", flush=True)
            sys.exit(2)
            """,
        )
        runner = self._runner()
        runner.start(script, IOS_DEVICE)
        result, lines = self._collect_output(runner)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(result.stopped)
        self.assertFalse(result.succeeded)
        self.assertEqual(lines, ["即将失败"])
        self.assertEqual(result.device_platform, "ios")

    def test_stderr_is_merged_into_the_same_output_stream(self) -> None:
        script = _write_script(
            self.root,
            "streams.py",
            """
            import sys
            print("标准输出", flush=True)
            print("标准错误", file=sys.stderr, flush=True)
            """,
        )
        runner = self._runner()
        runner.start(script, ANDROID_DEVICE)
        result, lines = self._collect_output(runner)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(lines, ["标准输出", "标准错误"])

    def test_overlong_line_is_truncated(self) -> None:
        script = _write_script(
            self.root,
            "long_line.py",
            """
            print("x" * 5000, flush=True)
            """,
        )
        runner = self._runner()
        runner.start(script, ANDROID_DEVICE)
        result, lines = self._collect_output(runner)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(len(lines), 1)
        expected = "x" * backend.MAX_OUTPUT_LINE_CHARS + "…"
        self.assertEqual(lines[0], expected)
        self.assertEqual(len(lines[0]), backend.MAX_OUTPUT_LINE_CHARS + 1)

    def test_fake_process_reader_loop_truncates_and_finishes(self) -> None:
        stream = io.StringIO("one\n" + "x" * 5000 + "\n" + "two\n")
        process = _FakeProcess(stdout=stream)
        runner = self._runner()
        runner._process = process  # type: ignore[assignment]
        runner._generation = 1

        runner._reader_loop(
            process,  # type: ignore[arg-type]
            1,
            "fake.py",
            ANDROID_DEVICE,
            time.time(),
        )

        self.assertEqual(
            runner.drain_output(),
            ["one", "x" * backend.MAX_OUTPUT_LINE_CHARS + "…", "two"],
        )
        result = runner.poll_result()
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result.returncode, 0)
        self.assertFalse(result.stopped)
        self.assertTrue(stream.closed)

    def test_pending_lines_are_capped_and_drops_are_counted(self) -> None:
        script = _write_script(
            self.root,
            "flood.py",
            """
            for index in range(10):
                print(f"line-{index}", flush=True)
            """,
        )
        runner = self._runner(max_pending_lines=3)
        runner.start(script, ANDROID_DEVICE)
        result, lines = self._collect_output(runner)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(lines, ["line-7", "line-8", "line-9"])
        self.assertEqual(runner.dropped_output_lines, 7)

    def test_second_start_while_running_is_rejected(self) -> None:
        first = _write_script(
            self.root,
            "first.py",
            """
            import time
            print("正在运行", flush=True)
            time.sleep(10.0)
            """,
        )
        second = _write_script(
            self.root,
            "second.py",
            "print('第二个脚本')\n",
        )
        runner = self._runner()
        runner.start(first, ANDROID_DEVICE)
        try:
            self._wait_until(lambda: runner.running is True)
            with self.assertRaisesRegex(
                RuntimeError,
                "已有自动化脚本正在运行",
            ):
                runner.start(second, IOS_DEVICE)
            self.assertTrue(runner.running)
            self.assertEqual(runner.device, ANDROID_DEVICE)
            self.assertEqual(runner.script_path, first.resolve())
        finally:
            runner.stop()
        self.assertFalse(runner.running)

    def test_stop_terminates_sleeping_script(self) -> None:
        script = _write_script(
            self.root,
            "sleep.py",
            """
            import time
            print("准备就绪", flush=True)
            time.sleep(30.0)
            """,
        )
        runner = self._runner()
        runner.start(script, ANDROID_DEVICE)
        self._wait_until(lambda: runner.running is True)
        process_id = runner.process_id
        self.assertIsInstance(process_id, int)

        runner.stop()

        self.assertFalse(runner.running)
        self.assertIsNone(runner.process_id)
        result = runner.poll_result()
        self.assertIsNotNone(result)
        assert result is not None
        self.assertTrue(result.stopped)
        self.assertFalse(result.succeeded)
        self.assertIsNotNone(result.returncode)
        self.assertNotEqual(result.returncode, 0)
        if POSIX_HOST:
            with self.assertRaises(ProcessLookupError):
                os.kill(process_id, 0)

    @unittest.skipUnless(POSIX_HOST, "仅 POSIX 宿主验证进程组终止")
    def test_stop_kills_posix_process_group(self) -> None:
        script = _write_script(self.root, "tree.py", _PROCESS_TREE_SCRIPT)
        runner = self._runner()
        runner.start(script, ANDROID_DEVICE)
        lines = self._wait_for_output(runner)
        child_pid = int(lines[0])
        parent_pid = runner.process_id
        self.assertIsInstance(parent_pid, int)

        runner.stop()

        self.assertFalse(runner.running)
        self.assertIsNone(runner.process_id)
        result = runner.poll_result()
        self.assertIsNotNone(result)
        assert result is not None
        self.assertTrue(result.stopped)
        self._wait_until(
            lambda: not _posix_pid_exists(child_pid),
            timeout=10.0,
            message="POSIX 停止脚本后子进程仍在运行（进程组未结束）。",
        )
        self.assertFalse(_posix_pid_exists(parent_pid))

    @unittest.skipUnless(POSIX_HOST, "仅 POSIX 宿主验证进程组终止")
    def test_stop_cleans_child_after_root_exits(self) -> None:
        script = _write_script(
            self.root,
            "stubborn-tree.py",
            _STUBBORN_CHILD_TREE_SCRIPT,
        )
        runner = self._runner()
        runner.start(script, ANDROID_DEVICE)
        lines = self._wait_for_output(runner)
        child_pid = int(lines[0])

        runner.stop(timeout=0.2)

        self.assertFalse(runner.running)
        self.assertIsNone(runner.process_id)
        result = runner.poll_result()
        self.assertIsNotNone(result)
        assert result is not None
        self.assertTrue(result.stopped)
        self._wait_until(
            lambda: not _posix_pid_exists(child_pid),
            timeout=10.0,
            message="根进程退出后仍留下忽略 SIGTERM 的子进程。",
        )

    @unittest.skipUnless(
        WINDOWS_HOST,
        "仅 Windows 宿主验证 taskkill /T 结束整棵进程树",
    )
    def test_stop_kills_windows_process_tree(self) -> None:
        script = _write_script(self.root, "tree.py", _PROCESS_TREE_SCRIPT)
        runner = self._runner()
        runner.start(script, ANDROID_DEVICE)
        lines = self._wait_for_output(runner)
        child_pid = int(lines[0])

        runner.stop()

        self.assertFalse(runner.running)
        self.assertIsNone(runner.process_id)
        result = runner.poll_result()
        self.assertIsNotNone(result)
        assert result is not None
        self.assertTrue(result.stopped)
        self._wait_until(
            lambda: not _windows_pid_exists(child_pid),
            timeout=15.0,
            message="Windows 停止脚本后子进程仍在运行（taskkill /T 未生效）。",
        )

    @mock.patch.object(backend.threading, "Thread")
    @mock.patch.object(backend, "_create_windows_job")
    @mock.patch.object(backend, "_spawn_script")
    def test_start_assigns_windows_job(
        self,
        spawn: mock.Mock,
        create_job: mock.Mock,
        _thread_class: mock.Mock,
    ) -> None:
        script = _write_script(self.root, "job.py", "print('ok')\n")
        process = _FakeProcess(alive=True)
        spawn.return_value = process
        job = mock.Mock()
        create_job.return_value = job
        runner = self._runner()

        runner.start(script, ANDROID_DEVICE)

        create_job.assert_called_once_with(process)
        self.assertIs(runner._windows_job, job)
        runner._process = None  # type: ignore[assignment]
        runner._windows_job = None

    def test_stop_without_running_script_is_noop(self) -> None:
        runner = self._runner()
        runner.stop()
        runner.stop(timeout=0.01)
        self.assertFalse(runner.running)
        self.assertIsNone(runner.poll_result())

    def test_close_stops_running_script(self) -> None:
        script = _write_script(
            self.root,
            "sleep.py",
            """
            import time
            time.sleep(30.0)
            """,
        )
        runner = self._runner()
        runner.start(script, ANDROID_DEVICE)
        self._wait_until(lambda: runner.running is True)

        runner.close()
        runner.close()

        self.assertFalse(runner.running)
        result = runner.poll_result()
        self.assertIsNotNone(result)
        assert result is not None
        self.assertTrue(result.stopped)
        self.assertFalse(result.succeeded)

    def test_start_clears_previous_output_and_result(self) -> None:
        first = _write_script(
            self.root,
            "first.py",
            "print('旧输出', flush=True)\n",
        )
        second = _write_script(
            self.root,
            "second.py",
            """
            import time
            time.sleep(1.0)
            print("新输出", flush=True)
            """,
        )
        runner = self._runner()
        runner.start(first, ANDROID_DEVICE)
        first_result, first_lines = self._collect_output(runner)
        self.assertEqual(first_lines, ["旧输出"])
        self.assertTrue(first_result.succeeded)
        self.assertEqual(runner.dropped_output_lines, 0)

        runner.start(second, IOS_DEVICE)

        self.assertIsNone(runner.poll_result())
        self.assertEqual(runner.drain_output(), [])
        self.assertEqual(runner.dropped_output_lines, 0)
        self.assertEqual(runner.device, IOS_DEVICE)
        self.assertEqual(runner.script_path, second.resolve())

        second_result, second_lines = self._collect_output(runner)
        self.assertEqual(second_lines, ["新输出"])
        self.assertTrue(second_result.succeeded)
        self.assertEqual(second_result.device_platform, "ios")
        self.assertEqual(second_result.script_name, "second.py")
        self.assertIsNot(first_result, second_result)

    def test_start_rejects_invalid_script(self) -> None:
        runner = self._runner()
        with self.assertRaisesRegex(RuntimeError, "请选择有效的自动化脚本文件。"):
            runner.start(self.root / "missing.py", ANDROID_DEVICE)
        self.assertFalse(runner.running)
        self.assertIsNone(runner.device)
        self.assertIsNone(runner.script_path)
        self.assertIsNone(runner.poll_result())

    def test_script_receives_device_environment_variables(self) -> None:
        script = _write_script(
            self.root,
            "environment.py",
            """
            import json
            import os
            keys = [
                "PHONE_DEVICE_PLATFORM",
                "PHONE_DEVICE_ID",
                "PHONE_DEVICE_NAME",
                "PHONE_DEVICE_SERIAL",
                "ANDROID_SERIAL",
                "PHONE_DEVICE_UDID",
                "UDID",
                "PYTHONUNBUFFERED",
                "PYTHONIOENCODING",
                "PHONE_MEDIA_AUTOMATION_CONTROL",
            ]
            print(json.dumps({key: os.environ.get(key, "") for key in keys}), flush=True)
            """,
        )
        keys = (
            "PHONE_DEVICE_PLATFORM",
            "PHONE_DEVICE_ID",
            "PHONE_DEVICE_NAME",
            "PHONE_DEVICE_SERIAL",
            "ANDROID_SERIAL",
            "PHONE_DEVICE_UDID",
            "UDID",
            "PYTHONUNBUFFERED",
            "PYTHONIOENCODING",
            "PHONE_MEDIA_AUTOMATION_CONTROL",
        )
        cases = (
            (
                ANDROID_DEVICE,
                {
                    "PHONE_DEVICE_PLATFORM": "android",
                    "PHONE_DEVICE_ID": ANDROID_DEVICE.identifier,
                    "PHONE_DEVICE_NAME": ANDROID_DEVICE.name,
                    "PHONE_DEVICE_SERIAL": ANDROID_DEVICE.identifier,
                    "ANDROID_SERIAL": ANDROID_DEVICE.identifier,
                    "PYTHONUNBUFFERED": "1",
                    "PYTHONIOENCODING": "utf-8",
                    "PHONE_MEDIA_AUTOMATION_CONTROL": "1",
                },
            ),
            (
                IOS_DEVICE,
                {
                    "PHONE_DEVICE_PLATFORM": "ios",
                    "PHONE_DEVICE_ID": IOS_DEVICE.identifier,
                    "PHONE_DEVICE_NAME": IOS_DEVICE.name,
                    "PHONE_DEVICE_UDID": IOS_DEVICE.identifier,
                    "UDID": IOS_DEVICE.identifier,
                    "PYTHONUNBUFFERED": "1",
                    "PYTHONIOENCODING": "utf-8",
                    "PHONE_MEDIA_AUTOMATION_CONTROL": "1",
                },
            ),
        )
        for device, overrides in cases:
            with self.subTest(platform=device.platform):
                expected = {key: os.environ.get(key, "") for key in keys}
                expected.update(overrides)
                runner = self._runner()
                runner.start(script, device)
                result, lines = self._collect_output(runner)
                self.assertEqual(result.returncode, 0)
                self.assertEqual(len(lines), 1)
                self.assertEqual(json.loads(lines[0]), expected)


class NextSignalTests(RunnerTestBase):
    def test_marker_waits_for_next_and_continues(self) -> None:
        script = _write_script(
            self.root,
            "next.py",
            """
            import sys
            print("等待下一步：打开历史浏览", flush=True)
            print("@@PMD_NEXT@@", flush=True)
            print("@@PMD_NEXT@@", flush=True)
            print("标记后的普通行", flush=True)
            line = sys.stdin.readline()
            print("继续：" + line.strip(), flush=True)
            """,
        )
        runner = self._runner()
        runner.start(script, ANDROID_DEVICE)
        lines: list[str] = []

        def ready() -> bool:
            lines.extend(runner.drain_output())
            return runner.awaiting_next and "标记后的普通行" in lines

        self._wait_until(ready)
        self.assertEqual(lines, ["等待下一步：打开历史浏览", "标记后的普通行"])
        self.assertNotIn(backend.NEXT_SIGNAL_MARKER, lines)

        self.assertTrue(runner.signal_next())
        self.assertFalse(runner.awaiting_next)
        # 同一轮等待状态已消费，重复 signal_next 不能重复写入。
        self.assertFalse(runner.signal_next())

        result = self._wait_for_result(runner)
        lines.extend(runner.drain_output())
        self.assertEqual(
            lines,
            ["等待下一步：打开历史浏览", "标记后的普通行", "继续：next"],
        )
        self.assertEqual(result.returncode, 0)
        self.assertTrue(result.succeeded)
        self.assertFalse(runner.awaiting_next)

    def test_marker_exit_without_signal_clears_awaiting_next(self) -> None:
        script = _write_script(
            self.root,
            "marker_exit.py",
            """
            print("@@PMD_NEXT@@", flush=True)
            """,
        )
        runner = self._runner()
        runner.start(script, ANDROID_DEVICE)
        result, lines = self._collect_output(runner)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(lines, [])
        self.assertFalse(runner.awaiting_next)

    def test_stop_waiting_script_clears_state_and_closes_stdin(self) -> None:
        script = _write_script(
            self.root,
            "wait_forever.py",
            """
            import sys
            import time
            print("@@PMD_NEXT@@", flush=True)
            sys.stdin.readline()
            time.sleep(30.0)
            """,
        )
        runner = self._runner()
        runner.start(script, ANDROID_DEVICE)
        self._wait_until(lambda: runner.awaiting_next)
        process = runner._process
        self.assertIsNotNone(process)
        assert process is not None
        self.assertIsNotNone(process.stdin)
        self.assertFalse(process.stdin.closed)

        runner.stop()

        self.assertFalse(runner.awaiting_next)
        self.assertTrue(process.stdin.closed)
        self.assertIsNone(runner._stdin)
        result = runner.poll_result()
        self.assertIsNotNone(result)
        assert result is not None
        self.assertTrue(result.stopped)
        self.assertFalse(runner.signal_next())

    def test_signal_next_requires_running_awaiting_script(self) -> None:
        idle = self._runner()
        self.assertFalse(idle.awaiting_next)
        self.assertFalse(idle.signal_next())

        script = _write_script(
            self.root,
            "sleep.py",
            """
            import time
            print("没有等待下一步", flush=True)
            time.sleep(30.0)
            """,
        )
        runner = self._runner()
        runner.start(script, ANDROID_DEVICE)
        try:
            self._wait_for_output(runner)
            self.assertTrue(runner.running)
            self.assertFalse(runner.awaiting_next)
            self.assertFalse(runner.signal_next())
        finally:
            runner.stop()
        self.assertFalse(runner.awaiting_next)
        self.assertFalse(runner.signal_next())

    def test_signal_next_writes_next_command_once(self) -> None:
        stdin = io.StringIO()
        process = _FakeProcess(stdin=stdin, alive=True)
        runner = self._runner()
        runner._process = process  # type: ignore[assignment]
        runner._generation = 1
        runner._stdin = stdin
        runner._awaiting_next = True

        self.assertTrue(runner.signal_next())
        self.assertEqual(stdin.getvalue(), "next\n")
        self.assertFalse(runner.awaiting_next)
        self.assertFalse(runner.signal_next())
        self.assertEqual(stdin.getvalue(), "next\n")

    def test_signal_next_write_failure_is_contained(self) -> None:
        class _BrokenStdin:
            def __init__(self, error: Exception) -> None:
                self.error = error
                self.closed = False
                self.writes: list[str] = []

            def write(self, text: str) -> int:
                self.writes.append(text)
                raise self.error

            def flush(self) -> None:
                pass

            def close(self) -> None:
                self.closed = True

        errors: tuple[Exception, ...] = (
            BrokenPipeError("closed"),
            OSError("write failed"),
            ValueError("I/O operation on closed file"),
        )
        for error in errors:
            with self.subTest(error=type(error).__name__):
                stdin = _BrokenStdin(error)
                process = _FakeProcess(stdin=stdin, alive=True)
                runner = self._runner()
                runner._process = process  # type: ignore[assignment]
                runner._generation = 1
                runner._stdin = stdin
                runner._awaiting_next = True

                self.assertFalse(runner.signal_next())
                self.assertFalse(runner.awaiting_next)
                self.assertIsNone(runner._stdin)
                self.assertTrue(stdin.closed)
                self.assertEqual(stdin.writes, ["next\n"])

    def test_signal_next_flush_failure_is_contained(self) -> None:
        class _FlushFailsStdin:
            def __init__(self) -> None:
                self.closed = False

            def write(self, text: str) -> int:
                return len(text)

            def flush(self) -> None:
                raise BrokenPipeError("flush failed")

            def close(self) -> None:
                self.closed = True

        stdin = _FlushFailsStdin()
        process = _FakeProcess(stdin=stdin, alive=True)
        runner = self._runner()
        runner._process = process  # type: ignore[assignment]
        runner._generation = 1
        runner._stdin = stdin
        runner._awaiting_next = True

        self.assertFalse(runner.signal_next())
        self.assertFalse(runner.awaiting_next)
        self.assertTrue(stdin.closed)

    def test_reader_loop_intercepts_only_exact_marker_lines(self) -> None:
        stream = io.StringIO(
            "之前\n@@PMD_NEXT@@\n@@PMD_NEXT@@ extra\n前缀 @@PMD_NEXT@@ 后缀\n之后\n"
        )
        process = _FakeProcess(stdout=stream)
        runner = self._runner()
        runner._process = process  # type: ignore[assignment]
        runner._generation = 1

        runner._reader_loop(
            process,  # type: ignore[arg-type]
            1,
            "fake.py",
            ANDROID_DEVICE,
            time.time(),
        )

        self.assertEqual(
            runner.drain_output(),
            ["之前", "@@PMD_NEXT@@ extra", "前缀 @@PMD_NEXT@@ 后缀", "之后"],
        )
        self.assertFalse(runner.awaiting_next)


if __name__ == "__main__":
    unittest.main()

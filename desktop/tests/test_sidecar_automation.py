"""desktop/python/sidecar.py 自动化脚本（automation.*）的协议与真实设备测试。

运行：
    python3 -m unittest discover -s desktop/tests

测试分两层：
1. 协议与参数校验（不需要连接手机）：真实启动 sidecar 子进程，通过 stdin/stdout
   JSON Lines 收发帧，验证脚本校验、中文错误、空闲停止、协议版本与契约同步；
2. 真实设备集成（需要一台真实 iPhone 或 Android）：调用 sidecar 的
   automation.run / automation.stop，运行真实脚本并核对流式输出、环境变量注入、
   退出码、停止整棵进程树、事件隐私与应用退出清理。没有真实设备时整类跳过，
   不伪造任何设备数据。

测试脚本只写入系统临时目录并自动删除，不写入用户日志，也不打印设备 ID。
"""
from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SIDECAR_PATH = REPO_ROOT / "desktop" / "python" / "sidecar.py"
CONTRACT_PATH = REPO_ROOT / "desktop" / "src" / "shared" / "contract.ts"
DEVICE_INFO_SCRIPT = REPO_ROOT / "examples" / "automation" / "device_info.py"

sys.path.insert(0, str(REPO_ROOT / "desktop" / "python"))
sys.path.insert(0, str(REPO_ROOT))

import sidecar  # noqa: E402
import automation_backend  # noqa: E402

INVALID_SCRIPT_MESSAGE = "请选择有效的自动化脚本文件。"
UNKNOWN_DEVICE_MESSAGE = "该设备已经断开，请刷新设备列表。"
DUPLICATE_RUN_MESSAGE = "已有自动化脚本正在运行，请先停止或等待结束。"
TERMINAL_STATUSES = ("succeeded", "failed", "stopped")


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _wait_pids_gone(pids: list[int], timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not any(_pid_alive(pid) for pid in pids):
            return True
        time.sleep(0.1)
    return not any(_pid_alive(pid) for pid in pids)


class FrameReader:
    """后台线程把 sidecar stdout 的 JSON Lines 推进队列，避免测试无限等待。"""

    def __init__(self, stream) -> None:
        self._stream = stream
        self._queue: queue.Queue[bytes] = queue.Queue()
        self._thread = threading.Thread(target=self._pump, name="sidecar-out", daemon=True)
        self._thread.start()

    def _pump(self) -> None:
        while True:
            line = self._stream.readline()
            if not line:
                self._queue.put(b"")
                return
            self._queue.put(line)

    def read(self, timeout: float) -> dict:
        raw = self._queue.get(timeout=timeout)
        if not raw:
            raise TimeoutError("sidecar 已退出，等待响应帧失败。")
        return json.loads(raw.decode("utf-8"))


class SidecarHarness:
    """真实 sidecar 子进程 + JSON Lines 客户端。"""

    def __init__(self) -> None:
        environment = dict(os.environ)
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        environment.pop("PHONE_MEDIA_SIDECAR_DEBUG", None)
        self.process = subprocess.Popen(
            [sys.executable, str(SIDECAR_PATH)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(REPO_ROOT),
            env=environment,
        )
        assert self.process.stdin is not None and self.process.stdout is not None
        assert self.process.stderr is not None
        self.reader = FrameReader(self.process.stdout)
        self._next_id = 0
        self.frames: list[tuple[float, dict]] = []
        self._cursor = 0
        self._stderr_lines: list[str] = []
        self._stderr_lock = threading.Lock()
        self._stderr_thread = threading.Thread(
            target=self._pump_stderr, name="sidecar-err", daemon=True
        )
        self._stderr_thread.start()

    def _pump_stderr(self) -> None:
        stream = self.process.stderr
        if stream is None:
            return
        while True:
            line = stream.readline()
            if not line:
                return
            with self._stderr_lock:
                if len(self._stderr_lines) < 4096:
                    self._stderr_lines.append(line.decode("utf-8", "replace"))

    def stderr_lines(self) -> list[str]:
        with self._stderr_lock:
            return list(self._stderr_lines)

    def _send(self, payload: dict) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        self.process.stdin.flush()

    def _record(self, frame: dict) -> dict:
        self.frames.append((time.monotonic(), frame))
        return frame

    def _read_new(self, timeout: float) -> tuple[float, dict]:
        arrived_at = time.monotonic()
        frame = self.reader.read(timeout)
        self.frames.append((arrived_at, frame))
        return arrived_at, frame

    def request(self, method: str, params: dict | None = None, timeout: float = 120.0) -> dict:
        self._next_id += 1
        request_id = self._next_id
        self._send({"id": request_id, "method": method, "params": params or {}})
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("等待 sidecar 响应超时：" + method)
            _arrived_at, frame = self._read_new(remaining)
            if frame.get("id") == request_id:
                return frame

    def _scan_recorded(self, predicate) -> dict | None:
        while self._cursor < len(self.frames):
            _arrived_at, frame = self.frames[self._cursor]
            self._cursor += 1
            if predicate(frame):
                return frame
        return None

    def wait_frame(self, predicate, timeout: float = 60.0, description: str = "") -> dict:
        recorded = self._scan_recorded(predicate)
        if recorded is not None:
            return recorded
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("等待 sidecar 事件超时：" + (description or repr(predicate)))
            _arrived_at, frame = self._read_new(remaining)
            # 读到的帧已经检查过，游标必须越过它，避免下一次扫描重复匹配旧事件。
            self._cursor = len(self.frames)
            if predicate(frame):
                return frame

    def log_lines(self) -> list[tuple[float, int, str]]:
        """返回累计收到的 automation.log 行：(到达时间, seq, 行文本)。"""

        lines: list[tuple[float, int, str]] = []
        for arrived_at, frame in self.frames:
            if frame.get("event") != sidecar.AUTOMATION_LOG_EVENT:
                continue
            data = frame.get("data") or {}
            lines.append((arrived_at, int(data.get("seq", 0)), str(data.get("line", ""))))
        return lines

    def log_frames(self) -> list[dict]:
        return [
            frame["data"]
            for _arrived_at, frame in self.frames
            if frame.get("event") == sidecar.AUTOMATION_LOG_EVENT
        ]

    def state_events(self) -> list[dict]:
        return [
            frame["data"]
            for _arrived_at, frame in self.frames
            if frame.get("event") == sidecar.AUTOMATION_STATE_EVENT
        ]

    def automation_events(self) -> list[dict]:
        return [
            frame
            for _arrived_at, frame in self.frames
            if isinstance(frame.get("event"), str) and frame["event"].startswith("automation.")
        ]

    def wait_terminal_state(self, timeout: float = 120.0, after_ms: float = 0.0) -> dict:
        def is_current_terminal(item: dict) -> bool:
            if item.get("event") != sidecar.AUTOMATION_STATE_EVENT:
                return False
            data = item.get("data") or {}
            if str(data.get("status")) not in TERMINAL_STATUSES:
                return False
            # finishedAt 是本次运行结束的 unix 毫秒时间；用它排除上一个用例
            # 遗留在帧序列里的旧终态，避免跨用例串帧。
            return after_ms <= 0 or float(data.get("finishedAt") or 0) >= after_ms

        frame = self.wait_frame(
            is_current_terminal,
            timeout=timeout,
            description="自动化脚本结束状态",
        )
        return frame["data"]

    def close(self) -> None:
        process = self.process
        if process.poll() is not None:
            return
        try:
            self.request("shutdown", timeout=10.0)
        except Exception:
            pass
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def _write_script(directory: Path, name: str, body: str) -> Path:
    path = directory / name
    path.write_text(body, encoding="utf-8")
    return path


def _parse_pid_line(lines: list[str], prefix: str) -> int | None:
    for line in lines:
        match = re.match(r"^" + re.escape(prefix) + r"=(\d+)$", line)
        if match:
            return int(match.group(1))
    return None


def _redact(text: str, identifier: str) -> str:
    if not identifier:
        return text
    return text.replace(identifier, "<设备 ID 已隐藏>")


class SidecarAutomationValidationTests(unittest.TestCase):
    """不需要真实设备的参数校验与协议测试；每个用例独立启动 sidecar。"""

    def setUp(self) -> None:
        self.harness = SidecarHarness()

    def tearDown(self) -> None:
        self.harness.close()

    def test_protocol_version_bumped_to_21(self) -> None:
        self.assertEqual(sidecar.SIDECAR_PROTOCOL, 21)
        response = self.harness.request("ping", timeout=60.0)
        self.assertNotIn("error", response)
        self.assertEqual(response["result"]["protocol"], 21)

    def test_contract_sidecar_methods_are_all_registered(self) -> None:
        text = CONTRACT_PATH.read_text(encoding="utf-8")
        block = text.split("SIDECAR_METHODS = {", 1)[1].split("} as const", 1)[0]
        methods = re.findall(r'"([a-z][a-z0-9._-]+)"', block)
        self.assertGreaterEqual(len(methods), 9)
        for method in methods:
            self.assertIn(method, sidecar.HANDLERS, "契约方法未在 sidecar 注册：" + method)

    def test_stop_when_idle_returns_idle_state(self) -> None:
        response = self.harness.request("automation.stop", timeout=30.0)
        self.assertNotIn("error", response)
        state = response["result"]
        self.assertEqual(state["status"], "idle")
        self.assertIsNone(state["device"])
        self.assertIsNone(state["exitCode"])

    def test_run_rejects_missing_script_file(self) -> None:
        response = self.harness.request(
            "automation.run",
            {"scriptPath": "/nonexistent/device_info_does_not_exist.py", "deviceKey": "unknown"},
            timeout=30.0,
        )
        self.assertNotIn("result", response)
        self.assertEqual(response["error"]["code"], "backend_error")
        self.assertEqual(response["error"]["message"], INVALID_SCRIPT_MESSAGE)
        self.assertEqual(self.harness.automation_events(), [])

    def test_run_rejects_directory_as_script(self) -> None:
        with tempfile.TemporaryDirectory() as raw_directory:
            response = self.harness.request(
                "automation.run",
                {"scriptPath": raw_directory, "deviceKey": "unknown"},
                timeout=30.0,
            )
        self.assertEqual(response["error"]["message"], INVALID_SCRIPT_MESSAGE)

    def test_run_rejects_unsupported_suffix(self) -> None:
        with tempfile.TemporaryDirectory() as raw_directory:
            script = _write_script(Path(raw_directory), "probe.txt", "print('hello')\n")
            response = self.harness.request(
                "automation.run",
                {"scriptPath": str(script), "deviceKey": "unknown"},
                timeout=30.0,
            )
        self.assertNotIn("result", response)
        message = response["error"]["message"]
        self.assertTrue(message.startswith("当前系统不支持 .txt 脚本，可用类型："))
        supported = "、".join(automation_backend.supported_script_suffixes())
        self.assertTrue(message.endswith(supported))
        self.assertEqual(self.harness.automation_events(), [])

    def test_run_rejects_non_string_params(self) -> None:
        response = self.harness.request(
            "automation.run", {"scriptPath": 123, "deviceKey": "unknown"}, timeout=30.0
        )
        self.assertEqual(response["error"]["message"], "脚本参数不正确。")
        response = self.harness.request(
            "automation.run",
            {"scriptPath": str(DEVICE_INFO_SCRIPT), "deviceKey": 123},
            timeout=30.0,
        )
        self.assertEqual(response["error"]["message"], "设备参数不正确。")
        response = self.harness.request(
            "automation.run",
            {"scriptPath": str(DEVICE_INFO_SCRIPT), "deviceKey": "unknown", "goodsIds": 123},
            timeout=30.0,
        )
        self.assertEqual(response["error"]["message"], "goodsId 参数不正确。")

    def test_run_unknown_device_reports_chinese_error_without_events(self) -> None:
        response = self.harness.request(
            "automation.run",
            {"scriptPath": str(DEVICE_INFO_SCRIPT), "deviceKey": "not-a-real-device-key"},
            timeout=120.0,
        )
        self.assertNotIn("result", response)
        self.assertEqual(response["error"]["message"], UNKNOWN_DEVICE_MESSAGE)
        self.assertEqual(self.harness.automation_events(), [])


class _RealDeviceCase(unittest.TestCase):
    """需要真实 iPhone / Android 的集成测试基类；无设备时跳过。"""

    harness: SidecarHarness
    device: dict

    @classmethod
    def setUpClass(cls) -> None:
        cls.harness = SidecarHarness()
        response = cls.harness.request("devices.refresh", timeout=120.0)
        if "error" in response:
            cls.harness.close()
            raise unittest.SkipTest("读取真实设备失败，跳过真实设备用例。")
        devices = response["result"].get("devices") or []
        supported = [device for device in devices if device.get("kind") in {"iphone", "android"}]
        if not supported:
            cls.harness.close()
            raise unittest.SkipTest(
                "当前没有可运行自动化脚本的 Android/iPhone 真实设备，跳过真实设备用例。"
            )
        cls.device = supported[0]

    @classmethod
    def tearDownClass(cls) -> None:
        cls.harness.close()

    def setUp(self) -> None:
        # 保证上一用例没有遗留运行中的脚本（异常退出时兜底）。
        stop_response = self.harness.request("automation.stop", timeout=60.0)
        state = stop_response.get("result") or {}
        if state.get("status") in ("running", "stopping"):
            self.harness.wait_terminal_state(timeout=30.0)

    def _expected_platform(self) -> str:
        return "ios" if self.device["kind"] == "iphone" else "android"

    def _start_run(self, script: Path) -> dict:
        # 每个用例只统计本次运行产生的日志，避免共享 sidecar 的历史输出干扰断言。
        self._log_offset = len(self.harness.log_lines())
        self._run_started_ms = time.time() * 1000.0
        response = self.harness.request(
            "automation.run",
            {"scriptPath": str(script), "deviceKey": self.device["key"]},
            timeout=60.0,
        )
        self.assertNotIn("error", response, "启动真实脚本失败。")
        result = response["result"]
        self.assertEqual(result["status"], "running")
        return result

    def _wait_terminal(self, timeout: float = 120.0) -> dict:
        """等待本次 _start_run 启动的脚本进入终态，过滤上一个用例遗留的旧终态。"""

        return self.harness.wait_terminal_state(
            timeout=timeout,
            after_ms=getattr(self, "_run_started_ms", 0.0),
        )

    def _log_text_lines(self) -> list[str]:
        offset = getattr(self, "_log_offset", 0)
        return [line for _arrived_at, _seq, line in self.harness.log_lines()[offset:]]

    def _wait_log(self, predicate, timeout: float = 60.0) -> str:
        frame = self.harness.wait_frame(
            lambda item: item.get("event") == sidecar.AUTOMATION_LOG_EVENT
            and predicate(str((item.get("data") or {}).get("line", ""))),
            timeout=timeout,
            description="自动化脚本输出行",
        )
        return str(frame["data"]["line"])

    def _assert_no_device_identifier(self) -> None:
        identifier = str(self.device["identifier"])
        state_text = json.dumps(self.harness.state_events(), ensure_ascii=False)
        self.assertNotIn(identifier, state_text, "自动化状态事件泄露了设备 ID。")
        stderr_text = "".join(self.harness.stderr_lines())
        self.assertNotIn(identifier, stderr_text, "sidecar 日志泄露了设备 ID。")


class SidecarAutomationRealDeviceTests(_RealDeviceCase):
    def test_run_streams_output_and_injects_real_env(self) -> None:
        probe = """
import json
import os
import sys
import time

print("PROBE_START", flush=True)
print(json.dumps({key: os.environ.get(key) for key in (
    "PHONE_DEVICE_PLATFORM",
    "PHONE_DEVICE_ID",
    "PHONE_DEVICE_NAME",
    "PHONE_DEVICE_SERIAL",
    "ANDROID_SERIAL",
    "PHONE_DEVICE_UDID",
    "UDID",
    "PYTHONUNBUFFERED",
    "PYTHONIOENCODING",
)}, ensure_ascii=False), flush=True)
print("CWD=" + os.getcwd(), flush=True)
print("PYTHON_EXECUTABLE=" + sys.executable, flush=True)
time.sleep(1.0)
print("PROBE_STREAMED_AFTER_SLEEP", flush=True)
time.sleep(0.3)
print("PROBE_DONE", flush=True)
"""
        with tempfile.TemporaryDirectory() as raw_directory:
            directory = Path(raw_directory).resolve()
            script = _write_script(directory, "env_probe.py", probe)
            self._start_run(script)
            first_line_at = None
            streamed_line_at = None
            final_state = None
            final_at = None
            run_started_ms = getattr(self, "_run_started_ms", 0.0)

            def is_log_or_current_terminal(item: dict) -> bool:
                if item.get("event") == sidecar.AUTOMATION_LOG_EVENT:
                    return True
                if item.get("event") != sidecar.AUTOMATION_STATE_EVENT:
                    return False
                data = item.get("data") or {}
                if str(data.get("status")) not in TERMINAL_STATUSES:
                    return False
                return run_started_ms <= 0 or float(data.get("finishedAt") or 0) >= run_started_ms

            deadline = time.monotonic() + 120.0
            while time.monotonic() < deadline:
                frame = self.harness.wait_frame(
                    is_log_or_current_terminal,
                    timeout=max(0.1, deadline - time.monotonic()),
                )
                if frame.get("event") == sidecar.AUTOMATION_LOG_EVENT:
                    line = str(frame["data"]["line"])
                    if line == "PROBE_START" and first_line_at is None:
                        first_line_at = time.monotonic()
                    if line == "PROBE_STREAMED_AFTER_SLEEP":
                        streamed_line_at = time.monotonic()
                else:
                    final_state = frame["data"]
                    final_at = time.monotonic()
                    break
        self.assertIsNotNone(final_state, "等待真实脚本结束超时。")
        self.assertEqual(final_state["status"], "succeeded")
        self.assertEqual(final_state["exitCode"], 0)
        self.assertIsNotNone(first_line_at)
        self.assertIsNotNone(streamed_line_at)
        self.assertIsNotNone(final_at)
        # 脚本睡眠 1 秒前打印的第一行必须早于结束事件到达，证明是真流式输出。
        self.assertLess(first_line_at, final_at - 0.8)
        logs = self._log_text_lines()
        self.assertIn("PROBE_DONE", logs)
        payload_line = next(
            (line for line in logs if line.startswith("{") and '"PHONE_DEVICE_PLATFORM"' in line),
            None,
        )
        self.assertIsNotNone(payload_line, "没有收到脚本打印的环境变量 JSON。")
        values = json.loads(payload_line)
        self.assertEqual(values.get("PHONE_DEVICE_PLATFORM"), self._expected_platform())
        self.assertEqual(values.get("PHONE_DEVICE_ID"), str(self.device["identifier"]))
        self.assertEqual(values.get("PHONE_DEVICE_NAME"), str(self.device["name"]))
        self.assertEqual(values.get("PYTHONUNBUFFERED"), "1")
        self.assertEqual(values.get("PYTHONIOENCODING"), "utf-8")
        if self.device["kind"] == "iphone":
            self.assertEqual(values.get("PHONE_DEVICE_UDID"), str(self.device["identifier"]))
            self.assertEqual(values.get("UDID"), str(self.device["identifier"]))
        else:
            self.assertEqual(values.get("PHONE_DEVICE_SERIAL"), str(self.device["identifier"]))
            self.assertEqual(values.get("ANDROID_SERIAL"), str(self.device["identifier"]))
        cwd_line = next(line for line in logs if line.startswith("CWD="))
        self.assertEqual(Path(cwd_line.split("=", 1)[1]).resolve(), script.parent)
        executable_line = next(line for line in logs if line.startswith("PYTHON_EXECUTABLE="))
        self.assertEqual(
            Path(executable_line.split("=", 1)[1]).resolve(), Path(sys.executable).resolve()
        )
        for data in self.harness.log_frames():
            self.assertIsInstance(data.get("seq"), int)
            self.assertEqual(data.get("stream"), "stdout")
            self.assertIsInstance(data.get("line"), str)
        self._assert_no_device_identifier()

    def test_nonzero_exit_code_reports_failed_state(self) -> None:
        code = """
import sys
print("ABOUT_TO_FAIL", flush=True)
sys.exit(3)
"""
        with tempfile.TemporaryDirectory() as raw_directory:
            script = _write_script(Path(raw_directory).resolve(), "fail_probe.py", code)
            self._start_run(script)
            state = self._wait_terminal(timeout=60.0)
        self.assertEqual(state["status"], "failed")
        self.assertEqual(state["exitCode"], 3)
        self.assertIn("退出码 3", str(state["error"]))
        self.assertIn("ABOUT_TO_FAIL", self._log_text_lines())
        self._assert_no_device_identifier()

    def test_stop_kills_root_and_child_processes(self) -> None:
        probe = """
import os
import subprocess
import sys
import time

child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
print("ROOT_PID=" + str(os.getpid()), flush=True)
print("CHILD_PID=" + str(child.pid), flush=True)
index = 0
while True:
    index += 1
    print("STOP_TICK_" + str(index), flush=True)
    time.sleep(0.2)
"""
        root_pid = None
        child_pid = None
        with tempfile.TemporaryDirectory() as raw_directory:
            script = _write_script(Path(raw_directory).resolve(), "stop_probe.py", probe)
            self._start_run(script)
            deadline = time.monotonic() + 60.0
            while time.monotonic() < deadline and (root_pid is None or child_pid is None):
                line = self._wait_log(lambda value: value.startswith(("ROOT_PID=", "CHILD_PID=")))
                if line.startswith("ROOT_PID="):
                    root_pid = int(line.split("=", 1)[1])
                elif line.startswith("CHILD_PID="):
                    child_pid = int(line.split("=", 1)[1])
            self.assertIsNotNone(root_pid, "没有拿到脚本根进程 PID。")
            self.assertIsNotNone(child_pid, "没有拿到脚本子进程 PID。")
            self.assertTrue(_pid_alive(root_pid))
            self.assertTrue(_pid_alive(child_pid))
            stop_response = self.harness.request("automation.stop", timeout=60.0)
            self.assertNotIn("error", stop_response)
            state = self._wait_terminal(timeout=60.0)
        self.assertEqual(state["status"], "stopped")
        self.assertIsNone(state["error"])
        self.assertTrue(_wait_pids_gone([root_pid, child_pid], timeout=10.0), "停止后仍有残留脚本进程。")
        self._assert_no_device_identifier()

    def test_duplicate_run_while_running_is_rejected(self) -> None:
        probe = """
import time
print("LONG_RUNNING_START", flush=True)
time.sleep(4.0)
print("LONG_RUNNING_END", flush=True)
"""
        with tempfile.TemporaryDirectory() as raw_directory:
            script = _write_script(Path(raw_directory).resolve(), "long_probe.py", probe)
            self._start_run(script)
            self._wait_log(lambda value: value == "LONG_RUNNING_START")
            response = self.harness.request(
                "automation.run",
                {"scriptPath": str(script), "deviceKey": self.device["key"]},
                timeout=30.0,
            )
            self.assertNotIn("result", response)
            self.assertEqual(response["error"]["message"], DUPLICATE_RUN_MESSAGE)
            self.harness.request("automation.stop", timeout=60.0)
            self._wait_terminal(timeout=60.0)

    def test_long_line_truncated_at_4000_plus_ellipsis(self) -> None:
        probe = """
print("LONG_LINE_START" + "A" * 5000 + "LONG_LINE_END", flush=True)
print("AFTER_LONG_LINE", flush=True)
"""
        with tempfile.TemporaryDirectory() as raw_directory:
            script = _write_script(Path(raw_directory).resolve(), "long_line_probe.py", probe)
            self._start_run(script)
            state = self._wait_terminal(timeout=120.0)
        self.assertEqual(state["status"], "succeeded")
        self.assertEqual(state["exitCode"], 0)
        logs = self._log_text_lines()
        prefix = "LONG_LINE_START"
        expected_long = prefix + "A" * (4000 - len(prefix)) + "…"
        self.assertEqual(logs, [expected_long, "AFTER_LONG_LINE"])
        self.assertEqual(len(logs[0]), 4001, "单行输出应为 4000 字符 + 省略号。")
        self.assertNotIn("LONG_LINE_END", logs[0], "超长行截断后不应保留尾部内容。")

    def test_output_flood_reports_dropped_lines_without_losing_bound(self) -> None:
        probe = """
for index in range(1, 2001):
    print("flood line " + str(index), flush=True)
"""
        with tempfile.TemporaryDirectory() as raw_directory:
            script = _write_script(Path(raw_directory).resolve(), "flood_probe.py", probe)
            self._start_run(script)
            state = self._wait_terminal(timeout=120.0)
        self.assertEqual(state["status"], "succeeded")
        logs = self._log_text_lines()
        notices = [line for line in logs if line.startswith("（输出过快，已省略")]
        data_lines = [line for line in logs if not line.startswith("（输出过快，已省略")]
        dropped = 0
        if notices:
            self.assertEqual(len(notices), 1, "丢弃提示只应有一条。")
            match = re.fullmatch(r"（输出过快，已省略 (\d+) 行）", notices[0])
            self.assertIsNotNone(match, "丢弃提示格式不正确：" + notices[0])
            dropped = int(match.group(1))
            self.assertGreater(dropped, 0)
        self.assertFalse(any(len(line) > 4001 for line in logs))
        # 后端待取缓冲有界：收到的数据行 + 丢弃行数必须等于脚本实际输出的总行数。
        self.assertEqual(len(data_lines) + dropped, 2000)
        self.assertIn("flood line 2000", data_lines)

    def test_real_device_info_script_reports_real_device(self) -> None:
        self.assertTrue(DEVICE_INFO_SCRIPT.is_file(), "device_info.py 示例脚本不存在。")
        self._start_run(DEVICE_INFO_SCRIPT)
        state = self._wait_terminal(timeout=180.0)
        logs = self._log_text_lines()
        self.assertEqual(state["status"], "succeeded")
        self.assertEqual(state["exitCode"], 0)
        self.assertIn("== 自动化脚本目标设备 ==", logs)
        self.assertIn("完成：以上信息均来自真实命令输出。", logs)
        expected_platform_line = "平台（PHONE_DEVICE_PLATFORM）: " + self._expected_platform()
        self.assertIn(expected_platform_line, logs)
        if self.device["kind"] == "iphone":
            self.assertIn("-- 真实 libimobiledevice 查询 --", logs)
            self.assertTrue(any(line.startswith("机型标识") for line in logs))
            self.assertTrue(any(line.startswith("iOS 版本") for line in logs))
        else:
            self.assertIn("-- 真实 adb 查询 --", logs)
        self._assert_no_device_identifier()


class SidecarAutomationShutdownTests(_RealDeviceCase):
    def test_shutdown_stops_running_script_and_reaps_processes(self) -> None:
        probe = """
import os
import subprocess
import sys
import time

child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
print("ROOT_PID=" + str(os.getpid()), flush=True)
print("CHILD_PID=" + str(child.pid), flush=True)
while True:
    print("SHUTDOWN_TICK", flush=True)
    time.sleep(0.2)
"""
        harness = self.harness
        root_pid = None
        child_pid = None
        with tempfile.TemporaryDirectory() as raw_directory:
            script = _write_script(Path(raw_directory).resolve(), "shutdown_probe.py", probe)
            self._start_run(script)
            deadline = time.monotonic() + 60.0
            while time.monotonic() < deadline and (root_pid is None or child_pid is None):
                line = self._wait_log(lambda value: value.startswith(("ROOT_PID=", "CHILD_PID=")))
                if line.startswith("ROOT_PID="):
                    root_pid = int(line.split("=", 1)[1])
                elif line.startswith("CHILD_PID="):
                    child_pid = int(line.split("=", 1)[1])
            self.assertIsNotNone(root_pid, "没有拿到脚本根进程 PID。")
            self.assertIsNotNone(child_pid, "没有拿到脚本子进程 PID。")
            self.assertTrue(_pid_alive(root_pid))
            self.assertTrue(_pid_alive(child_pid))
            shutdown_response = harness.request("shutdown", timeout=30.0)
            self.assertNotIn("error", shutdown_response)
            try:
                harness.process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.fail("sidecar 收到 shutdown 后没有退出。")
        self.assertTrue(_wait_pids_gone([root_pid, child_pid], timeout=10.0), "应用退出后仍有残留脚本进程。")


if __name__ == "__main__":
    unittest.main()

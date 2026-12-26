"""Android 后台剪贴板同步：不投屏时用控制-only scrcpy 会话读取手机剪贴板。

与投屏会话的区别：视频、音频全部关闭，手机端不抓屏、不编码画面，只保留一条
scrcpy 控制 socket。主进程按需发送 GET_CLIPBOARD 读取纯文本，因此常驻的额外
开销很小。后台只读手机→电脑；2026-12-22 起主窗口手动粘贴时也经同一
控制通道写入并触发粘贴。协议依据 Genymobile/scrcpy v3.3.4（Apache-2.0）；
jar 使用与投屏相同的固定 SHA-256 校验。
"""
from __future__ import annotations

import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable

from android_control import AndroidControlChannel
from android_video import (
    SERVER_VERSION,
    _use_shell_v2_push,
    push_file_via_adbutils,
    push_file_via_shell_v2,
    scrcpy_server_path,
)
from mirror import MirrorError, _CREATION_FLAGS, _terminate_processes

CONNECT_DEADLINE_SECONDS = 10.0
ADB_TIMEOUT_SECONDS = 4.0
MAX_STDERR_LINES = 12


def _log(message: str) -> None:
    try:
        sys.stderr.write("[clipboard-watch] " + message + "\n")
        sys.stderr.flush()
    except (OSError, ValueError):
        pass


class AndroidClipboardWatch:
    """控制-only scrcpy 会话：读取 Android 剪贴板纯文本，手动粘贴时写入。"""

    def __init__(
        self,
        *,
        identifier: str,
        session_id: str,
        adb_path: str | None = None,
        log: Callable[[str], None] = _log,
    ) -> None:
        self.identifier = identifier
        self.session_id = session_id
        self._adb_path = adb_path
        self._log = log
        self._lock = threading.Lock()
        self._adb: str | None = None
        self._process: subprocess.Popen[bytes] | None = None
        self._forward_port: int | None = None
        self._remote_jar: str | None = None
        self._channel: AndroidControlChannel | None = None
        self._stderr_tail: deque[str] = deque(maxlen=MAX_STDERR_LINES)
        self._stop_event = threading.Event()
        self._started = False
        self._stopped = False

    @property
    def active(self) -> bool:
        channel = self._channel
        return (
            self._started
            and not self._stopped
            and channel is not None
            and not channel.closed
        )

    def start(self) -> None:
        if self._started:
            return
        server = scrcpy_server_path()
        if server is None:
            raise MirrorError("缺少 Android 剪贴板组件，请重新构建安装包。")
        adb = self._resolve_adb()
        if not adb:
            raise MirrorError("没有找到 adb，无法同步 Android 剪贴板。")
        self._adb = adb
        started_at = time.perf_counter()
        try:
            self._open_session(server)
        except BaseException:
            self._cleanup()
            raise
        self._started = True
        self._log("start done ms=%.1f" % ((time.perf_counter() - started_at) * 1000.0))

    def get_clipboard(self, *, copy: bool = False, timeout: float = 0.8) -> str | None:
        channel = self._channel
        if channel is None or channel.closed or self._stopped:
            raise MirrorError("Android 剪贴板通道已断开，请重新连接手机。")
        return channel.get_clipboard(copy=copy, timeout=timeout)

    def set_clipboard(self, text: str, *, paste: bool = False) -> None:
        """把电脑文字写进手机剪贴板；paste=True 时由 scrcpy 触发粘贴按键。"""
        channel = self._channel
        if channel is None or channel.closed or self._stopped:
            raise MirrorError("Android 剪贴板通道已断开，请重新连接手机。")
        channel.set_clipboard(text, paste=paste)

    def stop(self) -> None:
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
        self._stop_event.set()
        self._cleanup()
        self._log("stop")

    # ---------- 内部 ----------

    def _push_server(self, server: Path, *, use_shell_v2: bool | None = None) -> int:
        if not self._remote_jar:
            raise MirrorError("Android 剪贴板目标路径未初始化。")
        if use_shell_v2 is None:
            use_shell_v2 = _use_shell_v2_push()
        if use_shell_v2:
            return push_file_via_shell_v2(
                serial=self.identifier,
                local_path=server,
                remote_path=self._remote_jar,
                timeout=10.0,
                adb_path=self._adb,
                cancel_event=self._stop_event,
            )
        return push_file_via_adbutils(
            serial=self.identifier,
            local_path=server,
            remote_path=self._remote_jar,
            timeout=10.0,
            adb_path=self._adb,
        )

    def _open_session(self, server: Path) -> None:
        scid = secrets.randbits(31)
        self._remote_jar = f"/data/local/tmp/pmd-clipboard-{scid:08x}.jar"
        use_shell_v2 = _use_shell_v2_push()
        transport = "shell_v2" if use_shell_v2 else "adbutils"
        try:
            pushed_bytes = self._push_server(server, use_shell_v2=use_shell_v2)
            self._log(
                "push done transport=%s remoteJar=%s pushedBytes=%s"
                % (transport, self._remote_jar, pushed_bytes)
            )
        except MirrorError:
            self._remote_jar = None
            raise
        except Exception as exc:  # noqa: BLE001 - 统一脱敏记录推送错误并转为中文提示
            if type(exc).__name__ == "AdbOperationCancelled":
                self._log("push cancelled transport=%s" % transport)
                raise MirrorError("Android 剪贴板通道已停止。") from exc
            detail = self._sanitize(str(exc)).replace("\r", "\\r").replace("\n", "\\n")
            if len(detail) > 400:
                detail = detail[:400] + "…"
            self._log(
                "push failed transport=%s class=%s error=%s"
                % (transport, type(exc).__name__, detail or "-")
            )
            raise MirrorError("无法准备 Android 剪贴板组件，请重新确认 USB 调试授权。") from exc
        forwarded = self._run_adb("forward", "tcp:0", f"localabstract:scrcpy_{scid:08x}")
        if forwarded.returncode:
            self._log("forward failed rc=%s" % forwarded.returncode)
            raise MirrorError("无法建立 Android 剪贴板通道。")
        try:
            self._forward_port = int(forwarded.stdout.strip())
        except ValueError as exc:
            raise MirrorError("无法建立 Android 剪贴板通道。") from exc
        # video=false：scrcpy 不启动屏幕采集，只保留控制 socket；剪贴板读取
        # 不依赖画面，也不改变手机上的前台应用。
        arguments = [
            f"CLASSPATH={self._remote_jar}", "app_process", "/",
            "com.genymobile.scrcpy.Server", SERVER_VERSION,
            f"scid={scid:08x}", "log_level=warn", "tunnel_forward=true",
            "audio=false", "control=true", "clipboard_autosync=false",
            "power_on=false", "cleanup=false", "send_device_meta=false",
            "video=false",
        ]
        process = subprocess.Popen(
            [self._adb, "-s", self.identifier, "shell", shlex.join(arguments)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=_CREATION_FLAGS,
        )
        self._process = process
        threading.Thread(target=self._drain_server_log, args=(process,), daemon=True).start()
        self._channel = self._connect_control(process)

    def _connect_control(self, process: subprocess.Popen[bytes]) -> AndroidControlChannel:
        assert self._forward_port is not None
        deadline = time.monotonic() + CONNECT_DEADLINE_SECONDS
        last_error = ""
        while time.monotonic() < deadline:
            stream: socket.socket | None = None
            try:
                stream = socket.create_connection(("127.0.0.1", self._forward_port), timeout=0.5)
                stream.settimeout(2.0)
                # adb forward 先接受本机 TCP，设备端 abstract socket 就绪前会立刻
                # EOF；控制-only 会话同样先发一个 dummy 字节，读到它才算就绪。
                if stream.recv(1) == b"\x00":
                    return AndroidControlChannel(stream, lambda: (0, 0))
                last_error = "unexpected-dummy-byte"
            except (OSError, socket.timeout) as exc:
                last_error = type(exc).__name__
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
            if process.poll() is not None:
                break
            time.sleep(0.1)
        self._log(
            "connect failed lastError=%s server=%s"
            % (last_error or "-", self._stderr_message() or "-")
        )
        raise MirrorError("Android 剪贴板通道没有响应，请保持手机解锁后重试。")

    def _cleanup(self) -> None:
        channel, self._channel = self._channel, None
        if channel is not None:
            try:
                channel.close()
            except Exception:  # noqa: BLE001 - 清理阶段不掩盖原始错误
                pass
        process, self._process = self._process, None
        if process is not None:
            _terminate_processes([process])
        port, self._forward_port = self._forward_port, None
        jar, self._remote_jar = self._remote_jar, None
        for arguments in (
            ("forward", "--remove", f"tcp:{port}") if port else None,
            ("shell", "rm", "-f", jar) if jar else None,
        ):
            if arguments is None:
                continue
            try:
                self._run_adb(*arguments, timeout=2.0)
            except (OSError, subprocess.SubprocessError):
                pass

    def _run_adb(
        self, *arguments: str, timeout: float = ADB_TIMEOUT_SECONDS
    ) -> subprocess.CompletedProcess:
        if not self._adb:
            raise MirrorError("没有找到 adb，无法同步 Android 剪贴板。")
        return subprocess.run(
            [self._adb, "-s", self.identifier, *arguments],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
            creationflags=_CREATION_FLAGS,
        )

    def _resolve_adb(self) -> str | None:
        if self._adb_path:
            return self._adb_path
        return shutil.which("adb")

    def _drain_server_log(self, process: subprocess.Popen[bytes]) -> None:
        if process.stdout is None:
            return
        try:
            for line in process.stdout:
                text = line.decode("utf-8", "replace").strip()
                if text:
                    self._stderr_tail.append(self._sanitize(text))
        except (OSError, ValueError):
            pass

    def _stderr_message(self) -> str:
        return " | ".join(self._stderr_tail)

    def _sanitize(self, text: str) -> str:
        # 日志里不出现设备 ID；剪贴板内容从不进入日志。
        return text.replace(self.identifier, "<device>") if self.identifier else text

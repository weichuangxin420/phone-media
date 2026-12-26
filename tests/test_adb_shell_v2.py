"""adb_shell_v2 双工协议、取消、原子推送与 APK 安装回退的离线单元测试。"""
from __future__ import annotations

import hashlib
import os
import shlex
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import adb_shell_v2
from adb_shell_v2 import (
    AdbDeviceUnavailableError,
    AdbOperationCancelled,
    AdbShellCommandError,
    AdbShellV2UnsupportedError,
    AdbTransportError,
    CancelHandle,
    MAX_OUTPUT_BYTES,
    SHELL_V2_CLOSE_STDIN,
    SHELL_V2_EXIT,
    SHELL_V2_STDERR,
    SHELL_V2_STDIN,
    SHELL_V2_STDOUT,
    SHELL_V2_WINDOW_SIZE_CHANGE,
    ShellResult,
    ShellV2Client,
    _build_push_command,
    adb_server_host,
    adb_server_port,
    install_apk,
    push_file,
    should_use_shell_v2,
)


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    buf = bytearray()
    while len(buf) < size:
        chunk = sock.recv(size - len(buf))
        if not chunk:
            raise EOFError("peer closed")
        buf.extend(chunk)
    return bytes(buf)


def _recv_adb_request(sock: socket.socket) -> str:
    length = int(_recv_exact(sock, 4), 16)
    return _recv_exact(sock, length).decode("utf-8")


def _send_adb_fail(sock: socket.socket, message: str) -> None:
    payload = message.encode("utf-8")
    sock.sendall(b"FAIL" + f"{len(payload):04x}".encode("ascii") + payload)


def _send_frame(sock: socket.socket, frame_type: int, payload: bytes = b"") -> None:
    sock.sendall(struct.pack("<BI", frame_type, len(payload)) + payload)


def _send_frame_fragmented(sock: socket.socket, frame_type: int, payload: bytes) -> None:
    raw = struct.pack("<BI", frame_type, len(payload)) + payload
    for idx in range(0, len(raw), 3):
        sock.sendall(raw[idx : idx + 3])


def _recv_frame(sock: socket.socket) -> tuple[int, bytes]:
    frame_type, length = struct.unpack("<BI", _recv_exact(sock, 5))
    return frame_type, _recv_exact(sock, length)


def _make_fake_connect(handler):
    """用 socket.socketpair() 替代 TCP 连接，在沙箱内实现确定性双工仿真。"""
    threads: list[threading.Thread] = []

    def fake_create_connection(address, timeout=None):  # noqa: ANN001
        client_sock, server_sock = socket.socketpair()
        if timeout is not None:
            client_sock.settimeout(timeout)

        def run() -> None:
            try:
                handler(server_sock, address)
            finally:
                try:
                    server_sock.close()
                except OSError:
                    pass

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        threads.append(thread)
        return client_sock

    return fake_create_connection, threads


class PolicyAndConfigTests(unittest.TestCase):
    def test_should_use_shell_v2_defaults_and_env_overrides(self) -> None:
        self.assertTrue(should_use_shell_v2(platform_name="nt", env={}))
        self.assertTrue(should_use_shell_v2(platform_name="win32", env={}))
        self.assertFalse(should_use_shell_v2(platform_name="posix", env={}))
        self.assertFalse(should_use_shell_v2(platform_name="darwin", env={}))
        self.assertTrue(
            should_use_shell_v2(platform_name="posix", env={"PMD_ANDROID_SHELL_V2": "1"})
        )
        self.assertFalse(
            should_use_shell_v2(platform_name="nt", env={"PMD_ANDROID_SHELL_V2": "0"})
        )
        self.assertTrue(
            should_use_shell_v2(platform_name="posix", env={"PMD_ANDROID_SHELL_V2": "true"})
        )
        self.assertFalse(
            should_use_shell_v2(platform_name="nt", env={"PMD_ANDROID_SHELL_V2": "off"})
        )
        self.assertTrue(
            should_use_shell_v2(platform_name="nt", env={"PMD_ANDROID_SHELL_V2": "invalid"})
        )

    def test_adb_server_host_and_port_env_validation(self) -> None:
        self.assertEqual(adb_server_host({}), "127.0.0.1")
        self.assertEqual(
            adb_server_host({"ANDROID_ADB_SERVER_HOST": " 10.0.0.2 "}),
            "10.0.0.2",
        )
        self.assertEqual(adb_server_port({}), 5037)
        self.assertEqual(adb_server_port({"ANDROID_ADB_SERVER_PORT": "5039"}), 5039)
        self.assertEqual(adb_server_port({"ANDROID_ADB_SERVER_PORT": "0"}), 5037)
        self.assertEqual(adb_server_port({"ANDROID_ADB_SERVER_PORT": "70000"}), 5037)
        self.assertEqual(adb_server_port({"ANDROID_ADB_SERVER_PORT": "bad"}), 5037)


class ShellV2TransportTests(unittest.TestCase):
    def test_binary_roundtrip_zero_all_bytes_and_multichunk(self) -> None:
        cases = [
            b"",
            bytes(range(256)) + b"\x1a\r\n\x00\xff",
            (b"PMD\x1a\r\n\x00BIN" * 9000)[: 70 * 1024 + 13],
        ]
        for expected in cases:
            with self.subTest(size=len(expected)):
                received = bytearray()
                seen_requests: list[str] = []

                def handler(server_sock: socket.socket, _addr) -> None:  # noqa: ANN001
                    seen_requests.append(_recv_adb_request(server_sock))
                    server_sock.sendall(b"OKAY")
                    seen_requests.append(_recv_adb_request(server_sock))
                    server_sock.sendall(b"OKAY")
                    while True:
                        ftype, payload = _recv_frame(server_sock)
                        if ftype == SHELL_V2_STDIN:
                            received.extend(payload)
                        elif ftype == SHELL_V2_CLOSE_STDIN:
                            break
                        else:
                            raise AssertionError(f"unexpected frame {ftype}")
                    _send_frame(server_sock, SHELL_V2_WINDOW_SIZE_CHANGE, b"\x00" * 4)
                    _send_frame_fragmented(server_sock, SHELL_V2_STDOUT, b"ok\n")
                    _send_frame(server_sock, SHELL_V2_STDOUT, b"")
                    _send_frame(server_sock, SHELL_V2_STDERR, b"warn\n")
                    _send_frame(server_sock, SHELL_V2_EXIT, b"\x00")

                fake_connect, threads = _make_fake_connect(handler)
                client = ShellV2Client("ser-1", host="127.0.0.1", port=5037, timeout=5.0)
                with mock.patch("adb_shell_v2.socket.create_connection", side_effect=fake_connect):
                    with tempfile.NamedTemporaryFile(delete=False) as tmp:
                        tmp.write(expected)
                        tmp_path = Path(tmp.name)
                    try:
                        with tmp_path.open("rb") as source:
                            result = client.stream_to_shell("cat > /data/local/tmp/t", source)
                    finally:
                        tmp_path.unlink(missing_ok=True)
                for thread in threads:
                    thread.join(2.0)

                self.assertEqual(
                    seen_requests,
                    ["host:transport:ser-1", "shell,v2,raw:cat > /data/local/tmp/t"],
                )
                self.assertEqual(bytes(received), expected)
                self.assertEqual(result.exit_code, 0)
                self.assertEqual(result.stdout, b"ok\n")
                self.assertEqual(result.stderr, b"warn\n")
                self.assertFalse(result.stdout_truncated)
                self.assertFalse(result.stderr_truncated)

    def test_connect_refused_starts_adb_server_and_retries_once(self) -> None:
        calls: list[object] = []

        def handler(server_sock: socket.socket, _addr) -> None:  # noqa: ANN001
            _recv_adb_request(server_sock)
            server_sock.sendall(b"OKAY")
            _recv_adb_request(server_sock)
            server_sock.sendall(b"OKAY")
            ftype, _ = _recv_frame(server_sock)
            self.assertEqual(ftype, SHELL_V2_CLOSE_STDIN)
            _send_frame(server_sock, SHELL_V2_EXIT, b"\x00")

        fake_connect, threads = _make_fake_connect(handler)

        def flaky_connect(address, timeout=None):  # noqa: ANN001
            calls.append(("connect", address))
            if sum(1 for item in calls if item[0] == "connect") == 1:
                raise ConnectionRefusedError("refused")
            return fake_connect(address, timeout=timeout)

        def fake_run(cmd, **_kwargs):  # noqa: ANN001
            calls.append(("run", cmd))
            return subprocess.CompletedProcess(cmd, 0, b"", b"")

        with tempfile.NamedTemporaryFile(delete=False) as tmp_adb:
            adb_path = tmp_adb.name
        try:
            client = ShellV2Client("ser-1", timeout=5.0, adb_path=adb_path)
            with (
                mock.patch("adb_shell_v2.socket.create_connection", side_effect=flaky_connect),
                mock.patch("adb_shell_v2.subprocess.run", side_effect=fake_run),
            ):
                result = client.run_command("true")
        finally:
            Path(adb_path).unlink(missing_ok=True)
        for thread in threads:
            thread.join(2.0)

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(
            calls,
            [
                ("connect", ("127.0.0.1", 5037)),
                ("run", [adb_path, "start-server"]),
                ("connect", ("127.0.0.1", 5037)),
            ],
        )

    def test_oversized_frame_rejected_and_output_truncated_cleanly(self) -> None:
        def oversized_handler(server_sock: socket.socket, _addr) -> None:  # noqa: ANN001
            _recv_adb_request(server_sock)
            server_sock.sendall(b"OKAY")
            _recv_adb_request(server_sock)
            server_sock.sendall(b"OKAY")
            _recv_frame(server_sock)
            server_sock.sendall(struct.pack("<BI", SHELL_V2_STDOUT, 2 * 1024 * 1024))

        fake_connect, threads = _make_fake_connect(oversized_handler)
        client = ShellV2Client("ser-1", timeout=5.0)
        with mock.patch("adb_shell_v2.socket.create_connection", side_effect=fake_connect):
            with self.assertRaisesRegex(AdbTransportError, "异常 Shell V2 数据帧长度"):
                client.run_command("bad")
        for thread in threads:
            thread.join(2.0)

        def truncate_handler(server_sock: socket.socket, _addr) -> None:  # noqa: ANN001
            _recv_adb_request(server_sock)
            server_sock.sendall(b"OKAY")
            _recv_adb_request(server_sock)
            server_sock.sendall(b"OKAY")
            _recv_frame(server_sock)
            _send_frame(server_sock, SHELL_V2_STDOUT, b"A" * (600 * 1024))
            _send_frame(server_sock, SHELL_V2_STDOUT, b"B" * (600 * 1024))
            _send_frame(server_sock, SHELL_V2_EXIT, b"\x00")

        fake_connect2, threads2 = _make_fake_connect(truncate_handler)
        with mock.patch("adb_shell_v2.socket.create_connection", side_effect=fake_connect2):
            result = client.run_command("big-out")
        for thread in threads2:
            thread.join(2.0)
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(len(result.stdout), MAX_OUTPUT_BYTES)
        self.assertTrue(result.stdout_truncated)

    def test_duplex_preserves_remote_error_when_peer_exits_early_during_large_upload(self) -> None:
        def handler(server_sock: socket.socket, _addr) -> None:  # noqa: ANN001
            _recv_adb_request(server_sock)
            server_sock.sendall(b"OKAY")
            _recv_adb_request(server_sock)
            server_sock.sendall(b"OKAY")
            _send_frame(
                server_sock,
                SHELL_V2_STDERR,
                b"Failure [INSTALL_FAILED_INSUFFICIENT_STORAGE]\n",
            )
            _send_frame(server_sock, SHELL_V2_EXIT, b"\x01")
            try:
                server_sock.shutdown(socket.SHUT_WR)
            except OSError:
                pass
            time.sleep(0.05)

        fake_connect, threads = _make_fake_connect(handler)
        client = ShellV2Client("ser-1", timeout=5.0)
        with mock.patch("adb_shell_v2.socket.create_connection", side_effect=fake_connect):
            with tempfile.NamedTemporaryFile(delete=False) as tmp:
                tmp.write(b"X" * (2 * 1024 * 1024))
                tmp_path = Path(tmp.name)
            try:
                with tmp_path.open("rb") as source:
                    result = client.stream_to_shell("cmd package install -r -S 2097152", source)
            finally:
                tmp_path.unlink(missing_ok=True)
        for thread in threads:
            thread.join(2.0)

        self.assertEqual(result.exit_code, 1)
        self.assertIn(b"INSTALL_FAILED_INSUFFICIENT_STORAGE", result.stderr)

    def test_cancel_handle_unblocks_waiting_reader_immediately(self) -> None:
        entered = threading.Event()
        release = threading.Event()

        def handler(server_sock: socket.socket, _addr) -> None:  # noqa: ANN001
            _recv_adb_request(server_sock)
            server_sock.sendall(b"OKAY")
            _recv_adb_request(server_sock)
            server_sock.sendall(b"OKAY")
            _recv_frame(server_sock)
            entered.set()
            release.wait(timeout=5.0)

        fake_connect, threads = _make_fake_connect(handler)
        handle = CancelHandle()
        client = ShellV2Client("ser-1", timeout=10.0)

        def cancel_soon() -> None:
            entered.wait(timeout=2.0)
            time.sleep(0.05)
            handle.cancel()

        canceller = threading.Thread(target=cancel_soon, daemon=True)
        canceller.start()
        started = time.monotonic()
        try:
            with mock.patch("adb_shell_v2.socket.create_connection", side_effect=fake_connect):
                with self.assertRaises(AdbOperationCancelled):
                    client.run_command("sleep 10", cancel_handle=handle)
        finally:
            release.set()
            canceller.join(2.0)
            for thread in threads:
                thread.join(2.0)
        self.assertLess(time.monotonic() - started, 1.5)

    def test_device_unavailable_and_unsupported_shell_v2_errors(self) -> None:
        def offline_handler(server_sock: socket.socket, _addr) -> None:  # noqa: ANN001
            _recv_adb_request(server_sock)
            _send_adb_fail(server_sock, "device offline")

        fake_offline, threads1 = _make_fake_connect(offline_handler)
        client = ShellV2Client("ser-1", timeout=5.0)
        with mock.patch("adb_shell_v2.socket.create_connection", side_effect=fake_offline):
            with self.assertRaises(AdbDeviceUnavailableError):
                client.run_command("true")
        for thread in threads1:
            thread.join(2.0)

        def unsupported_handler(server_sock: socket.socket, _addr) -> None:  # noqa: ANN001
            req = _recv_adb_request(server_sock)
            if req.startswith("host:transport:"):
                server_sock.sendall(b"OKAY")
                _recv_adb_request(server_sock)
                _send_adb_fail(server_sock, "closed")
            elif req == "host-serial:ser-1:features":
                features = b"stat_v2,cmd"
                server_sock.sendall(b"OKAY" + f"{len(features):04x}".encode("ascii") + features)
            else:
                raise AssertionError(f"unexpected request {req}")

        fake_unsupported, threads2 = _make_fake_connect(unsupported_handler)
        with mock.patch("adb_shell_v2.socket.create_connection", side_effect=fake_unsupported):
            with self.assertRaises(AdbShellV2UnsupportedError):
                client.run_command("true")
        for thread in threads2:
            thread.join(2.0)


class PushAndInstallTests(unittest.TestCase):
    def test_build_push_command_atomic_mode_and_quoting(self) -> None:
        cmd_tmp = _build_push_command(
            remote_path="/data/local/tmp/my file's.jar",
            expected_size=123,
            mode=0o644,
            atomic=True,
            verify_size=True,
        )
        self.assertIn(".pmd-tmp-", cmd_tmp)
        self.assertIn("wc -c < ", cmd_tmp)
        self.assertIn("-eq 123", cmd_tmp)
        self.assertIn("chmod 0644 ", cmd_tmp)
        self.assertIn("mv -f ", cmd_tmp)
        self.assertIn("rm -f ", cmd_tmp)
        self.assertIn(shlex.quote("/data/local/tmp/my file's.jar"), cmd_tmp)

        cmd_sdcard = _build_push_command(
            remote_path="/sdcard/Pictures/PhoneMedia/shot.png",
            expected_size=456,
            mode=None,
            atomic=True,
            verify_size=True,
        )
        self.assertNotIn("chmod", cmd_sdcard)
        self.assertIn("/sdcard/Pictures/PhoneMedia/.pmd-tmp-", cmd_sdcard)

        with self.assertRaises(ValueError):
            _validate = adb_shell_v2._validate_remote_path
            _validate("relative/path.jar")
        with self.assertRaises(ValueError):
            adb_shell_v2._validate_remote_path("/data/local/tmp/\nbad")
        with self.assertRaises(ValueError):
            adb_shell_v2._validate_remote_path("/data/local/tmp/")

    @unittest.skipIf(sys.platform == "win32", "POSIX sh 行为校验")
    def test_generated_atomic_push_command_executes_cleanly_in_sh(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp) / "target dir's" / "agent.jar"
            dst.parent.mkdir(parents=True)
            payload = b"PK\x03\x04\x1a\r\nbinary"
            cmd_ok = _build_push_command(
                remote_path=str(dst),
                expected_size=len(payload),
                mode=0o644,
                atomic=True,
                verify_size=True,
            )
            res = subprocess.run(["/bin/sh", "-c", cmd_ok], input=payload, capture_output=True)
            self.assertEqual(res.returncode, 0, res.stderr.decode("utf-8", "replace"))
            self.assertEqual(dst.read_bytes(), payload)
            self.assertEqual(dst.stat().st_mode & 0o777, 0o644)

            # 尺寸不匹配时必须保留非 0 退出码并清理同目录隐藏临时文件。
            dst2 = Path(tmp) / "target2.jar"
            cmd_bad = _build_push_command(
                remote_path=str(dst2),
                expected_size=len(payload) + 10,
                mode=0o644,
                atomic=True,
                verify_size=True,
            )
            res2 = subprocess.run(["/bin/sh", "-c", cmd_bad], input=payload, capture_output=True)
            self.assertNotEqual(res2.returncode, 0)
            self.assertFalse(dst2.exists())
            self.assertEqual(list(Path(tmp).glob(".pmd-tmp-*")), [])

    def test_install_apk_plan_a_success_and_no_fallback_on_business_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            apk = Path(tmp) / "demo.apk"
            apk.write_bytes(b"PK\x03\x04demo-apk-bytes")
            size = apk.stat().st_size

            fake_client = mock.Mock(spec=ShellV2Client)
            fake_client.host = "127.0.0.1"
            fake_client.port = 5037
            fake_client.adb_path = None
            fake_client.stream_to_shell.return_value = ShellResult(
                0, b"Performing Streamed Install\r\nSuccess\r\n", b""
            )

            install_apk(serial="ser-1", apk_path=apk, client=fake_client)
            cmd = fake_client.stream_to_shell.call_args.args[0]
            self.assertEqual(cmd, f"cmd package install -r -S {size}")
            self.assertFalse(cmd.endswith(" -"))
            fake_client.run_command.assert_not_called()

            for error_text in (
                b"Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE: signatures do not match]\n",
                b"Failure [INSTALL_FAILED_USER_RESTRICTED: Install canceled by user]\n",
                b"Failure [INSTALL_FAILED_INSUFFICIENT_STORAGE]\n",
            ):
                with self.subTest(error=error_text):
                    fake_client.reset_mock()
                    fake_client.stream_to_shell.return_value = ShellResult(1, error_text, b"")
                    with self.assertRaises(AdbShellCommandError):
                        install_apk(serial="ser-1", apk_path=apk, client=fake_client)
                    self.assertEqual(fake_client.stream_to_shell.call_count, 1)
                    fake_client.run_command.assert_not_called()

    def test_install_apk_plan_b_fallback_verifies_sha256_and_cleans_temp(self) -> None:
        data = b"PK\x03\x04fallback-apk-data"
        digest = hashlib.sha256(data).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            apk = Path(tmp) / "demo.apk"
            apk.write_bytes(data)

            for trigger in (
                ShellResult(127, b"", b"/system/bin/sh: cmd: not found\n"),
                ShellResult(255, b"", b"Error: Unknown option: -S\n"),
            ):
                with self.subTest(exit_code=trigger.exit_code):
                    commands: list[str] = []
                    fake_client = mock.Mock(spec=ShellV2Client)
                    fake_client.host = "127.0.0.1"
                    fake_client.port = 5037
                    fake_client.adb_path = None

                    def fake_stream(cmd, source, **_kwargs):  # noqa: ANN001
                        commands.append(cmd)
                        if source is not None:
                            while source.read(16):
                                pass
                        if cmd.startswith("cmd package install "):
                            return trigger
                        return ShellResult(0, b"", b"")

                    def fake_run(cmd, **_kwargs):  # noqa: ANN001
                        commands.append(cmd)
                        if "sha256sum" in cmd:
                            return ShellResult(0, f"{digest}  /data/local/tmp/x.apk\n".encode(), b"")
                        if cmd.startswith("pm install -r "):
                            return ShellResult(0, b"Success\n", b"")
                        return ShellResult(0, b"", b"")

                    fake_client.stream_to_shell.side_effect = fake_stream
                    fake_client.run_command.side_effect = fake_run

                    install_apk(serial="ser-1", apk_path=apk, client=fake_client)
                    self.assertTrue(commands[0].startswith("cmd package install -r -S "))
                    self.assertIn("chmod 0644 ", commands[1])
                    self.assertIn("sha256sum", commands[2])
                    self.assertTrue(commands[3].startswith("pm install -r /data/local/tmp/pmd-apk-"))
                    self.assertTrue(commands[4].startswith("rm -f /data/local/tmp/pmd-apk-"))

            # 无 sha256sum 时允许跳过并继续安装；安装失败也必须执行 rm -f 清理。
            commands = []
            fake_client = mock.Mock(spec=ShellV2Client)
            fake_client.host = "127.0.0.1"
            fake_client.port = 5037
            fake_client.adb_path = None

            def fake_stream2(cmd, source, **_kwargs):  # noqa: ANN001
                commands.append(cmd)
                if source is not None:
                    while source.read(16):
                        pass
                if cmd.startswith("cmd package install "):
                    return ShellResult(127, b"", b"cmd: not found\n")
                return ShellResult(0, b"", b"")

            def fake_run2(cmd, **_kwargs):  # noqa: ANN001
                commands.append(cmd)
                if "sha256sum" in cmd:
                    return ShellResult(0, b"PMD_NO_SHA256SUM\n", b"")
                if cmd.startswith("pm install -r "):
                    return ShellResult(1, b"Failure [INSTALL_FAILED_ABORTED]\n", b"")
                return ShellResult(0, b"", b"")

            fake_client.stream_to_shell.side_effect = fake_stream2
            fake_client.run_command.side_effect = fake_run2

            with self.assertRaisesRegex(AdbShellCommandError, "INSTALL_FAILED_ABORTED"):
                install_apk(serial="ser-1", apk_path=apk, client=fake_client)
            self.assertTrue(commands[-1].startswith("rm -f /data/local/tmp/pmd-apk-"))

    def test_push_file_sha256_mismatch_removes_remote_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "a.apk"
            src.write_bytes(b"PK\x03\x04hello")
            commands: list[str] = []
            fake_client = mock.Mock(spec=ShellV2Client)
            fake_client.host = "127.0.0.1"
            fake_client.port = 5037
            fake_client.adb_path = None

            def fake_stream(cmd, source, **_kwargs):  # noqa: ANN001
                commands.append(cmd)
                while source.read(16):
                    pass
                return ShellResult(0, b"", b"")

            def fake_run(cmd, **_kwargs):  # noqa: ANN001
                commands.append(cmd)
                if "sha256sum" in cmd:
                    return ShellResult(0, (b"0" * 64) + b"  /data/local/tmp/a.apk\n", b"")
                return ShellResult(0, b"", b"")

            fake_client.stream_to_shell.side_effect = fake_stream
            fake_client.run_command.side_effect = fake_run

            with self.assertRaisesRegex(AdbShellCommandError, "SHA-256"):
                push_file(
                    serial="ser-1",
                    local_path=src,
                    remote_path="/data/local/tmp/a.apk",
                    verify_sha256=True,
                    client=fake_client,
                )
            self.assertEqual(commands[-1], "rm -f /data/local/tmp/a.apk")


if __name__ == "__main__":
    unittest.main()

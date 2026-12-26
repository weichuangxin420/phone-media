"""H.264 framing, resolution and backpressure; no device operations."""
import queue
import struct
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
from android_clipboard_watch import AndroidClipboardWatch  # noqa: E402
from android_video import (  # noqa: E402
    AndroidEncoderError, AndroidPushBlockedError, AndroidVideoSession, CONFIG_FLAG, KEY_FLAG,
    CLIENT_PACKETS, MAX_GOP_BYTES, _Client, capture_max_size, h264_dimensions,
    is_scrcpy_encoder_failure, push_file_via_adbutils, push_file_via_shell_v2,
    scrcpy_server_path,
)
import adb_shell_v2  # noqa: E402
from mirror import MirrorError, MirrorManager, MirrorSession, wait_for_android_adb_device

# SPS/PPS only, from the real Android encoder. Contains no screen pixels/IDs.
CONFIG = bytes.fromhex("0000000167640033acb402580a7fcb3505060506d0a1350000000168ee06f2c0")


class AndroidVideoTests(unittest.TestCase):
    def test_source_resolution_and_crop_from_sps(self):
        self.assertEqual(h264_dimensions(CONFIG), (1200, 2664))
        self.assertIsNone(h264_dimensions(b"\x00\x00\x01\x67\x64"))

    def test_short_edge_profiles_do_not_turn_portrait_into_486p(self):
        self.assertEqual(capture_max_size("native", ""), 0)
        self.assertEqual(capture_max_size("1080p", "Physical size: 1200x2670"), 2400)
        self.assertEqual(capture_max_size("720p", "Physical size: 1200x2670"), 1600)
        self.assertEqual(capture_max_size("1080p", "Physical size: 1200x2670\nOverride size: 720x1600"), 1600)
        with self.assertRaises(MirrorError):
            capture_max_size("720p", "Permission denied")

    def test_overflow_discards_dependencies_until_the_next_keyframe(self):
        client = _Client()
        client.offer(b"key", True)
        for _ in range(CLIENT_PACKETS):
            client.offer(b"delta", False)
        self.assertTrue(client.waiting_key)
        with self.assertRaises(queue.Empty):
            client.get(0)
        client.offer(b"skipped", False)
        client.offer(b"new-key", True)
        self.assertEqual(client.get(0), b"new-key")
        self.assertEqual(client._bytes, 0)

    def test_keyframes_include_parameter_sets_and_gop_has_a_byte_bound(self):
        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test", identifier="test"
        )
        session._publish_packet(CONFIG_FLAG, CONFIG)
        session._publish_packet(KEY_FLAG | 1234, b"\x00\x00\x00\x01\x65key")
        packet = session._gop[0]
        flags, size = struct.unpack(">QI", packet[:12])
        self.assertEqual(flags, KEY_FLAG | 1234)
        self.assertEqual(packet[12:12 + len(CONFIG)], CONFIG)
        self.assertEqual(size, len(packet) - 12)
        self.assertEqual(session.status()["transport"], "h264")
        session._publish_packet(2345, b"x" * (MAX_GOP_BYTES // 2))
        session._publish_packet(3456, b"x" * (MAX_GOP_BYTES // 2))
        self.assertLessEqual(session._gop_bytes, MAX_GOP_BYTES)
        self.assertFalse(session._gop)

    def test_rotation_config_invalidates_old_client_dependencies(self):
        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test", identifier="test"
        )
        client = _Client()
        client.offer(b"old-key", True)
        session._video_clients.add(client)
        session._publish_packet(CONFIG_FLAG, CONFIG)
        self.assertTrue(client.waiting_key)
        with self.assertRaises(queue.Empty):
            client.get(0)

    def test_explicit_invalid_server_is_rejected_before_any_adb_call(self):
        with patch.dict("os.environ", {"PMD_ANDROID_VIDEO_SERVER": str(Path(__file__).resolve())}):
            with self.assertRaises(MirrorError):
                scrcpy_server_path()

    def test_default_audio_off_does_not_start_scrcpy_audio(self):
        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test", identifier="test"
        )
        session._remote_jar = "/data/local/tmp/pmd-video-test.jar"
        arguments = session._server_arguments(1, 0)
        self.assertIn("audio=false", arguments)
        self.assertNotIn("audio=true", arguments)
        self.assertNotIn("audio_codec=raw", arguments)

        with_audio = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test", identifier="test",
            audio=True,
        )
        with_audio._remote_jar = session._remote_jar
        enabled = with_audio._server_arguments(1, 0)
        self.assertIn("audio=true", enabled)
        self.assertIn("audio_codec=raw", enabled)
        self.assertNotIn("audio=false", enabled)

    def test_cancelled_push_does_not_create_a_new_forward_or_server(self):
        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test", identifier="test"
        )
        def cancel_push(*_args, **_kwargs):
            session._stop.set()
            return 90624
        with (
            patch("android_video.push_file_via_adbutils", side_effect=cancel_push) as push,
            patch.object(session, "_run_adb") as adb,
            patch.object(session, "_cleanup_capture") as cleanup,
        ):
            session._capture_video(Path("server.jar"))
        self.assertEqual(push.call_count, 1)
        self.assertEqual(push.call_args.kwargs["serial"], "test")
        self.assertEqual(push.call_args.kwargs["local_path"], Path("server.jar"))
        adb.assert_not_called()
        cleanup.assert_called_once()

    def test_capture_failure_preserves_stage_exception_and_server_tail(self):
        logs = []
        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test",
            identifier="device-secret", log=logs.append,
        )
        session._stderr_tail.append("encoder initialization failed")
        process = Mock()
        process.poll.return_value = 1
        with patch.object(session, "_fail") as fail:
            session._capture_failed("codec-header", EOFError("video closed"), process)
        fail.assert_called_once_with(
            "Android 视频通道已断开，请重新连接。",
            phase="android-codec-header",
            error_class="EOFError",
        )
        self.assertIn(
            "capture diagnostic stage=codec-header class=EOFError error=video closed "
            "serverRc=1 server=encoder initialization failed",
            logs,
        )

    def test_encoder_failure_signature_is_specific(self):
        self.assertTrue(is_scrcpy_encoder_failure(
            "[server] ERROR: Capture/encoding error: android.media.MediaCodec$CodecException: Error 0xfffffc0e"
        ))
        self.assertTrue(is_scrcpy_encoder_failure(
            "[server] ERROR: Capture/encoding error: java.lang.IllegalArgumentException: null"
        ))
        self.assertFalse(is_scrcpy_encoder_failure("encoder initialization failed"))
        self.assertFalse(is_scrcpy_encoder_failure("MediaCodec error without capture prefix"))

    def test_capture_encoder_failure_uses_actionable_message(self):
        logs = []
        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test",
            identifier="device-secret", log=logs.append,
        )
        session._stderr_tail.append(
            "[server] ERROR: Capture/encoding error: android.media.MediaCodec$CodecException: Error 0xfffffc0e"
        )
        process = Mock()
        process.poll.return_value = 1
        with patch.object(session, "_fail") as fail:
            session._capture_failed("frame-header", EOFError("video closed"), process)
        fail.assert_called_once_with(
            "设备视频编码器不支持当前画质，请切换到 1080p 或 720p 后重试。",
            phase="android-frame-header",
            error_class="EOFError",
        )
        self.assertTrue(session._encoder_start_failed)
        self.assertNotIn("device-secret", "\n".join(logs))

    def test_start_raises_encoder_error_when_scrcpy_encoder_fails(self):
        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test",
            identifier="device-secret",
        )

        def fake_capture(_server):
            session._stderr_tail.append(
                "[server] ERROR: Capture/encoding error: android.media.MediaCodec$CodecException: Error 0xfffffc0e"
            )
            session._capture_failed("frame-header", EOFError("video closed"), None)

        with (
            patch("android_video.scrcpy_server_path", return_value=Path("server.jar")),
            patch.object(session, "_resolve_tool", return_value="adb.exe"),
            patch.object(session, "_start_http_server"),
            patch.object(session, "_capture_video", side_effect=fake_capture),
            patch.object(session, "stop"),
        ):
            with self.assertRaises(AndroidEncoderError) as ctx:
                session.start()
        self.assertIn("设备视频编码器不支持当前画质", str(ctx.exception))

    def test_push_oserror_restarts_adb_server_and_retries_once(self):
        logs = []
        calls = []

        def fake_push(**_kwargs):
            calls.append("push-adbutils")
            if calls.count("push-adbutils") == 1:
                error = OSError(22, "DebugActiveProcess failed")
                error.winerror = 590
                raise error
            return 90624

        def fake_run(*args, **kwargs):
            calls.append(args[0])
            return subprocess.CompletedProcess([], 0, b"", b"")

        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test",
            identifier="device-secret", log=logs.append,
        )
        session._remote_jar = "/data/local/tmp/pmd-video-test.jar"
        with (
            patch.object(session, "_probe_adb_processes") as probe,
            patch("android_video.push_file_via_adbutils", side_effect=fake_push),
            patch.object(session, "_run_adb", side_effect=fake_run),
        ):
            pushed_bytes = session._adb_push_server(Path("server.jar"))
        self.assertEqual(pushed_bytes, 90624)
        self.assertEqual(calls, ["push-adbutils", "kill-server", "start-server", "push-adbutils"])
        probe.assert_called_once()
        self.assertTrue(any("capture adb push failed attempt=1" in line and "transport=adbutils" in line and "winerror=590" in line for line in logs))
        self.assertTrue(any("capture adb push retry attempt=2" in line and "transport=adbutils" in line for line in logs))
        self.assertTrue(any("capture adb recover begin port=5037" in line for line in logs))
        self.assertTrue(any("capture adb recover command=kill-server rc=0" in line for line in logs))
        self.assertFalse(any("device-secret" in line for line in logs))

    def test_push_oserror_twice_logs_both_attempts_and_probes_each_time(self):
        logs = []
        calls = []

        def fake_push(**_kwargs):
            calls.append("push-adbutils")
            error = OSError(22, "DebugActiveProcess failed")
            error.winerror = 590
            raise error

        def fake_run(*args, **kwargs):
            calls.append(args[0])
            error = OSError(22, "DebugActiveProcess failed")
            error.winerror = 590
            raise error

        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test",
            identifier="device-secret", log=logs.append,
        )
        session._remote_jar = "/data/local/tmp/pmd-video-test.jar"
        with (
            patch.object(session, "_probe_adb_processes") as probe,
            patch("android_video.push_file_via_adbutils", side_effect=fake_push),
            patch.object(session, "_run_adb", side_effect=fake_run),
        ):
            with self.assertRaises(OSError):
                session._adb_push_server(Path("server.jar"))
        self.assertEqual(calls, ["push-adbutils", "kill-server", "start-server", "push-adbutils"])
        self.assertEqual(probe.call_count, 2)
        self.assertTrue(any("capture adb push failed attempt=1" in line and "errno=22" in line for line in logs))
        self.assertTrue(any("capture adb push failed attempt=2" in line and "winerror=590" in line for line in logs))
        self.assertTrue(any("capture adb recover command=kill-server class=OSError" in line for line in logs))
        self.assertFalse(any("device-secret" in line for line in logs))

    def test_process_probe_logs_oserror_and_success_without_full_path(self):
        logs = []
        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test",
            identifier="device-secret", log=logs.append,
        )
        session._adb = "/Users/private/adb"
        error = OSError(22, "DebugActiveProcess failed")
        error.winerror = 590
        with patch(
            "android_video.subprocess.run",
            side_effect=[
                error,
                subprocess.CompletedProcess([], 0, b"Android Debug Bridge version 1.0.41", b""),
            ],
        ) as run:
            session._probe_child_process("adb-version", ["/Users/private/adb", "version"])
            session._probe_child_process("cmd", ["cmd.exe", "/d", "/c", "exit", "0"])
        self.assertEqual(run.call_count, 2)
        self.assertTrue(any("capture adb probe name=adb-version outcome=oserror" in line and "winerror=590" in line for line in logs))
        self.assertTrue(any("capture adb probe name=cmd outcome=exited rc=0" in line for line in logs))
        self.assertTrue(any("adb=adb" in line for line in logs))
        self.assertFalse(any("/Users/private" in line or "device-secret" in line for line in logs))

    def test_push_failure_logs_sanitized_adbutils_error_without_restarting_adb(self):
        from adbutils.errors import AdbError

        logs = []
        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test",
            identifier="device-secret", log=logs.append,
        )
        with (
            patch(
                "android_video.push_file_via_adbutils",
                side_effect=AdbError("device-secret: device offline"),
            ),
            patch.object(session, "_restart_adb_server") as restart,
            patch.object(session, "_fail") as fail,
            patch.object(session, "_cleanup_capture"),
        ):
            session._capture_video(Path("server.jar"))
        restart.assert_not_called()
        self.assertEqual(fail.call_args.kwargs["phase"], "android-push")
        self.assertEqual(fail.call_args.kwargs["error_class"], "MirrorError")
        self.assertTrue(
            any("capture adb stage=push transport=adbutils" in line and "<device>: device offline" in line for line in logs),
            logs,
        )
        self.assertFalse(any("device-secret" in line for line in logs))

    def test_push_adbutils_unknown_error_restarts_and_retries(self):
        from adbutils.errors import AdbError

        logs = []
        calls = []

        def fake_push(**_kwargs):
            calls.append("push-adbutils")
            if calls.count("push-adbutils") == 1:
                raise AdbError("")
            return 90624

        def fake_run(*args, **kwargs):
            calls.append(args[0])
            return subprocess.CompletedProcess([], 0, b"", b"")

        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test",
            identifier="device-secret", log=logs.append,
        )
        session._remote_jar = "/data/local/tmp/pmd-video-test.jar"
        with (
            patch.object(session, "_probe_adb_processes"),
            patch("android_video.push_file_via_adbutils", side_effect=fake_push),
            patch.object(session, "_run_adb", side_effect=fake_run),
        ):
            pushed_bytes = session._adb_push_server(Path("server.jar"))
        self.assertEqual(pushed_bytes, 90624)
        self.assertEqual(calls, ["push-adbutils", "kill-server", "start-server", "push-adbutils"])
        self.assertTrue(any("capture adb push retry attempt=2" in line for line in logs))

    def test_capture_video_unknown_adbutils_error_marks_push_blocked(self):
        from adbutils.errors import AdbError

        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test",
            identifier="device-secret",
        )
        with (
            patch.object(session, "_adb_push_server", side_effect=AdbError("")),
            patch.object(session, "_capture_failed") as failed,
            patch.object(session, "_cleanup_capture"),
        ):
            session._capture_video(Path("server.jar"))
        self.assertTrue(session._push_blocked)
        self.assertEqual(failed.call_args.args[0], "push")

    def test_capture_video_offline_adbutils_error_does_not_mark_push_blocked(self):
        from adbutils.errors import AdbError

        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test",
            identifier="device-secret",
        )
        with (
            patch.object(session, "_adb_push_server", side_effect=AdbError("device offline")),
            patch.object(session, "_capture_failed") as failed,
            patch.object(session, "_cleanup_capture"),
        ):
            session._capture_video(Path("server.jar"))
        self.assertFalse(session._push_blocked)
        self.assertEqual(failed.call_args.args[0], "push")

    def test_push_adbutils_connection_error_retries_after_restarting_adb(self):
        from adbutils.errors import AdbConnectionError

        logs = []
        calls = []

        def fake_push(**_kwargs):
            calls.append("push-adbutils")
            if calls.count("push-adbutils") == 1:
                raise AdbConnectionError("connect to adb server failed")
            return 90624

        def fake_run(*args, **kwargs):
            calls.append(args[0])
            return subprocess.CompletedProcess([], 0, b"", b"")

        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test",
            identifier="device-secret", log=logs.append,
        )
        session._remote_jar = "/data/local/tmp/pmd-video-test.jar"
        with (
            patch.object(session, "_probe_adb_processes") as probe,
            patch("android_video.push_file_via_adbutils", side_effect=fake_push),
            patch.object(session, "_run_adb", side_effect=fake_run),
        ):
            pushed_bytes = session._adb_push_server(Path("server.jar"))
        self.assertEqual(pushed_bytes, 90624)
        self.assertEqual(calls, ["push-adbutils", "kill-server", "start-server", "push-adbutils"])
        probe.assert_called_once()
        self.assertTrue(any("AdbConnectionError" in line for line in logs))

    def test_winerror_590_with_healthy_adb_version_skips_kill_server(self):
        logs = []
        calls = []

        def fake_push(**_kwargs):
            calls.append("push-adbutils")
            error = OSError(22, "DebugActiveProcess failed")
            error.winerror = 590
            raise error

        def fake_run(*args, **kwargs):
            calls.append(args[0])
            return subprocess.CompletedProcess([], 0, b"", b"")

        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test",
            identifier="device-secret", log=logs.append,
        )
        session._remote_jar = "/data/local/tmp/pmd-video-test.jar"
        with (
            patch.dict("os.environ", {"PMD_ANDROID_SHELL_V2": "0"}, clear=False),
            patch("android_video.os.name", "nt"),
            patch.object(session, "_probe_adb_processes", return_value=True) as probe,
            patch("android_video.push_file_via_adbutils", side_effect=fake_push),
            patch.object(session, "_run_adb", side_effect=fake_run),
        ):
            with self.assertRaises(OSError):
                session._adb_push_server(Path("server.jar"))
        self.assertEqual(calls, ["push-adbutils"])
        probe.assert_called_once()
        self.assertTrue(any("skipRecover=1" in line for line in logs))

    def test_plain_adb_error_on_windows_retries_after_device_ready(self):
        from adbutils.errors import AdbError

        logs = []
        calls = []

        def fake_push(**_kwargs):
            calls.append("push-adbutils")
            if calls.count("push-adbutils") == 1:
                raise AdbError("")
            return 90624

        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test",
            identifier="device-secret", log=logs.append,
        )
        session._remote_jar = "/data/local/tmp/pmd-video-test.jar"
        with (
            patch.dict("os.environ", {"PMD_ANDROID_SHELL_V2": "0"}, clear=False),
            patch("android_video.os.name", "nt"),
            patch.object(session, "_probe_adb_processes", return_value=True) as probe,
            patch("android_video.push_file_via_adbutils", side_effect=fake_push),
            patch.object(session, "_restart_adb_server") as restart,
            patch.object(session, "_wait_for_adb_device", return_value=True) as wait,
        ):
            pushed_bytes = session._adb_push_server(Path("server.jar"))
        self.assertEqual(pushed_bytes, 90624)
        self.assertEqual(calls, ["push-adbutils", "push-adbutils"])
        probe.assert_called_once()
        restart.assert_called_once()
        wait.assert_called_once_with(8.0)
        self.assertTrue(any("recover reason=adbutils=AdbError" in line for line in logs))
        self.assertTrue(any("retry attempt=2" in line for line in logs))
        self.assertTrue(any("done attempt=2" in line for line in logs))

    def test_plain_adb_error_on_windows_skips_retry_when_device_not_ready(self):
        from adbutils.errors import AdbError

        logs = []
        calls = []

        def fake_push(**_kwargs):
            calls.append("push-adbutils")
            raise AdbError("")

        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test",
            identifier="device-secret", log=logs.append,
        )
        session._remote_jar = "/data/local/tmp/pmd-video-test.jar"
        with (
            patch.dict("os.environ", {"PMD_ANDROID_SHELL_V2": "0"}, clear=False),
            patch("android_video.os.name", "nt"),
            patch.object(session, "_probe_adb_processes", return_value=True),
            patch("android_video.push_file_via_adbutils", side_effect=fake_push),
            patch.object(session, "_restart_adb_server") as restart,
            patch.object(session, "_wait_for_adb_device", return_value=False) as wait,
        ):
            with self.assertRaises(AdbError):
                session._adb_push_server(Path("server.jar"))
        self.assertEqual(calls, ["push-adbutils"])
        restart.assert_called_once()
        wait.assert_called_once_with(8.0)
        self.assertTrue(any("retry skipped reason=device-not-ready" in line for line in logs))

    def test_windows_default_uses_shell_v2_and_retries_transport_error(self):
        logs = []
        calls = []

        def fake_push(**kwargs):
            calls.append(("shell_v2", kwargs["serial"]))
            if len(calls) == 1:
                raise adb_shell_v2.AdbTransportError("connection reset")
            return 90624

        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test",
            identifier="device-secret", log=logs.append,
        )
        session._remote_jar = "/data/local/tmp/pmd-video-test.jar"
        with (
            patch("android_video.os.name", "nt"),
            patch.object(session, "_probe_adb_processes", return_value=True) as probe,
            patch("android_video.push_file_via_shell_v2", side_effect=fake_push),
            patch("android_video.push_file_via_adbutils") as adbutils_push,
            patch.object(session, "_restart_adb_server") as restart,
            patch.object(session, "_wait_for_adb_device", return_value=True) as wait,
        ):
            pushed = session._adb_push_server(Path("server.jar"))
        self.assertEqual(pushed, 90624)
        self.assertEqual(len(calls), 2)
        adbutils_push.assert_not_called()
        probe.assert_called_once()
        restart.assert_called_once()
        wait.assert_called_once_with(8.0)
        self.assertTrue(any("transport=shell_v2" in line for line in logs))
        self.assertTrue(any("recover reason=shell_v2=AdbTransportError" in line for line in logs))
        self.assertTrue(any("done attempt=2 transport=shell_v2" in line for line in logs))

    def test_windows_shell_v2_unavailable_and_unsupported_error_handling(self):
        logs = []
        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test",
            identifier="device-secret", log=logs.append,
        )
        with (
            patch("android_video.os.name", "nt"),
            patch(
                "android_video.push_file_via_shell_v2",
                side_effect=adb_shell_v2.AdbDeviceUnavailableError("device-secret: offline"),
            ),
            patch.object(session, "_restart_adb_server") as restart,
            patch.object(session, "_fail") as fail,
            patch.object(session, "_cleanup_capture"),
        ):
            session._capture_video(Path("server.jar"))
        restart.assert_not_called()
        self.assertFalse(session._push_blocked)
        self.assertIsNone(session._remote_jar)
        self.assertEqual(fail.call_args.kwargs["phase"], "android-push")
        self.assertFalse(any("device-secret" in line for line in logs))

        session2 = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test",
            identifier="device-secret", log=logs.append,
        )
        with (
            patch("android_video.os.name", "nt"),
            patch(
                "android_video.push_file_via_shell_v2",
                side_effect=adb_shell_v2.AdbShellV2UnsupportedError("no shell_v2"),
            ),
            patch.object(session2, "_restart_adb_server") as restart2,
            patch.object(session2, "_fail") as fail2,
            patch.object(session2, "_cleanup_capture"),
        ):
            session2._capture_video(Path("server.jar"))
        restart2.assert_not_called()
        self.assertTrue(session2._push_blocked)
        self.assertIn("Shell V2", fail2.call_args.args[0])

    def test_windows_shell_v2_command_error_skips_restart_and_timeout_retries(self):
        logs = []
        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test",
            identifier="device-secret", log=logs.append,
        )
        session._remote_jar = "/data/local/tmp/pmd-video-test.jar"
        with (
            patch("android_video.os.name", "nt"),
            patch(
                "android_video.push_file_via_shell_v2",
                side_effect=adb_shell_v2.AdbShellCommandError("No space left", exit_code=1),
            ),
            patch.object(session, "_restart_adb_server") as restart,
            patch.object(session, "_probe_adb_processes") as probe,
        ):
            with self.assertRaises(adb_shell_v2.AdbShellCommandError):
                session._adb_push_server(Path("server.jar"))
        restart.assert_not_called()
        probe.assert_not_called()

        session_timeout = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test",
            identifier="device-secret", log=logs.append,
        )
        with (
            patch("android_video.os.name", "nt"),
            patch("android_video.push_file_via_shell_v2", side_effect=TimeoutError("timed out")) as push_mock,
            patch.object(session_timeout, "_probe_adb_processes", return_value=True),
            patch.object(session_timeout, "_restart_adb_server") as restart_t,
            patch.object(session_timeout, "_wait_for_adb_device", return_value=True),
            patch.object(session_timeout, "_fail") as fail_t,
            patch.object(session_timeout, "_cleanup_capture"),
        ):
            session_timeout._capture_video(Path("server.jar"))
        self.assertEqual(push_mock.call_count, 2)
        restart_t.assert_called_once()
        self.assertFalse(session_timeout._stop.is_set())
        self.assertTrue(session_timeout._push_blocked)
        self.assertIsNotNone(session_timeout._remote_jar)
        self.assertIn("推送超时", fail_t.call_args.args[0])
        self.assertNotIn("WinError 未知", fail_t.call_args.args[0])

    def test_start_raises_push_blocked_on_shell_v2_timeout_within_budget(self):
        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test",
            identifier="device-secret",
        )
        with (
            patch("android_video.os.name", "nt"),
            patch("android_video.scrcpy_server_path", return_value=Path("server.jar")),
            patch.object(session, "_resolve_tool", return_value="adb.exe"),
            patch.object(session, "_start_http_server"),
            patch.object(session, "_probe_adb_processes", return_value=True),
            patch("android_video.push_file_via_shell_v2", side_effect=TimeoutError("timed out")) as push_mock,
            patch.object(session, "_restart_adb_server"),
            patch.object(session, "_wait_for_adb_device", return_value=True),
            patch.object(session, "_cleanup_capture"),
            patch.object(session, "stop"),
        ):
            with self.assertRaises(AndroidPushBlockedError) as ctx:
                session.start()
        self.assertEqual(push_mock.call_count, 2)
        self.assertLessEqual(push_mock.call_args_list[0].kwargs["timeout"], 5.0)
        self.assertIn("推送超时", str(ctx.exception))

    def test_clipboard_watch_cancel_and_multiline_log_sanitization(self):
        logs = []
        watch = AndroidClipboardWatch(
            identifier="device-secret",
            session_id="clip-cancel",
            adb_path="adb.exe",
            log=logs.append,
        )
        watch._adb = "adb.exe"
        with (
            patch("android_video.os.name", "nt"),
            patch(
                "android_clipboard_watch.push_file_via_shell_v2",
                side_effect=adb_shell_v2.AdbOperationCancelled("cancelled"),
            ),
        ):
            with self.assertRaisesRegex(MirrorError, "已停止"):
                watch._open_session(Path("scrcpy-server.jar"))
        self.assertTrue(any("push cancelled transport=shell_v2" in line for line in logs))

        logs.clear()
        with (
            patch("android_video.os.name", "nt"),
            patch(
                "android_clipboard_watch.push_file_via_shell_v2",
                side_effect=adb_shell_v2.AdbTransportError("device-secret\r\nline2"),
            ),
        ):
            with self.assertRaises(MirrorError):
                watch._open_session(Path("scrcpy-server.jar"))
        self.assertTrue(any("<device>\\r\\nline2" in line for line in logs))
        self.assertFalse(any("device-secret" in line for line in logs))

    def test_clipboard_watch_windows_default_uses_shell_v2(self):
        logs = []
        watch = AndroidClipboardWatch(
            identifier="device-secret",
            session_id="clip-win",
            adb_path="adb.exe",
            log=logs.append,
        )
        watch._adb = "adb.exe"
        fake_proc = Mock()
        fake_proc.stdout = None
        fake_channel = Mock()
        with (
            patch("android_video.os.name", "nt"),
            patch("android_clipboard_watch.push_file_via_shell_v2", return_value=90624) as push_v2,
            patch("android_clipboard_watch.push_file_via_adbutils") as push_old,
            patch.object(watch, "_run_adb", return_value=subprocess.CompletedProcess([], 0, b"55123\n", b"")),
            patch("android_clipboard_watch.subprocess.Popen", return_value=fake_proc),
            patch.object(watch, "_connect_control", return_value=fake_channel),
        ):
            watch._open_session(Path("scrcpy-server.jar"))

        push_v2.assert_called_once()
        push_old.assert_not_called()
        self.assertEqual(push_v2.call_args.kwargs["cancel_event"], watch._stop_event)
        self.assertTrue(any("push done transport=shell_v2" in line for line in logs))
        self.assertFalse(any("device-secret" in line for line in logs))

    def test_push_file_via_shell_v2_delegates_atomic_0644(self):
        with patch("android_video.adb_shell_v2.push_file", return_value=90624) as push:
            pushed = push_file_via_shell_v2(
                serial="xiaomi-14",
                local_path=Path("scrcpy-server.jar"),
                remote_path="/data/local/tmp/pmd-video-12345678.jar",
                timeout=10.0,
                adb_path="adb.exe",
            )
        self.assertEqual(pushed, 90624)
        self.assertEqual(push.call_args.kwargs["mode"], 0o644)
        self.assertTrue(push.call_args.kwargs["atomic"])
        self.assertTrue(push.call_args.kwargs["verify_size"])

    def test_wait_for_adb_device_polls_until_device_state(self):
        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test",
            identifier="device-secret",
        )
        session._adb = "/fake/adb"
        results = [
            subprocess.CompletedProcess([], 1, b"", b"device not found"),
            subprocess.CompletedProcess([], 0, b"device\n", b""),
        ]
        with (
            patch.object(session, "_run_adb", side_effect=results) as run,
            patch.object(session._stop, "wait"),
        ):
            self.assertTrue(session._wait_for_adb_device(3.0))
        self.assertEqual(run.call_count, 2)

    def test_push_file_via_adbutils_uses_sync_push_and_env_host_port(self):
        fake_device = Mock()
        fake_device.sync.push.return_value = 90624
        fake_client = Mock()
        fake_client.device.return_value = fake_device
        fake_adbutils = Mock()
        fake_adbutils.AdbClient.return_value = fake_client

        with (
            patch.dict(
                "os.environ",
                {"ANDROID_ADB_SERVER_HOST": "127.0.0.1", "ANDROID_ADB_SERVER_PORT": "5039"},
                clear=False,
            ),
            patch.dict("sys.modules", {"adbutils": fake_adbutils}),
        ):
            pushed = push_file_via_adbutils(
                serial="xiaomi-14",
                local_path=Path("scrcpy-server.jar"),
                remote_path="/data/local/tmp/pmd-video-12345678.jar",
                timeout=10.0,
            )

        self.assertEqual(pushed, 90624)
        fake_adbutils.AdbClient.assert_called_once_with(
            host="127.0.0.1",
            port=5039,
            socket_timeout=10.0,
        )
        fake_client.device.assert_called_once_with(serial="xiaomi-14")
        fake_device.sync.push.assert_called_once_with(
            Path("scrcpy-server.jar"),
            "/data/local/tmp/pmd-video-12345678.jar",
            mode=0o644,
            check=False,
        )

    def test_push_file_via_adbutils_raises_mirror_error_when_missing_dependency(self):
        real_import = __import__

        def fake_import(name, *args, **kwargs):
            if name == "adbutils":
                raise ModuleNotFoundError("No module named 'adbutils'")
            return real_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=fake_import):
            with self.assertRaisesRegex(MirrorError, "adbutils"):
                push_file_via_adbutils(
                    serial="xiaomi-14",
                    local_path=Path("scrcpy-server.jar"),
                    remote_path="/data/local/tmp/pmd-video-12345678.jar",
                )

    def test_clipboard_watch_open_session_uses_adbutils_instead_of_adb_push(self):
        logs = []
        watch = AndroidClipboardWatch(
            identifier="device-secret",
            session_id="clip-1",
            adb_path="adb.exe",
            log=logs.append,
        )
        watch._adb = "adb.exe"
        adb_calls = []

        def fake_run_adb(*args, **kwargs):
            adb_calls.append(args)
            return subprocess.CompletedProcess([], 0, b"55123\n", b"")

        fake_proc = Mock()
        fake_proc.stdout = None
        fake_channel = Mock()
        with (
            patch("android_clipboard_watch.push_file_via_adbutils", return_value=90624) as push,
            patch.object(watch, "_run_adb", side_effect=fake_run_adb),
            patch("android_clipboard_watch.subprocess.Popen", return_value=fake_proc),
            patch.object(watch, "_connect_control", return_value=fake_channel),
        ):
            watch._open_session(Path("scrcpy-server.jar"))

        push.assert_called_once()
        self.assertEqual(push.call_args.kwargs["serial"], "device-secret")
        self.assertEqual(push.call_args.kwargs["local_path"], Path("scrcpy-server.jar"))
        self.assertTrue(push.call_args.kwargs["remote_path"].startswith("/data/local/tmp/pmd-clipboard-"))
        self.assertEqual(len(adb_calls), 1)
        self.assertEqual(adb_calls[0][0], "forward")
        self.assertEqual(watch._channel, fake_channel)
        self.assertTrue(any("push done transport=adbutils" in line and "pushedBytes=90624" in line for line in logs))
        self.assertFalse(any("device-secret" in line for line in logs))

    def test_clipboard_watch_push_error_sanitizes_device_id_and_raises_mirror_error(self):
        from adbutils.errors import AdbError

        logs = []
        watch = AndroidClipboardWatch(
            identifier="device-secret",
            session_id="clip-2",
            adb_path="adb.exe",
            log=logs.append,
        )
        watch._adb = "adb.exe"
        with patch(
            "android_clipboard_watch.push_file_via_adbutils",
            side_effect=AdbError("device-secret: device unauthorized"),
        ):
            with self.assertRaisesRegex(MirrorError, "无法准备 Android 剪贴板组件"):
                watch._open_session(Path("scrcpy-server.jar"))

        self.assertTrue(
            any("push failed transport=adbutils class=AdbError" in line and "<device>: device unauthorized" in line for line in logs),
            logs,
        )
        self.assertFalse(any("device-secret" in line for line in logs))

    def test_clipboard_watch_set_clipboard_delegates_to_control_channel(self):
        logs = []
        watch = AndroidClipboardWatch(
            identifier="device-secret",
            session_id="clip-3",
            adb_path="adb.exe",
            log=logs.append,
        )
        channel = Mock()
        channel.closed = False
        watch._channel = channel
        watch._started = True

        watch.set_clipboard("电脑文字🙂", paste=True)

        channel.set_clipboard.assert_called_once_with("电脑文字🙂", paste=True)
        self.assertFalse(any("电脑文字" in line or "device-secret" in line for line in logs))

    def test_clipboard_watch_set_clipboard_rejects_missing_or_stopped_channel(self):
        watch = AndroidClipboardWatch(
            identifier="device-secret",
            session_id="clip-4",
            adb_path="adb.exe",
            log=lambda _m: None,
        )
        with self.assertRaisesRegex(MirrorError, "剪贴板通道已断开"):
            watch.set_clipboard("文字", paste=True)

        channel = Mock()
        channel.closed = False
        watch._channel = channel
        watch._started = True
        watch._stopped = True
        with self.assertRaisesRegex(MirrorError, "剪贴板通道已断开"):
            watch.set_clipboard("文字", paste=True)
        channel.set_clipboard.assert_not_called()

    def test_start_raises_push_blocked_error_when_adb_push_oserror(self):
        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test",
            identifier="device-secret",
        )

        def fake_capture(_server):
            session._push_blocked = True
            session._push_blocked_winerror = 590
            session._fail("Windows 无法启动 ADB 文件推送（WinError 590）", phase="android-push")

        with (
            patch("android_video.scrcpy_server_path", return_value=Path("server.jar")),
            patch.object(session, "_resolve_tool", return_value="adb.exe"),
            patch.object(session, "_start_http_server"),
            patch.object(session, "_capture_video", side_effect=fake_capture),
            patch.object(session, "stop"),
        ):
            with self.assertRaises(AndroidPushBlockedError) as ctx:
                session.start()
        self.assertEqual(ctx.exception.winerror, 590)

    def test_wait_for_android_adb_device_retries_until_ready(self):
        calls = []

        def fake_run(*args, **kwargs):
            calls.append(args[0])
            if len(calls) == 1:
                return subprocess.CompletedProcess(args[0], 0, b"List of devices attached\n", b"")
            return subprocess.CompletedProcess(
                args[0], 0,
                b"List of devices attached\ndevice-secret\tdevice\n",
                b"",
            )

        with (
            patch("mirror.subprocess.run", side_effect=fake_run),
            patch("mirror.time.sleep"),
        ):
            ready = wait_for_android_adb_device("adb.exe", "device-secret", timeout=3.0)
        self.assertTrue(ready)
        self.assertEqual(len(calls), 2)

    def test_mirror_manager_falls_back_through_three_tiers_when_android_push_blocked(self):
        from android_screenrecord_h264 import AndroidScreenrecordH264Session

        logs = []
        manager = MirrorManager(log=logs.append)
        expected_sr_h264 = {
            "sessionId": "sr-h264-1",
            "url": "http://127.0.0.1:12345/stream/sr-h264-1",
            "deviceKey": "android:test",
            "deviceName": "Xiaomi 14",
            "deviceKind": "android",
            "width": 1200,
            "height": 2670,
            "fps": 30,
            "quality": "native",
            "transport": "h264",
            "controlTransport": "adb",
        }
        with (
            patch("android_video.scrcpy_server_path", return_value=Path("server.jar")),
            patch.object(
                AndroidVideoSession,
                "start",
                side_effect=AndroidPushBlockedError("WinError 590", winerror=590),
            ),
            patch.object(AndroidVideoSession, "stop") as scrcpy_stop,
            patch.object(
                AndroidScreenrecordH264Session,
                "start",
                return_value=expected_sr_h264,
            ) as sr_h264_start,
            patch.object(AndroidScreenrecordH264Session, "stop"),
            patch.object(MirrorSession, "start") as mjpeg_start,
        ):
            result = manager.start(
                device_key="android:test",
                device_kind="android",
                device_name="Xiaomi 14",
                identifier="device-secret",
                prefer_h264=True,
                audio=True,
            )
            self.assertEqual(result["transport"], "h264")
            self.assertEqual(result["controlTransport"], "adb")
            self.assertEqual(result["sessionId"], "sr-h264-1")
            scrcpy_stop.assert_called_once()
            sr_h264_start.assert_called_once()
            mjpeg_start.assert_not_called()
            self.assertFalse(manager.has_scrcpy_control("sr-h264-1", "android:test"))
            self.assertTrue(
                any(
                    "backend fallback from=scrcpy-h264 to=screenrecord-h264 reason=adb_push_blocked winerror=590"
                    in line
                    for line in logs
                ),
                logs,
            )
            manager.stop()

    def test_mirror_manager_falls_back_to_mjpeg_when_tier2_also_fails(self):
        from android_screenrecord_h264 import AndroidScreenrecordH264Session

        logs = []
        manager = MirrorManager(log=logs.append)
        expected_mjpeg = {
            "sessionId": "mjpeg-1",
            "url": "http://127.0.0.1:12345/stream/mjpeg-1",
            "deviceKey": "android:test",
            "deviceName": "Xiaomi 14",
            "deviceKind": "android",
            "width": 1200,
            "height": 2670,
            "fps": 60,
            "quality": "native",
            "transport": "mjpeg",
            "controlTransport": "adb",
        }
        with (
            patch("android_video.scrcpy_server_path", return_value=Path("server.jar")),
            patch.object(
                AndroidVideoSession,
                "start",
                side_effect=AndroidPushBlockedError("WinError 590", winerror=590),
            ),
            patch.object(AndroidVideoSession, "stop"),
            patch.object(
                AndroidScreenrecordH264Session,
                "start",
                side_effect=MirrorError("screenrecord h264 timeout"),
            ) as sr_h264_start,
            patch.object(AndroidScreenrecordH264Session, "stop") as sr_h264_stop,
            patch.object(MirrorSession, "start", return_value=expected_mjpeg) as mjpeg_start,
            patch.object(MirrorSession, "stop"),
        ):
            result = manager.start(
                device_key="android:test",
                device_kind="android",
                device_name="Xiaomi 14",
                identifier="device-secret",
                prefer_h264=True,
                audio=True,
            )
            self.assertEqual(result["transport"], "mjpeg")
            self.assertEqual(result["sessionId"], "mjpeg-1")
            sr_h264_start.assert_called_once()
            sr_h264_stop.assert_called_once()
            mjpeg_start.assert_called_once()
            self.assertTrue(
                any(
                    "backend fallback from=screenrecord-h264 to=screenrecord-mjpeg reason=start_failed"
                    in line
                    for line in logs
                ),
                logs,
            )
            manager.stop()

    def test_mirror_manager_retries_native_encoder_failure_at_1080p(self):
        from android_screenrecord_h264 import AndroidScreenrecordH264Session

        logs = []
        manager = MirrorManager(log=logs.append)
        attempts = []
        expected_1080p = {
            "sessionId": "scrcpy-1080p-1",
            "url": "http://127.0.0.1:12345/stream/scrcpy-1080p-1",
            "deviceKey": "android:test",
            "deviceName": "Xiaomi 14",
            "deviceKind": "android",
            "width": 1080,
            "height": 1800,
            "fps": 60,
            "quality": "1080p",
            "transport": "h264",
            "controlTransport": "scrcpy",
        }

        def fake_start(session_self):
            attempts.append(session_self.quality)
            if session_self.quality == "native":
                raise AndroidEncoderError("设备视频编码器不支持当前画质，请切换到 1080p 或 720p 后重试。")
            return expected_1080p

        with (
            patch("android_video.scrcpy_server_path", return_value=Path("server.jar")),
            patch.object(AndroidVideoSession, "start", new=fake_start),
            patch.object(AndroidVideoSession, "stop") as scrcpy_stop,
            patch.object(AndroidScreenrecordH264Session, "start") as sr_h264_start,
            patch.object(MirrorSession, "start") as mjpeg_start,
        ):
            result = manager.start(
                device_key="android:test",
                device_kind="android",
                device_name="Xiaomi 14",
                identifier="device-secret",
                prefer_h264=True,
                audio=True,
            )
            self.assertEqual(attempts, ["native", "1080p"])
            self.assertEqual(result["quality"], "1080p")
            self.assertEqual(result["transport"], "h264")
            self.assertEqual(result["controlTransport"], "scrcpy")
            scrcpy_stop.assert_called_once()
            sr_h264_start.assert_not_called()
            mjpeg_start.assert_not_called()
            self.assertTrue(
                any(
                    "backend fallback from=scrcpy-h264 to=scrcpy-h264 reason=encoder_unavailable "
                    "quality=native target=1080p class=AndroidEncoderError" in line
                    for line in logs
                ),
                logs,
            )
            self.assertFalse(any("device-secret" in line for line in logs))
            manager.stop()

    def test_mirror_manager_falls_back_to_screenrecord_after_encoder_downgrade_fails(self):
        from android_screenrecord_h264 import AndroidScreenrecordH264Session

        logs = []
        manager = MirrorManager(log=logs.append)
        attempts = []
        expected_sr_h264 = {
            "sessionId": "sr-h264-1",
            "url": "http://127.0.0.1:12345/stream/sr-h264-1",
            "deviceKey": "android:test",
            "deviceName": "Xiaomi 14",
            "deviceKind": "android",
            "width": 1200,
            "height": 2670,
            "fps": 30,
            "quality": "native",
            "transport": "h264",
            "controlTransport": "adb",
        }

        def fake_start(session_self):
            attempts.append(session_self.quality)
            raise AndroidEncoderError("设备视频编码器不支持当前画质，请切换到 1080p 或 720p 后重试。")

        with (
            patch("android_video.scrcpy_server_path", return_value=Path("server.jar")),
            patch.object(AndroidVideoSession, "start", new=fake_start),
            patch.object(AndroidVideoSession, "stop") as scrcpy_stop,
            patch.object(
                AndroidScreenrecordH264Session,
                "start",
                return_value=expected_sr_h264,
            ) as sr_h264_start,
            patch.object(AndroidScreenrecordH264Session, "stop"),
            patch.object(MirrorSession, "start") as mjpeg_start,
        ):
            result = manager.start(
                device_key="android:test",
                device_kind="android",
                device_name="Xiaomi 14",
                identifier="device-secret",
                prefer_h264=True,
                audio=True,
            )
            self.assertEqual(attempts, ["native", "1080p"])
            self.assertEqual(result["sessionId"], "sr-h264-1")
            self.assertEqual(result["quality"], "native")
            self.assertEqual(result["transport"], "h264")
            self.assertEqual(result["controlTransport"], "adb")
            self.assertEqual(scrcpy_stop.call_count, 2)
            sr_h264_start.assert_called_once()
            mjpeg_start.assert_not_called()
            self.assertTrue(
                any(
                    "backend fallback from=scrcpy-h264 to=screenrecord-h264 reason=encoder_unavailable "
                    "class=AndroidEncoderError" in line
                    for line in logs
                ),
                logs,
            )
            manager.stop()

    def test_mirror_manager_encoder_failure_final_message_is_not_push_error(self):
        from android_screenrecord_h264 import AndroidScreenrecordH264Session

        manager = MirrorManager(log=lambda _m: None)

        def fake_start(_session_self):
            raise AndroidEncoderError("设备视频编码器不支持当前画质，请切换到 1080p 或 720p 后重试。")

        with (
            patch("android_video.scrcpy_server_path", return_value=Path("server.jar")),
            patch.object(AndroidVideoSession, "start", new=fake_start),
            patch.object(AndroidVideoSession, "stop"),
            patch.object(
                AndroidScreenrecordH264Session,
                "start",
                side_effect=MirrorError("screenrecord h264 timeout"),
            ),
            patch.object(AndroidScreenrecordH264Session, "stop"),
            patch.object(MirrorSession, "start", side_effect=MirrorError("mjpeg timeout")),
            patch.object(MirrorSession, "stop"),
        ):
            with self.assertRaises(MirrorError) as ctx:
                manager.start(
                    device_key="android:test",
                    device_kind="android",
                    device_name="Xiaomi 14",
                    identifier="device-secret",
                    prefer_h264=True,
                )
        text = str(ctx.exception)
        self.assertIn("Android 视频编码器不支持当前画质，自动降低到 1080p 后仍失败", text)
        self.assertIn("mjpeg timeout", text)
        self.assertNotIn("ADB 文件推送失败", text)

    def test_mirror_manager_respects_no_fallback_env_for_encoder_error(self):
        from android_screenrecord_h264 import AndroidScreenrecordH264Session

        manager = MirrorManager(log=lambda _m: None)
        attempts = []

        def fake_start(session_self):
            attempts.append(session_self.quality)
            raise AndroidEncoderError("设备视频编码器不支持当前画质，请切换到 1080p 或 720p 后重试。")

        with (
            patch.dict("os.environ", {"PMD_ANDROID_VIDEO_NO_FALLBACK": "1"}),
            patch("android_video.scrcpy_server_path", return_value=Path("server.jar")),
            patch.object(AndroidVideoSession, "start", new=fake_start),
            patch.object(AndroidVideoSession, "stop"),
            patch.object(AndroidScreenrecordH264Session, "start") as sr_h264_start,
            patch.object(MirrorSession, "start") as mjpeg_start,
        ):
            with self.assertRaises(AndroidEncoderError):
                manager.start(
                    device_key="android:test",
                    device_kind="android",
                    device_name="Xiaomi 14",
                    identifier="device-secret",
                    prefer_h264=True,
                )
        self.assertEqual(attempts, ["native"])
        sr_h264_start.assert_not_called()
        mjpeg_start.assert_not_called()

    def test_mirror_manager_respects_no_fallback_env_for_android_push_blocked(self):
        from android_screenrecord_h264 import AndroidScreenrecordH264Session

        manager = MirrorManager(log=lambda _m: None)
        with (
            patch.dict("os.environ", {"PMD_ANDROID_VIDEO_NO_FALLBACK": "1"}),
            patch("android_video.scrcpy_server_path", return_value=Path("server.jar")),
            patch.object(
                AndroidVideoSession,
                "start",
                side_effect=AndroidPushBlockedError("WinError 590", winerror=590),
            ),
            patch.object(AndroidVideoSession, "stop"),
            patch.object(AndroidScreenrecordH264Session, "start") as sr_h264_start,
            patch.object(MirrorSession, "start") as mjpeg_start,
        ):
            with self.assertRaises(AndroidPushBlockedError):
                manager.start(
                    device_key="android:test",
                    device_kind="android",
                    device_name="Xiaomi 14",
                    identifier="device-secret",
                    prefer_h264=True,
                )
        sr_h264_start.assert_not_called()
        mjpeg_start.assert_not_called()


if __name__ == "__main__":
    unittest.main()

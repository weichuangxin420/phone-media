"""H.264 framing, resolution and backpressure; no device operations."""
import queue
import struct
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
from android_video import (  # noqa: E402
    AndroidPushBlockedError, AndroidVideoSession, CONFIG_FLAG, KEY_FLAG,
    CLIENT_PACKETS, MAX_GOP_BYTES, _Client, capture_max_size, h264_dimensions,
    scrcpy_server_path,
)
from mirror import MirrorError, MirrorManager, MirrorSession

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
            return subprocess.CompletedProcess([], 0, b"", b"")
        with patch.object(session, "_run_adb", side_effect=cancel_push) as adb, patch.object(session, "_cleanup_capture") as cleanup:
            session._capture_video(Path("server.jar"))
        self.assertEqual(adb.call_count, 1)
        self.assertEqual(adb.call_args.args[0], "push")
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

    def test_push_oserror_restarts_adb_server_and_retries_once(self):
        logs = []
        calls = []

        def fake_run(*args, **kwargs):
            calls.append(args[0])
            if args[0] == "push" and calls.count("push") == 1:
                error = OSError(22, "DebugActiveProcess failed")
                error.winerror = 590
                raise error
            return subprocess.CompletedProcess([], 0, b"", b"")

        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test",
            identifier="device-secret", log=logs.append,
        )
        with (
            patch.object(session, "_probe_adb_processes") as probe,
            patch.object(session, "_run_adb", side_effect=fake_run),
        ):
            result = session._adb_push_server(Path("server.jar"))
        self.assertEqual(result.returncode, 0)
        self.assertEqual(calls, ["push", "kill-server", "start-server", "push"])
        probe.assert_called_once()
        self.assertTrue(any("capture adb push failed attempt=1" in line and "winerror=590" in line for line in logs))
        self.assertTrue(any("capture adb push retry attempt=2" in line for line in logs))
        self.assertTrue(any("capture adb recover begin port=5037" in line for line in logs))
        self.assertTrue(any("capture adb recover command=kill-server rc=0" in line for line in logs))
        self.assertFalse(any("device-secret" in line for line in logs))

    def test_push_oserror_twice_logs_both_attempts_and_probes_each_time(self):
        logs = []
        calls = []

        def fake_run(*args, **kwargs):
            calls.append(args[0])
            error = OSError(22, "DebugActiveProcess failed")
            error.winerror = 590
            raise error

        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test",
            identifier="device-secret", log=logs.append,
        )
        with (
            patch.object(session, "_probe_adb_processes") as probe,
            patch.object(session, "_run_adb", side_effect=fake_run),
        ):
            with self.assertRaises(OSError):
                session._adb_push_server(Path("server.jar"))
        self.assertEqual(calls, ["push", "kill-server", "start-server", "push"])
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

    def test_push_failure_logs_sanitized_adb_output_and_stage(self):
        logs = []
        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test",
            identifier="device-secret", log=logs.append,
        )
        result = subprocess.CompletedProcess(
            [], 1, stdout=b"", stderr=b"device-secret: device offline"
        )
        with (
            patch.object(session, "_run_adb", return_value=result),
            patch.object(session, "_fail") as fail,
            patch.object(session, "_cleanup_capture"),
        ):
            session._capture_video(Path("server.jar"))
        self.assertEqual(fail.call_args.kwargs["phase"], "android-push")
        self.assertEqual(fail.call_args.kwargs["error_class"], "MirrorError")
        self.assertTrue(any("capture adb stage=push rc=1 output=<device>: device offline" in line for line in logs))
        self.assertFalse(any("device-secret" in line for line in logs))

    def test_winerror_590_with_healthy_adb_version_skips_kill_server(self):
        logs = []
        calls = []

        def fake_run(*args, **kwargs):
            calls.append(args[0])
            error = OSError(22, "DebugActiveProcess failed")
            error.winerror = 590
            raise error

        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test",
            identifier="device-secret", log=logs.append,
        )
        with (
            patch("android_video.os.name", "nt"),
            patch.object(session, "_probe_adb_processes", return_value=True) as probe,
            patch.object(session, "_run_adb", side_effect=fake_run),
        ):
            with self.assertRaises(OSError):
                session._adb_push_server(Path("server.jar"))
        self.assertEqual(calls, ["push"])
        probe.assert_called_once()
        self.assertTrue(any("skipRecover=1" in line for line in logs))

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

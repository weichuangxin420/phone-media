"""Native H.264 iPhone framing/lifecycle; no real-device calls."""
import io
import json
import os
import socket
import struct
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
from ios_coredevice_video import WindowsCoreDeviceVideoSession
from ios_video import IOSVideoSession, iphone_video_command, read_exact
from h264_transport import CONFIG_FLAG, KEY_FLAG, MAX_PACKET_BYTES, _Client
from mirror import MirrorError, MirrorManager


class PartialPipe(io.BytesIO):
    def read(self, count=-1):
        return super().read(min(count, 2))


class IOSVideoTests(unittest.TestCase):
    def session(self):
        return IOSVideoSession(device_key="iphone:test", device_kind="iphone", device_name="测试手机", identifier="test")

    def process(self, payload, code=0):
        # A generic Mock never reaches stderr EOF: its truthy read() result
        # makes the real drain thread spin and retain unbounded mock calls.
        process = Mock(stdout=PartialPipe(payload), stderr=io.BytesIO())
        process.wait.return_value = code
        process.poll.return_value = code
        return process

    def test_local_h264_socket_disables_nagle_before_streaming(self):
        session = self.session()
        handler = Mock()
        handler.wfile.write.side_effect = lambda _packet: session._stop.set()
        session.serve_client(handler)
        handler.connection.setsockopt.assert_called_once_with(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        handler.connection.settimeout.assert_called_once_with(2.0)
        self.assertEqual(session._video_clients, set())

    def test_short_edge_profiles_and_native_do_not_resize_to_long_edge(self):
        native = iphone_video_command("helper", "测试手机")
        self.assertEqual(native[native.index("--format") + 1], "h264")
        self.assertNotIn("--max-height", native)
        self.assertNotIn("--max-short-edge", native)
        self.assertEqual(native[native.index("--fps") + 1], "60")
        for quality, edge in (("1080p", "1080"), ("720p", "720")):
            command = iphone_video_command("helper", "测试手机", quality)
            self.assertEqual(command[command.index("--max-short-edge") + 1], edge)
            self.assertNotIn("--jpeg-quality", command)
        with self.assertRaises(MirrorError):
            iphone_video_command("helper", "")
        with self.assertRaises(MirrorError):
            iphone_video_command("helper", "测试手机", "broken")

    def test_partial_header_and_payload(self):
        self.assertEqual(read_exact(PartialPipe(b"abcdef"), 6), b"abcdef")
        with self.assertRaises(EOFError):
            read_exact(PartialPipe(b"abc"), 6)

    def test_native_stream_uses_same_keyframe_backpressure_as_android(self):
        session = self.session()
        config = b"\x00\x00\x00\x01\x67\x64\x00\x33"
        key = b"\x00\x00\x00\x01\x65key"
        packet = struct.pack(">III", 0x68323634, 1206, 2622)
        packet += struct.pack(">QI", CONFIG_FLAG, len(config)) + config
        packet += struct.pack(">QI", KEY_FLAG | 100, len(key)) + key
        # Cancellation after the first key avoids deliberately treating EOF as
        # a disconnected device; this is a pure in-memory protocol fixture.
        publish = session._publish_packet
        def once(flags, data):
            publish(flags, data)
            if flags & KEY_FLAG:
                session._stop.set()
        with patch.object(session, "_publish_packet", side_effect=once):
            session._read_video(self.process(packet))
        self.assertEqual((session._width, session._height), (1206, 2622))
        self.assertEqual(session._frames, 1)
        self.assertTrue(session._first_frame.is_set())
        self.assertEqual(session._gop[0][12:], config + key)
        self.assertEqual(session.status()["transport"], "h264")

    def test_oversized_packet_is_rejected_before_payload_is_read(self):
        session = self.session()
        payload = struct.pack(">IIIQI", 0x68323634, 1206, 2622, 0, MAX_PACKET_BYTES + 1)
        with patch.object(session, "_fail") as fail:
            session._read_video(self.process(payload))
        self.assertIn("超出", fail.call_args.args[0])

    def test_invalid_geometry_codec_and_truncated_payload_fail_closed(self):
        for payload in (
            struct.pack(">III", 0x68323634, 0, 0),
            struct.pack(">III", 0x68323635, 1206, 2622),
            struct.pack(">IIIQI", 0x68323634, 1206, 2622, 0, 100) + b"short",
        ):
            session = self.session()
            with patch.object(session, "_fail") as fail:
                session._read_video(self.process(payload))
            fail.assert_called_once()
            self.assertEqual(session._frames, 0)

    def test_permission_error_is_safe_and_actionable(self):
        session = self.session()
        with patch.object(session, "_fail") as fail:
            session._read_video(self.process(b"", code=10))
        self.assertIn("摄像头", fail.call_args.args[0])
        self.assertNotIn("测试手机", fail.call_args.args[0])

    def test_cancelled_reader_does_not_report_disconnect(self):
        session = self.session()
        session._stop.set()
        with patch.object(session, "_fail") as fail:
            session._read_video(self.process(b""))
        fail.assert_not_called()

    def test_native_fps_diagnostics_keep_only_allowed_frequency_counters(self):
        session = self.session()
        safe = b"[ios-capture] video samples=301 avDrops=4 pacingDrops=2 pressureDrops=3 submitted=296 ms=5011"
        process = Mock(stderr=io.BytesIO(b"secret phone identifier\n" + (safe + b"\n") * 25))
        with patch.object(session, "_log") as log:
            session._drain_native_stderr(process)
        self.assertEqual(log.call_count, 20)
        self.assertTrue(all(call.args == ("native " + safe.decode(),) for call in log.call_args_list))

    def test_stop_releases_cached_video_and_consumers(self):
        session = self.session()
        session._gop.append(b"frame")
        session._gop_bytes = 5
        session._video_clients.add(_Client())
        session.stop()
        session.stop()
        self.assertFalse(session._gop)
        self.assertEqual(session._gop_bytes, 0)
        self.assertFalse(session._video_clients)

    def test_default_audio_off_skips_listener_and_audio_args(self):
        session = self.session()
        process = self.process(b"")
        listener = Mock()
        with patch("ios_video.sys.platform", "darwin"), \
                patch("ios_video.ios_capture_helper_path", return_value="helper"), \
                patch("ios_video.subprocess.Popen", return_value=process), \
                patch("ios_video.iphone_video_command", return_value=["helper"]) as command, \
                patch.object(session, "_start_http_server"), \
                patch.object(session, "_read_video", side_effect=lambda _p: (setattr(session, "_frames", 1), session._first_frame.set())), \
                patch.object(session, "_start_audio_listener", listener):
            session.start()
        listener.assert_not_called()
        self.assertIsNone(command.call_args.kwargs["audio_port"])
        self.assertIsNone(command.call_args.kwargs["audio_token"])

    def test_audio_enabled_starts_listener_and_passes_audio_args(self):
        session = IOSVideoSession(
            device_key="iphone:test", device_kind="iphone", device_name="测试手机", identifier="test",
            audio=True,
        )
        process = self.process(b"")

        def fake_listener():
            session._audio_listener = Mock()
            session._audio_port = 45678
            session._audio_token = "a" * 32

        with patch("ios_video.sys.platform", "darwin"), \
                patch("ios_video.ios_capture_helper_path", return_value="helper"), \
                patch("ios_video.subprocess.Popen", return_value=process), \
                patch("ios_video.iphone_video_command", return_value=["helper"]) as command, \
                patch.object(session, "_start_http_server"), \
                patch.object(session, "_read_video", side_effect=lambda _p: (setattr(session, "_frames", 1), session._first_frame.set())), \
                patch.object(session, "_start_audio_listener", side_effect=fake_listener), \
                patch.object(session, "_accept_audio"):
            session.start()
        self.assertEqual(command.call_args.kwargs["audio_port"], 45678)
        self.assertEqual(command.call_args.kwargs["audio_token"], "a" * 32)

    def test_manager_switches_only_explicit_mac_iphone_sessions(self):
        with patch("mirror.sys.platform", "darwin"), patch.object(IOSVideoSession, "start", return_value={"transport": "h264"}), patch.object(IOSVideoSession, "stop"):
            manager = MirrorManager()
            result = manager.start(device_key="iphone:test", device_kind="iphone", device_name="测试手机", identifier="test", prefer_ios_h264=True)
            self.assertIsInstance(manager._session, IOSVideoSession)
            self.assertEqual(result["transport"], "h264")
            manager.stop()

    def test_manager_passes_audio_preference_to_session(self):
        with patch("mirror.sys.platform", "darwin"), \
                patch.object(IOSVideoSession, "start", return_value={"transport": "h264"}), \
                patch.object(IOSVideoSession, "stop"):
            manager = MirrorManager()
            manager.start(
                device_key="iphone:test", device_kind="iphone", device_name="测试手机",
                identifier="test", prefer_ios_h264=True, audio=True,
            )
            self.assertTrue(manager._session._audio_enabled)
            manager.stop()

    def test_manager_starts_control_preconnect_only_after_video_start(self):
        order = []

        def start_video(_session):
            order.append("video")
            return {"transport": "h264"}

        def start_control(_token):
            order.append("control")

        with patch("mirror.sys.platform", "darwin"), \
                patch.object(IOSVideoSession, "start", start_video), \
                patch.object(IOSVideoSession, "stop"):
            manager = MirrorManager()
            manager.start(device_key="iphone:test", device_kind="iphone", device_name="测试手机",
                          identifier="test", prefer_ios_h264=True,
                          on_ios_capture_started=start_control)
            self.assertEqual(order, ["video", "control"])
            manager.stop()

    def test_start_permission_timeout_cleans_up_process_and_server(self):
        session = self.session()
        process = self.process(b"")
        with patch("ios_video.sys.platform", "darwin"), patch("ios_video.ios_capture_helper_path", return_value="helper"), patch("ios_video.subprocess.Popen", return_value=process), patch.object(session, "_start_http_server"), patch.object(session, "_read_video", side_effect=lambda _p: session._first_frame.set()), patch.object(session, "stop") as stop:
            with self.assertRaises(MirrorError):
                session.start()
        stop.assert_called_once()
        for thread in session._threads:
            thread.join(timeout=1)
            self.assertFalse(thread.is_alive(), "测试不得遗留采集线程")


class WindowsCoreDeviceQualityAudioTests(unittest.TestCase):
    def test_quality_scales_only_display_and_audio_is_explicitly_unsupported(self):
        session = WindowsCoreDeviceVideoSession(
            device_key="iphone:test", device_kind="iphone", device_name="测试手机",
            identifier="test", quality="720p",
        )
        session._width, session._height = 1206, 2622
        status = session.status()
        self.assertEqual((status["width"], status["height"]), (1206, 2622))
        self.assertEqual((status["displayWidth"], status["displayHeight"]), (720, 1564))
        self.assertAlmostEqual(status["displayScale"], 720 / 1206)
        self.assertFalse(status["audioSupported"])
        self.assertEqual(status["audioReason"], "coredevice_windows_no_aac_eld_decoder")


@unittest.skipUnless(os.environ.get("PMD_IOS_CAPTURE_TEST"), "需要本次构建的 macOS 原生 helper")
class NativeGeometryTests(unittest.TestCase):
    def geometry(self, width, height, edge):
        result = subprocess.run([
            os.environ["PMD_IOS_CAPTURE_TEST"], "--check-geometry", "--width", str(width),
            "--height", str(height), "--max-short-edge", str(edge),
        ], capture_output=True, text=True, check=True, timeout=3)
        return json.loads(result.stdout)

    def test_portrait_does_not_round_720_down_to_718(self):
        self.assertEqual(self.geometry(1206, 2622, 720), {"width": 720, "height": 1564})
        self.assertEqual(self.geometry(1206, 2622, 1080), {"width": 1080, "height": 2348})

    def test_landscape_uses_the_same_short_edge(self):
        self.assertEqual(self.geometry(2622, 1206, 720), {"width": 1564, "height": 720})
        self.assertEqual(self.geometry(2622, 1206, 1080), {"width": 2348, "height": 1080})

    def test_native_and_smaller_screens_are_not_enlarged(self):
        self.assertEqual(self.geometry(1206, 2622, 0), {"width": 1206, "height": 2622})
        self.assertEqual(self.geometry(640, 1136, 1080), {"width": 640, "height": 1136})


@unittest.skipUnless(os.environ.get("PMD_IOS_CAPTURE_TEST"), "需要本次构建的 macOS 原生 helper")
class NativeCapturePacingTests(unittest.TestCase):
    def pace(self, points, fps=60):
        result = subprocess.run([
            os.environ["PMD_IOS_CAPTURE_TEST"], "--check-pacing", "--fps", str(fps),
            "--pts", ",".join(map(str, points)),
        ], capture_output=True, text=True, check=True, timeout=3)
        return json.loads(result.stdout)

    def test_60fps_capture_samples_do_not_depend_on_bunched_callback_arrivals(self):
        pts = [100 + frame / 60 for frame in range(120)]
        self.assertEqual(self.pace(pts), list(range(120)))
        # Old limiter dropped the third frame of aligned callback bursts despite 60fps source PTS.
        deadline = 0
        old_admitted = []
        for frame in range(len(pts)):
            wall = 100 + (frame // 3 * 3 + 2) / 60 + frame % 3 * .001
            if wall >= deadline - .002:
                deadline = max(deadline + 1 / 60, wall)
                old_admitted.append(frame)
        self.assertEqual(old_admitted, [index for index in range(120) if index % 3 != 2])

    def test_fast_source_respects_target_without_dropping_slow_source(self):
        self.assertEqual(self.pace([frame / 120 for frame in range(120)]), list(range(0, 120, 2)))
        self.assertEqual(self.pace([frame / 30 for frame in range(30)]), list(range(30)))

    def test_no_duplicate_regressing_or_synthetic_frames_at_gap(self):
        self.assertEqual(self.pace([0, 0, -1, .017, .010, 2.0, 2.0, 2.017]), [0, 3, 5, 7])


if __name__ == "__main__":
    unittest.main()

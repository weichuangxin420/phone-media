"""投屏模块的纯单元测试：不启动 ffmpeg/adb，也不依赖真实设备。

运行：
    python3 -m unittest discover -s desktop/tests
"""
from __future__ import annotations

import io
import json
import os
import queue
import struct
import sys
import tempfile
import threading
import time
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "desktop" / "python"))

import mirror  # noqa: E402


def fake_jpeg(width: int, height: int, payload: bytes = b"") -> bytes:
    """构造带合法 SOF0 的最小 JPEG 字节串。"""
    sof = b"\xff\xc0" + struct.pack(">H", 17) + b"\x08" + struct.pack(">HH", height, width) + b"\x03\x01\x11\x00\x02\x11\x01\x03\x11\x01"
    return b"\xff\xd8" + b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00" + sof + (payload or b"\x00\x00") + b"\xff\xd9"


class JpegFramingTests(unittest.TestCase):
    def test_extracts_multiple_frames_and_keeps_partial_tail(self) -> None:
        first = fake_jpeg(324, 720, b"a")
        second = fake_jpeg(324, 720, b"b")
        frames, rest = mirror.extract_jpeg_frames(first + second + b"\xff\xd8\xff")
        self.assertEqual(frames, [first, second])
        self.assertEqual(rest, b"\xff\xd8\xff")

    def test_drops_bytes_before_first_soi(self) -> None:
        frame = fake_jpeg(10, 20)
        frames, rest = mirror.extract_jpeg_frames(b"noise" + frame)
        self.assertEqual(frames, [frame])
        self.assertEqual(rest, b"")

    def test_returns_empty_rest_without_soi(self) -> None:
        frames, rest = mirror.extract_jpeg_frames(b"no jpeg at all")
        self.assertEqual(frames, [])
        self.assertEqual(rest, b"")

    def test_partial_frame_is_not_emitted(self) -> None:
        frame = fake_jpeg(10, 20)
        frames, rest = mirror.extract_jpeg_frames(frame[:-2])
        self.assertEqual(frames, [])
        self.assertTrue(rest.startswith(b"\xff\xd8"))

    def test_caps_unterminated_buffer(self) -> None:
        oversized = b"\xff\xd8" + b"x" * (mirror.MAX_BUFFER_BYTES + 128)
        frames, rest = mirror.extract_jpeg_frames(oversized)
        self.assertEqual(frames, [])
        # 超限的未完成帧整段丢弃，等下一个 SOI 重新同步。
        self.assertEqual(rest, b"")

    def test_keeps_trailing_ff_as_soi_prefix(self) -> None:
        frames, rest = mirror.extract_jpeg_frames(b"noise\xff")
        self.assertEqual(frames, [])
        self.assertEqual(rest, b"\xff")

    def test_reassembles_soi_split_between_chunks(self) -> None:
        frame = fake_jpeg(10, 20)
        frames, rest = mirror.extract_jpeg_frames(b"noise\xff")
        self.assertEqual(frames, [])
        self.assertEqual(rest, b"\xff")
        # 下一块以 0xD8 开头，与上一块保留的 0xFF 拼成完整 SOI。
        frames, rest = mirror.extract_jpeg_frames(rest + frame[1:])
        self.assertEqual(frames, [frame])
        self.assertEqual(rest, b"")

    def test_completes_frame_when_eoi_is_split_across_chunks(self) -> None:
        frame = fake_jpeg(10, 20)
        frames, rest = mirror.extract_jpeg_frames(frame[:-1])
        self.assertEqual(frames, [])
        self.assertEqual(rest, frame[:-1])
        frames, rest = mirror.extract_jpeg_frames(rest + b"\xd9")
        self.assertEqual(frames, [frame])
        self.assertEqual(rest, b"")

    def test_reassembles_valid_jpeg_split_in_the_middle(self) -> None:
        frame = fake_jpeg(10, 20)
        cut = len(frame) // 2
        frames, rest = mirror.extract_jpeg_frames(frame[:cut])
        self.assertEqual(frames, [])
        self.assertTrue(rest.startswith(b"\xff\xd8"))
        frames, rest = mirror.extract_jpeg_frames(rest + frame[cut:])
        self.assertEqual(frames, [frame])
        self.assertEqual(rest, b"")


class JpegDimensionTests(unittest.TestCase):
    def test_reads_sof_size(self) -> None:
        self.assertEqual(mirror.jpeg_dimensions(fake_jpeg(324, 720)), (324, 720))

    def test_rejects_non_jpeg(self) -> None:
        self.assertIsNone(mirror.jpeg_dimensions(b"not a jpeg"))

    def test_rejects_truncated_segment(self) -> None:
        frame = fake_jpeg(10, 20)
        self.assertIsNone(mirror.jpeg_dimensions(frame[:8]))


class EncoderCommandTests(unittest.TestCase):
    def test_android_encoder_shape(self) -> None:
        command = mirror.android_encoder_command("/opt/homebrew/bin/ffmpeg")
        self.assertEqual(command[0], "/opt/homebrew/bin/ffmpeg")
        self.assertIn("pipe:0", command)
        self.assertNotIn("-vf", command)
        self.assertNotIn("-r", command)
        self.assertIn("mjpeg", command)
        self.assertEqual(command[command.index("-fps_mode") + 1], "passthrough")
        self.assertEqual(command[command.index("-flush_packets") + 1], "1")
        self.assertEqual(command[-1], "pipe:1")

    def test_encoders_keep_native_resolution_and_source_timing(self) -> None:
        self.assertEqual(mirror.MIRROR_JPEG_QUALITY, 3)
        for command in (
            mirror.android_encoder_command("/usr/bin/ffmpeg"),
            mirror.iphone_encoder_command("/usr/bin/ffmpeg", 3),
        ):
            # 原生分辨率：既不能缩放，也不能用 -r 复制帧凑帧率；Android 还会
            # 关掉 ffmpeg 的 CFR25 默认（passthrough），避免丢源帧。
            self.assertNotIn("-vf", command)
            self.assertNotIn("-r", command)
            self.assertEqual(command[command.index("-q:v") + 1], "3")

    def test_android_capture_requests_high_bitrate(self) -> None:
        command = mirror.android_capture_command("/opt/homebrew/bin/adb", "SERIAL-1234")
        self.assertEqual(command[:4], ["/opt/homebrew/bin/adb", "-s", "SERIAL-1234", "exec-out"])
        self.assertEqual(command[command.index("--bit-rate") + 1], "50000000")
        self.assertEqual(command[command.index("--time-limit") + 1], "0")
        self.assertIn("h264", command)

    def test_iphone_encoder_uses_avfoundation_index(self) -> None:
        command = mirror.iphone_encoder_command("/usr/bin/ffmpeg", 3)
        self.assertIn("avfoundation", command)
        self.assertIn("3:none", command)
        self.assertIn("mjpeg", command)
        self.assertEqual(command[command.index("-framerate") + 1], "30")


class QualityProfileTests(unittest.TestCase):
    def test_normalizes_none_and_empty_to_native(self) -> None:
        self.assertEqual(mirror.normalize_quality(None), "native")
        self.assertEqual(mirror.normalize_quality(""), "native")
        self.assertEqual(mirror.normalize_quality("   "), "native")
        self.assertEqual(mirror.normalize_quality(" native "), "native")

    def test_accepts_only_three_exact_tiers(self) -> None:
        self.assertEqual(mirror.MIRROR_QUALITIES, ("native", "1080p", "720p"))
        for quality in mirror.MIRROR_QUALITIES:
            self.assertEqual(mirror.normalize_quality(quality), quality)
        for invalid in ("4k", "1080P", "1440p", "ultra"):
            with self.assertRaises(mirror.MirrorError) as raised:
                mirror.normalize_quality(invalid)
            self.assertIn("画质", str(raised.exception))
            self.assertIn("native", str(raised.exception))

    def test_rejects_non_string_quality(self) -> None:
        with self.assertRaises(mirror.MirrorError):
            mirror.normalize_quality(4)  # type: ignore[arg-type]

    def test_profile_values_and_mapping_access(self) -> None:
        expected = {
            "native": (None, None, 3, 50_000_000),
            "1080p": (1080, 30, 4, 20_000_000),
            "720p": (720, 30, 5, 10_000_000),
        }
        for quality, (height, fps, jpeg_quality, bitrate) in expected.items():
            profile = mirror.quality_profile(quality)
            self.assertEqual(profile.name, quality)
            self.assertEqual(profile.height, height)
            self.assertEqual(profile.fps, fps)
            self.assertEqual(profile.jpeg_quality, jpeg_quality)
            self.assertEqual(profile.bitrate, bitrate)
            # 冻结 dataclass 同时兼容字典式读取。
            self.assertEqual(profile["height"], height)
            self.assertEqual(dict(profile)["bitrate"], bitrate)
            self.assertEqual(profile.get("fps"), fps)
            self.assertEqual(profile.get("missing", "fallback"), "fallback")
            with self.assertRaises(KeyError):
                profile["missing"]
        self.assertEqual(mirror.quality_profile().name, "native")
        self.assertEqual(mirror.quality_profile(None).name, "native")
        with self.assertRaises(mirror.MirrorError):
            mirror.quality_profile("4k")

    def test_profile_is_frozen(self) -> None:
        profile = mirror.quality_profile("720p")
        with self.assertRaises(FrozenInstanceError):
            profile.height = 1080  # type: ignore[misc]


class QualityCommandTests(unittest.TestCase):
    FFMPEG = "/usr/bin/ffmpeg"
    ADB = "/usr/bin/adb"
    EXPECTED = {
        "native": (None, None, 3, 50_000_000),
        "1080p": (1080, 30, 4, 20_000_000),
        "720p": (720, 30, 5, 10_000_000),
    }

    def test_android_commands_follow_quality_tier(self) -> None:
        for quality, (height, fps, jpeg_quality, bitrate) in self.EXPECTED.items():
            encoder = mirror.android_encoder_command(self.FFMPEG, quality)
            capture = mirror.android_capture_command(self.ADB, "SERIAL-1234", quality)
            self.assertEqual(capture[capture.index("--bit-rate") + 1], str(bitrate))
            self.assertEqual(encoder[encoder.index("-q:v") + 1], str(jpeg_quality))
            if height is None:
                self.assertNotIn("-vf", encoder)
                # native 不能按 ffmpeg 默认 CFR25 抽帧：passthrough 先保留所有源帧，
                # 再由 Python 侧的 60Hz 节流器决定发送节奏。
                self.assertNotIn("-use_wallclock_as_timestamps", encoder)
                self.assertEqual(encoder[encoder.index("-fps_mode") + 1], "passthrough")
            else:
                self.assertEqual(encoder[encoder.index("-vf") + 1], f"scale=-2:{height}")
                self.assertLess(
                    encoder.index("-use_wallclock_as_timestamps"), encoder.index("-i")
                )
                self.assertEqual(
                    encoder[encoder.index("-use_wallclock_as_timestamps") + 1], "1"
                )
            if fps is None:
                self.assertNotIn("-r", encoder)
            else:
                self.assertEqual(encoder[encoder.index("-r") + 1], str(fps))
            self.assertEqual(encoder[encoder.index("-flush_packets") + 1], "1")
            self.assertEqual(encoder[-1], "pipe:1")

    def test_iphone_encoder_follows_quality_tier(self) -> None:
        for quality, (height, fps, jpeg_quality, _bitrate) in self.EXPECTED.items():
            command = mirror.iphone_encoder_command(self.FFMPEG, 4, quality)
            self.assertIn("4:none", command)
            self.assertEqual(command[command.index("-framerate") + 1], "30")
            self.assertEqual(command[command.index("-q:v") + 1], str(jpeg_quality))
            if height is None:
                self.assertNotIn("-vf", command)
            else:
                self.assertEqual(command[command.index("-vf") + 1], f"scale=-2:{height}")
            if fps is None:
                self.assertNotIn("-r", command)
            else:
                # 只限制输出帧率，不能把 -r 放到 -i 前面变成输入选项。
                self.assertGreater(command.index("-r"), command.index("-i"))
                self.assertEqual(command[command.index("-r") + 1], str(fps))

    def test_bootstrap_jpeg_uses_same_quality_tier(self) -> None:
        for quality, (height, fps, jpeg_quality, _bitrate) in self.EXPECTED.items():
            command = mirror.png_to_jpeg_command(self.FFMPEG, quality)
            self.assertEqual(command[command.index("-q:v") + 1], str(jpeg_quality))
            self.assertEqual(command[command.index("-frames:v") + 1], "1")
            if height is None:
                self.assertNotIn("-vf", command)
            else:
                self.assertEqual(command[command.index("-vf") + 1], f"scale=-2:{height}")
            if fps is None:
                self.assertNotIn("-r", command)
            else:
                self.assertEqual(command[command.index("-r") + 1], str(fps))

    def test_defaults_remain_native(self) -> None:
        android = mirror.android_encoder_command(self.FFMPEG)
        iphone = mirror.iphone_encoder_command(self.FFMPEG, 0)
        bootstrap = mirror.png_to_jpeg_command(self.FFMPEG)
        capture = mirror.android_capture_command(self.ADB, "SERIAL-1234")
        for command in (android, iphone, bootstrap):
            self.assertNotIn("-vf", command)
            self.assertNotIn("-r", command)
            self.assertEqual(command[command.index("-q:v") + 1], "3")
        self.assertEqual(capture[capture.index("--bit-rate") + 1], "50000000")

    def test_invalid_quality_is_rejected_by_every_builder(self) -> None:
        builders = (
            lambda: mirror.android_encoder_command(self.FFMPEG, "4k"),
            lambda: mirror.android_capture_command(self.ADB, "SERIAL-1234", "4k"),
            lambda: mirror.iphone_encoder_command(self.FFMPEG, 0, "4k"),
            lambda: mirror.png_to_jpeg_command(self.FFMPEG, "4k"),
        )
        for build in builders:
            with self.assertRaises(mirror.MirrorError):
                build()


class AvfoundationDeviceTests(unittest.TestCase):
    def test_parses_video_devices_and_stops_at_audio(self) -> None:
        stderr = (
            "AVFoundation video devices:\n"
            "[0] FaceTime HD Camera\n"
            "[2] iPhone Camera\n"
            "AVFoundation audio devices:\n"
            "[1] Built-in Microphone\n"
        )
        result = SimpleNamespace(stderr=stderr, stdout="", returncode=0)
        with mock.patch.object(mirror.subprocess, "run", return_value=result) as run:
            devices = mirror.avfoundation_video_devices("/usr/bin/ffmpeg")
        self.assertEqual(devices, [(0, "FaceTime HD Camera"), (2, "iPhone Camera")])
        self.assertEqual(run.call_args.args[0][:4], ["/usr/bin/ffmpeg", "-hide_banner", "-f", "avfoundation"])

    def test_returns_empty_when_ffmpeg_fails(self) -> None:
        with mock.patch.object(mirror.subprocess, "run", side_effect=OSError("missing")):
            self.assertEqual(mirror.avfoundation_video_devices("/nope/ffmpeg"), [])


class IphoneCaptureSelectionTests(unittest.TestCase):
    """多台 iPhone 时必须按设备标识唯一选择，不能退回列表第一台。"""

    def make_iphone_session(self, identifier: str, device_name: str) -> mirror.MirrorSession:
        return mirror.MirrorSession(
            device_key="iphone:test",
            device_kind="iphone",
            device_name=device_name,
            identifier=identifier,
            log=lambda _message: None,
        )

    def test_selects_iphone_by_identifier_embedded_in_device_name(self) -> None:
        devices = [(0, "Bob's iPhone"), (2, "UDID-ALICE's iPhone")]
        self.assertEqual(
            mirror.select_iphone_capture_device(devices, "udid-alice", "手机"),
            (2, "UDID-ALICE's iPhone"),
        )

    def test_selects_matching_iphone_name_case_and_quote_insensitively(self) -> None:
        devices = [(0, "Bob's iPhone"), (2, "Alice's iPhone")]
        self.assertEqual(
            mirror.select_iphone_capture_device(devices, "UDID-ALICE", "alice’s  IPHONE"),
            (2, "Alice's iPhone"),
        )

    def test_refuses_two_iphones_that_cannot_be_distinguished(self) -> None:
        devices = [(0, "iPhone"), (1, "iPhone")]
        with self.assertRaises(mirror.MirrorError) as raised:
            mirror.select_iphone_capture_device(devices, "UDID-ALICE", "iPhone")
        message = str(raised.exception)
        self.assertIn("检测到多台 iPhone", message)
        self.assertIn("无法按设备标识唯一选择投屏通道", message)
        self.assertIn("请断开其他 iPhone 后重试", message)

    def test_refuses_two_iphones_with_same_name_and_ffmpeg_suffix(self) -> None:
        devices = [(0, "Alice's iPhone"), (1, "Alice's iPhone (2)")]
        with self.assertRaises(mirror.MirrorError):
            mirror.select_iphone_capture_device(devices, "UDID-ALICE", "Alice's iPhone")

    def test_empty_identifier_does_not_fall_back_to_first_iphone(self) -> None:
        devices = [(0, "Alice's iPhone"), (1, "Bob's iPhone")]
        with self.assertRaises(mirror.MirrorError):
            mirror.select_iphone_capture_device(devices, "", "Alice's iPhone")

    def test_single_iphone_rejects_when_identifier_and_name_do_not_match(self) -> None:
        devices = [(0, "FaceTime HD Camera"), (3, "Alice's iPhone")]
        with self.assertRaises(mirror.MirrorError) as raised:
            mirror.select_iphone_capture_device(devices, "UDID-BOB", "Bob's iPhone")
        message = str(raised.exception)
        self.assertIn("无法确认目标 iPhone 的 AVFoundation 通道", message)
        self.assertIn("当前可用视频设备", message)

    def test_single_iphone_matches_by_identifier_even_when_name_differs(self) -> None:
        devices = [(0, "FaceTime HD Camera"), (3, "UDID-ALICE's iPhone")]
        self.assertEqual(
            mirror.select_iphone_capture_device(devices, "udid-alice", "完全不同的名字"),
            (3, "UDID-ALICE's iPhone"),
        )

    def test_single_iphone_matches_by_name_without_identifier(self) -> None:
        devices = [(0, "FaceTime HD Camera"), (3, "Alice's iPhone")]
        self.assertEqual(
            mirror.select_iphone_capture_device(devices, "", "Alice’s iPhone"),
            (3, "Alice's iPhone"),
        )

    def test_matches_ffmpeg_display_suffix_for_unique_device(self) -> None:
        devices = [(0, "Alice's iPhone (2)"), (1, "Bob's iPhone")]
        self.assertEqual(
            mirror.select_iphone_capture_device(devices, "UDID-ALICE", "Alice's iPhone"),
            (0, "Alice's iPhone (2)"),
        )

    def test_matches_unique_containment_such_as_camera_suffix(self) -> None:
        devices = [(0, "Alice's iPhone Camera"), (1, "Bob's iPhone")]
        self.assertEqual(
            mirror.select_iphone_capture_device(devices, "UDID-ALICE", "Alice's iPhone"),
            (0, "Alice's iPhone Camera"),
        )

    def test_returns_none_when_no_iphone_channel_exists(self) -> None:
        self.assertIsNone(
            mirror.select_iphone_capture_device([(0, "FaceTime HD Camera")], "UDID", "iPhone")
        )

    def test_capture_commands_uses_selected_channel(self) -> None:
        session = self.make_iphone_session("UDID-ALICE", "Alice's iPhone")
        devices = [(0, "Bob's iPhone"), (3, "Alice's iPhone")]
        with mock.patch.object(mirror, "_which", return_value="/usr/bin/ffmpeg"), mock.patch.object(
            mirror, "avfoundation_video_devices", return_value=devices
        ):
            adb, producer, encoder = session._capture_commands()
        self.assertIsNone(adb)
        self.assertIsNone(producer)
        self.assertIsNotNone(encoder)
        assert encoder is not None
        self.assertIn("3:none", encoder)

    def test_capture_commands_refuses_ambiguous_iphone_before_spawning(self) -> None:
        session = self.make_iphone_session("UDID-ALICE", "iPhone")
        devices = [(0, "iPhone"), (1, "iPhone")]
        with mock.patch.object(mirror, "_which", return_value="/usr/bin/ffmpeg"), mock.patch.object(
            mirror, "avfoundation_video_devices", return_value=devices
        ), mock.patch.object(mirror.subprocess, "Popen") as popen:
            with self.assertRaises(mirror.MirrorError):
                session._capture_commands()
        popen.assert_not_called()

    def test_capture_commands_prefers_injected_ffmpeg_path(self) -> None:
        session = mirror.MirrorSession(
            device_key="iphone:test",
            device_kind="iphone",
            device_name="Alice's iPhone",
            identifier="UDID-ALICE",
            ffmpeg_path="/opt/custom/bin/ffmpeg",
            log=lambda _message: None,
        )
        with mock.patch.object(
            mirror,
            "_which",
            side_effect=AssertionError("显式 ffmpeg 路径不应再查 PATH"),
        ) as which, mock.patch.object(
            mirror, "avfoundation_video_devices", return_value=[(3, "Alice's iPhone")]
        ) as list_devices:
            adb, producer, encoder = session._capture_commands()
        self.assertIsNone(adb)
        self.assertIsNone(producer)
        self.assertIsNotNone(encoder)
        assert encoder is not None
        self.assertEqual(encoder[0], "/opt/custom/bin/ffmpeg")
        list_devices.assert_called_once_with("/opt/custom/bin/ffmpeg")
        which.assert_not_called()



class IosCaptureHelperTests(unittest.TestCase):
    """原生 helper 的发现、设备唯一选择与命令形状。"""

    HELPER = "/opt/pmd/bin/pmd-ios-capture"
    DEVICE = {
        "name": "Alice's iPhone",
        "uniqueId": "E28306A4-F6C1-4841-A464-86CAC3E7F2ED",
        "model": "iOS Device",
    }

    def test_helper_path_honours_env_override(self) -> None:
        with tempfile.NamedTemporaryFile(prefix="pmd-ios-", delete=False) as handle:
            path = handle.name
        try:
            os.chmod(path, 0o755)
            with mock.patch.dict(os.environ, {"PMD_IOS_CAPTURE": path}):
                self.assertEqual(mirror.ios_capture_helper_path(), path)
        finally:
            os.unlink(path)

    def test_helper_path_returns_none_for_missing_override(self) -> None:
        with mock.patch.dict(os.environ, {"PMD_IOS_CAPTURE": "/nope/pmd-ios-capture"}):
            self.assertIsNone(mirror.ios_capture_helper_path())

    def test_ios_capture_devices_parses_json(self) -> None:
        completed = SimpleNamespace(returncode=0, stdout=json.dumps([self.DEVICE]))
        with mock.patch.object(
            mirror.subprocess, "run", return_value=completed
        ) as run:
            self.assertEqual(mirror.ios_capture_devices(self.HELPER), [self.DEVICE])
        # 首次调用会在 helper 内等待用户点“允许”，不能按 8 秒杀掉。
        self.assertEqual(
            run.call_args.kwargs["timeout"],
            mirror.IPHONE_CAPTURE_LIST_TIMEOUT_SECONDS,
        )
        self.assertGreaterEqual(
            mirror.IPHONE_CAPTURE_LIST_TIMEOUT_SECONDS,
            mirror.IPHONE_CAPTURE_PERMISSION_WAIT_SECONDS,
        )

    def test_ios_capture_devices_rejects_component_failures(self) -> None:
        for completed in (
            SimpleNamespace(returncode=1, stdout=json.dumps([self.DEVICE])),
            SimpleNamespace(returncode=0, stdout="not json"),
            SimpleNamespace(returncode=0, stdout=json.dumps({"name": "x"})),
        ):
            with mock.patch.object(mirror.subprocess, "run", return_value=completed):
                with self.assertRaises(mirror.MirrorError):
                    mirror.ios_capture_devices(self.HELPER)

    def test_ios_capture_devices_accepts_successful_empty_list(self) -> None:
        for payload in ([], [{"name": "no id"}]):
            with mock.patch.object(
                mirror.subprocess, "run",
                return_value=SimpleNamespace(returncode=0, stdout=json.dumps(payload)),
            ):
                self.assertEqual(mirror.ios_capture_devices(self.HELPER), [])

    def test_ios_capture_devices_distinguishes_mac_permission_errors(self) -> None:
        for code, message in ((10, "Mac 未允许"), (11, "授权超时")):
            completed = SimpleNamespace(returncode=code, stdout="", stderr="PRIVATE-DEVICE-ID")
            with mock.patch.object(mirror.subprocess, "run", return_value=completed):
                with self.assertRaisesRegex(mirror.MirrorError, message) as raised:
                    mirror.ios_capture_devices(self.HELPER)
            self.assertNotIn("PRIVATE-DEVICE-ID", str(raised.exception))

    def test_ios_capture_devices_handles_subprocess_failure(self) -> None:
        with mock.patch.object(
            mirror.subprocess,
            "run",
            side_effect=mirror.subprocess.TimeoutExpired(self.HELPER, 8),
        ):
            with self.assertRaisesRegex(mirror.MirrorError, "超时"):
                mirror.ios_capture_devices(self.HELPER)
        with mock.patch.object(mirror.subprocess, "run", side_effect=OSError("PRIVATE-PATH")):
            with self.assertRaisesRegex(mirror.MirrorError, "无法启动") as raised:
                mirror.ios_capture_devices(self.HELPER)
        self.assertNotIn("PRIVATE-PATH", str(raised.exception))

    def test_selects_single_device_by_normalized_name(self) -> None:
        devices = [
            {"name": "Bob's iPhone", "uniqueId": "bob", "model": "iOS Device"},
            self.DEVICE,
        ]
        self.assertEqual(
            mirror.select_ios_capture_device(devices, "alice’s  IPHONE"),
            self.DEVICE,
        )

    def test_refuses_name_mismatch(self) -> None:
        with self.assertRaises(mirror.MirrorError) as raised:
            mirror.select_ios_capture_device([self.DEVICE], "Bob's iPhone")
        self.assertIn("无法确认目标 iPhone 的屏幕采集设备", str(raised.exception))

    def test_refuses_ambiguous_names(self) -> None:
        devices = [
            self.DEVICE,
            {"name": "Alice's iPhone (2)", "uniqueId": "other", "model": "iOS Device"},
        ]
        with self.assertRaises(mirror.MirrorError) as raised:
            mirror.select_ios_capture_device(devices, "Alice's iPhone")
        self.assertIn("检测到多台 iPhone", str(raised.exception))

    def test_refuses_empty_device_name(self) -> None:
        with self.assertRaises(mirror.MirrorError):
            mirror.select_ios_capture_device([self.DEVICE], "")

    def test_capture_command_maps_quality_profile(self) -> None:
        native = mirror.iphone_capture_command(self.HELPER, "Alice's iPhone")
        self.assertEqual(
            native,
            [self.HELPER, "--device-name", "Alice's iPhone", "--fps", "30", "--jpeg-quality", "0.72"],
        )
        low = mirror.iphone_capture_command(self.HELPER, "Alice's iPhone", "720p")
        self.assertEqual(low[low.index("--max-height") + 1], "720")
        self.assertEqual(low[low.index("--jpeg-quality") + 1], "0.5")

    def test_capture_commands_prefers_native_helper(self) -> None:
        session = mirror.MirrorSession(
            device_key="iphone:test",
            device_kind="iphone",
            device_name="Alice's iPhone",
            identifier="UDID-ALICE",
            log=lambda _message: None,
        )
        with mock.patch.object(
            mirror, "ios_capture_helper_path", return_value=self.HELPER
        ), mock.patch.object(
            mirror, "ios_capture_devices", side_effect=AssertionError("采集前不能启动独立 --list 进程")
        ), mock.patch.object(
            mirror,
            "avfoundation_video_devices",
            side_effect=AssertionError("有原生 helper 时不应回退 ffmpeg"),
        ), mock.patch.object(
            mirror, "_which", side_effect=AssertionError("不应查 ffmpeg")
        ):
            adb, producer, encoder = session._capture_commands()
        self.assertIsNone(adb)
        self.assertIsNone(producer)
        assert encoder is not None
        self.assertEqual(encoder[0], self.HELPER)
        self.assertIn("--device-name", encoder)
        self.assertIn("Alice's iPhone", encoder)
        self.assertNotIn("--unique-id", encoder)

    def test_capture_commands_rejects_missing_target_name(self) -> None:
        session = mirror.MirrorSession(
            device_key="iphone:test",
            device_kind="iphone",
            device_name="",
            identifier="UDID-ALICE",
            log=lambda _message: None,
        )
        with mock.patch.object(
            mirror, "ios_capture_helper_path", return_value=self.HELPER
        ), mock.patch.object(mirror, "ios_capture_devices", return_value=[]):
            with self.assertRaises(mirror.MirrorError) as raised:
                session._capture_commands()
        self.assertIn("设备名称", str(raised.exception))


class SessionTests(unittest.TestCase):
    def make_session(self, **overrides: object) -> mirror.MirrorSession:
        kwargs: dict[str, object] = {
            "device_key": "android:test",
            "device_kind": "android",
            "device_name": "Test Phone",
            "identifier": "SERIAL-1234",
            "log": lambda _message: None,
        }
        kwargs.update(overrides)
        return mirror.MirrorSession(**kwargs)  # type: ignore[arg-type]

    def test_authorized_path_requires_exact_token(self) -> None:
        session = self.make_session()
        session._port = 45678
        self.assertTrue(session.authorized_path("/stream/" + session.token))
        self.assertFalse(session.authorized_path("/stream/not-the-token"))
        self.assertFalse(session.authorized_path("/"))
        self.assertFalse(session.authorized_path("/stream/" + session.token + "/extra"))

    def test_status_before_start_is_inactive(self) -> None:
        status = self.make_session().status()
        self.assertFalse(status["active"])
        self.assertEqual(status["frames"], 0)
        self.assertEqual(status["sentFrames"], 0)
        self.assertIsNone(status["error"])
        self.assertEqual(status["quality"], "native")

    def test_native_android_sends_at_60hz_and_others_at_their_profile(self) -> None:
        cases = (
            ("android", "native", 60),
            ("android", "1080p", 30),
            ("android", "720p", 30),
            ("iphone", "native", 30),
            ("iphone", "1080p", 30),
            ("iphone", "720p", 30),
        )
        for kind, quality, expected in cases:
            session = self.make_session(device_kind=kind, quality=quality)
            self.assertEqual(session._target_fps(), expected)

    def test_pacer_sends_latest_frame_and_stops_after_coast(self) -> None:
        session = self.make_session()
        frame = fake_jpeg(1200, 2670, b"x" * 500)
        client: queue.Queue[bytes | None] = queue.Queue(maxsize=4)
        session._latest = frame
        session._frames = 1
        session._last_publish_at = time.monotonic()
        with session._lock:
            session._clients.add(client)
        with mock.patch.object(mirror, "PACER_COAST_SECONDS", 0.05):
            session._start_pacer()
            sent = None
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline:
                try:
                    sent = client.get_nowait()
                    break
                except queue.Empty:
                    time.sleep(0.005)
            self.assertEqual(sent, frame)
            deadline = time.monotonic() + 1.0
            while session.status()["sentFrames"] < 2 and time.monotonic() < deadline:
                time.sleep(0.005)
            self.assertGreaterEqual(session.status()["sentFrames"], 2)
            time.sleep(0.2)
            settled = session.status()["sentFrames"]
            time.sleep(0.15)
            # 没有新帧且过了海岸期，节流器必须停下，不能空转重复写。
            self.assertEqual(session.status()["sentFrames"], settled)
            session._stop.set()

    def test_session_status_exposes_quality(self) -> None:
        session = self.make_session(quality="720p")
        status = session.status()
        self.assertEqual(session.quality, "720p")
        self.assertEqual(session.profile.height, 720)
        self.assertEqual(status["quality"], "720p")
        self.assertEqual(self.make_session().status()["quality"], "native")

    def test_invalid_quality_is_rejected_when_session_is_created(self) -> None:
        with self.assertRaises(mirror.MirrorError):
            self.make_session(quality="4k")

    def test_display_dimensions_keep_aspect_and_even_long_edge(self) -> None:
        cases = (
            ((1206, 2622), "720p", (720, 1564)),
            ((1206, 2622), "1080p", (1080, 2348)),
            ((2622, 1206), "720p", (1564, 720)),
            ((2622, 1206), "1080p", (2348, 1080)),
            ((1206, 2622), "native", (1206, 2622)),
            ((640, 1136), "1080p", (640, 1136)),
            ((None, 2622), "720p", (0, 0)),
            ((1206, None), "720p", (0, 0)),
        )
        for (width, height), quality, expected in cases:
            self.assertEqual(mirror.display_dimensions(width, height, quality), expected)

    def test_session_payload_reports_quality_and_effective_fps(self) -> None:
        cases = (
            ("android", "native", 60),
            ("android", "1080p", 30),
            ("android", "720p", 30),
            ("iphone", "native", 30),
            ("iphone", "1080p", 30),
            ("iphone", "720p", 30),
        )
        for kind, quality, expected_fps in cases:
            session = self.make_session(device_kind=kind, quality=quality)
            payload = session._session_payload("http://127.0.0.1:1/stream/token")
            self.assertEqual(payload["sessionId"], session.token)
            self.assertEqual(payload["deviceKind"], kind)
            self.assertEqual(payload["quality"], quality)
            self.assertEqual(payload["fps"], expected_fps)

    def test_sanitize_redacts_device_identifier_and_truncates(self) -> None:
        session = self.make_session()
        self.assertNotIn("SERIAL-1234", session._sanitize("adb SERIAL-1234 failed"))
        self.assertIn("<device>", session._sanitize("adb SERIAL-1234 failed"))
        self.assertLessEqual(len(session._sanitize("x" * 500)), mirror.MAX_ERROR_CHARS + 1)

    def test_capture_commands_prefers_injected_android_tools(self) -> None:
        session = self.make_session(
            adb_path="/opt/custom/bin/adb",
            ffmpeg_path="/opt/custom/bin/ffmpeg",
        )
        with mock.patch.object(
            mirror,
            "_which",
            side_effect=AssertionError("显式工具路径不应再查 PATH"),
        ) as which:
            adb, producer, encoder = session._capture_commands()
        self.assertEqual(adb, "/opt/custom/bin/adb")
        self.assertIsNotNone(producer)
        assert producer is not None
        self.assertEqual(producer[0], "/opt/custom/bin/adb")
        self.assertEqual(encoder[0], "/opt/custom/bin/ffmpeg")
        which.assert_not_called()

    def test_capture_commands_falls_back_to_which_when_tools_not_injected(self) -> None:
        session = self.make_session()
        with mock.patch.object(
            mirror, "_which", side_effect=["/usr/bin/adb", "/usr/bin/ffmpeg"]
        ) as which:
            adb, producer, encoder = session._capture_commands()
        self.assertEqual(adb, "/usr/bin/adb")
        self.assertIsNotNone(producer)
        assert producer is not None
        self.assertEqual(producer[0], "/usr/bin/adb")
        self.assertEqual(encoder[0], "/usr/bin/ffmpeg")
        self.assertEqual(
            [call.args for call in which.call_args_list], [("adb",), ("ffmpeg",)]
        )

    def test_bootstrap_commands_use_native_png(self) -> None:
        capture = mirror.android_screencap_command("/usr/bin/adb", "SERIAL-1234")
        self.assertEqual(
            capture, ["/usr/bin/adb", "-s", "SERIAL-1234", "exec-out", "screencap", "-p"]
        )
        encode = mirror.png_to_jpeg_command("/usr/bin/ffmpeg")
        self.assertEqual(encode[encode.index("-q:v") + 1], "3")
        self.assertEqual(encode[encode.index("-frames:v") + 1], "1")
        self.assertEqual(encode[-1], "pipe:1")
        self.assertNotIn("-vf", encode)

    def test_bootstrap_frame_converts_png(self) -> None:
        session = self.make_session()
        png = b"\x89PNG\r\n\x1a\n" + b"p" * 64
        jpeg = fake_jpeg(1200, 2670, b"x" * 500)
        outputs = [
            SimpleNamespace(returncode=0, stdout=png, stderr=b""),
            SimpleNamespace(returncode=0, stdout=jpeg, stderr=b""),
        ]
        with mock.patch.object(mirror, "_which", return_value="/usr/bin/ffmpeg"):
            with mock.patch.object(mirror.subprocess, "run", side_effect=outputs) as run:
                frame = session._capture_bootstrap_frame("/usr/bin/adb")
        self.assertEqual(frame, jpeg)
        self.assertEqual(run.call_count, 2)
        self.assertIn("screencap", run.call_args_list[0].args[0])

    def test_bootstrap_frame_prefers_injected_ffmpeg_path(self) -> None:
        session = self.make_session(ffmpeg_path="/opt/custom/bin/ffmpeg")
        png = b"\x89PNG\r\n\x1a\n" + b"p" * 64
        jpeg = fake_jpeg(1200, 2670, b"x" * 500)
        outputs = [
            SimpleNamespace(returncode=0, stdout=png, stderr=b""),
            SimpleNamespace(returncode=0, stdout=jpeg, stderr=b""),
        ]
        with mock.patch.object(
            mirror,
            "_which",
            side_effect=AssertionError("显式 ffmpeg 路径不应再查 PATH"),
        ) as which, mock.patch.object(mirror.subprocess, "run", side_effect=outputs) as run:
            frame = session._capture_bootstrap_frame("/opt/custom/bin/adb")
        self.assertEqual(frame, jpeg)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args_list[1].args[0][0], "/opt/custom/bin/ffmpeg")
        which.assert_not_called()

    def test_bootstrap_frame_rejects_non_png_and_encoder_failure(self) -> None:
        session = self.make_session()
        with mock.patch.object(
            mirror.subprocess,
            "run",
            return_value=SimpleNamespace(returncode=0, stdout=b"not a png", stderr=b""),
        ) as run:
            self.assertIsNone(session._capture_bootstrap_frame("/usr/bin/adb"))
        self.assertEqual(run.call_count, 1)

        png = b"\x89PNG\r\n\x1a\n" + b"p" * 64
        outputs = [
            SimpleNamespace(returncode=0, stdout=png, stderr=b""),
            SimpleNamespace(returncode=1, stdout=b"", stderr=b"boom"),
        ]
        with mock.patch.object(mirror, "_which", return_value="/usr/bin/ffmpeg"):
            with mock.patch.object(mirror.subprocess, "run", side_effect=outputs):
                self.assertIsNone(session._capture_bootstrap_frame("/usr/bin/adb"))

    def test_bootstrap_publish_sets_first_frame_and_dimensions(self) -> None:
        session = self.make_session()
        frame = fake_jpeg(1200, 2670, b"x" * 500)
        session._publish(frame)
        self.assertTrue(session._first_frame.is_set())
        status = session.status()
        self.assertEqual(status["frames"], 1)
        self.assertEqual(status["width"], 1200)
        self.assertEqual(status["height"], 2670)

    def test_restart_capture_keeps_session_and_publishes_new_orientation(self) -> None:
        session = self.make_session()
        session._started = True
        session._capture_generation = 1
        session._procs = [object()]
        launched: list[tuple[object, object]] = []

        def fake_launch(producer: object, encoder: object) -> None:
            launched.append((producer, encoder))

        frame = fake_jpeg(2670, 1200, b"y" * 500)
        with mock.patch.object(
            mirror, "_terminate_processes"
        ) as terminate, mock.patch.object(
            mirror.MirrorSession,
            "_capture_commands",
            return_value=("/usr/bin/adb", ["adb"], ["ffmpeg"]),
        ), mock.patch.object(
            mirror.MirrorSession, "_launch_capture", side_effect=fake_launch
        ), mock.patch.object(
            mirror.MirrorSession, "_capture_bootstrap_frame", return_value=frame
        ), mock.patch.object(mirror, "BOOTSTRAP_FRAME_WAIT_SECONDS", 0.0):
            self.assertTrue(session.restart_capture())
        terminate.assert_called_once()
        self.assertEqual(launched, [(["adb"], ["ffmpeg"])])
        self.assertEqual(session._procs, [])
        self.assertEqual(session._capture_generation, 2)
        status = session.status()
        self.assertEqual((status["width"], status["height"]), (2670, 1200))

    def test_restart_capture_rejects_stopped_session(self) -> None:
        session = self.make_session()
        self.assertFalse(session.restart_capture())
        session._started = True
        session._stop.set()
        self.assertFalse(session.restart_capture())

    def test_iphone_mirror_supported_only_on_macos(self) -> None:
        with mock.patch.object(mirror.sys, "platform", "darwin"):
            self.assertTrue(mirror.iphone_mirror_supported())
        for host in ("win32", "linux", "cygwin"):
            with mock.patch.object(mirror.sys, "platform", host):
                self.assertFalse(mirror.iphone_mirror_supported())

    def test_iphone_start_rejected_on_windows_before_spawning_processes(self) -> None:
        session = self.make_session(
            device_key="iphone:test",
            device_kind="iphone",
            identifier="UDID-1234",
        )
        with mock.patch.object(mirror.sys, "platform", "win32"), mock.patch.object(
            mirror.MirrorSession,
            "_capture_commands",
            side_effect=AssertionError("平台门禁之后才允许解析采集命令"),
        ) as capture, mock.patch.object(mirror.subprocess, "run") as run, mock.patch.object(
            mirror.subprocess, "Popen"
        ) as popen:
            with self.assertRaises(mirror.MirrorError) as raised:
                session.start()

        message = str(raised.exception)
        self.assertIn("Windows", message)
        self.assertIn("iPhone", message)
        self.assertIn("AVFoundation", message)
        self.assertIn("Android", message)
        capture.assert_not_called()
        run.assert_not_called()
        popen.assert_not_called()
        self.assertIsNone(session._server)
        self.assertEqual(session._procs, [])
        self.assertFalse(session.active)

    def test_iphone_start_passes_platform_gate_on_macos(self) -> None:
        session = self.make_session(
            device_key="iphone:test",
            device_kind="iphone",
            identifier="UDID-1234",
        )
        reached_capture = RuntimeError("采集命令已解析")
        with mock.patch.object(mirror.sys, "platform", "darwin"), mock.patch.object(
            mirror.MirrorSession,
            "_capture_commands",
            side_effect=reached_capture,
        ) as capture:
            with self.assertRaises(RuntimeError) as raised:
                session.start()

        self.assertIs(raised.exception, reached_capture)
        capture.assert_called_once_with()


class _FakeHandler:
    """只实现 serve_client 用到的响应方法，把输出收进内存。"""

    protocol_version = "HTTP/1.0"

    def __init__(self) -> None:
        self.wfile = io.BytesIO()
        self.status: int | None = None
        self.headers: list[tuple[str, str]] = []

    def send_response(self, code: int) -> None:
        self.status = code

    def send_header(self, key: str, value: str) -> None:
        self.headers.append((key, value))

    def end_headers(self) -> None:
        return None

    def send_error(self, code: int, message: str | None = None) -> None:
        self.status = code
        self.error = (code, message)


class HttpStreamTests(unittest.TestCase):
    def test_client_replays_latest_frame_twice_for_static_screen(self) -> None:
        session = mirror.MirrorSession(
            device_key="android:test",
            device_kind="android",
            device_name="Test Phone",
            identifier="TEST-1",
            log=lambda _message: None,
        )
        frame = fake_jpeg(1200, 2670, b"x" * 500)
        session._latest = frame
        session._first_frame.set()
        session._stop.set()
        handler = _FakeHandler()
        session.serve_client(handler)  # type: ignore[arg-type]
        body = handler.wfile.getvalue()
        self.assertEqual(handler.status, 200)
        # 第一帧只有在下一段边界到达后才会被 Chromium 解码；静态画面只有一帧，
        # 因此连接建立时必须把最新帧重复写一次。
        self.assertEqual(body.count(frame), 2)
        self.assertEqual(body.count(("--" + mirror.BOUNDARY).encode("ascii")), 2)


class ManagerTests(unittest.TestCase):
    def test_status_without_session(self) -> None:
        status = mirror.MirrorManager(log=lambda _message: None).status()
        self.assertEqual(status["active"], False)
        self.assertIsNone(status["sessionId"])
        self.assertEqual(status["frames"], 0)
        self.assertIsNone(status["quality"])

    def test_stop_without_session_returns_false(self) -> None:
        self.assertFalse(mirror.MirrorManager(log=lambda _message: None).stop())

    def test_manager_forwards_capture_restart(self) -> None:
        class FakeSession:
            def __init__(self, **kwargs: object) -> None:
                self.restarted = 0

            def start(self) -> dict:
                return {"sessionId": "fake"}

            def stop(self) -> None:
                return None

            def status(self) -> dict:
                return {"active": True}

            def restart_capture(self) -> bool:
                self.restarted += 1
                return True

        with mock.patch.object(mirror, "MirrorSession", FakeSession):
            manager = mirror.MirrorManager(log=lambda _message: None)
            manager.start(device_key="android:a", device_kind="android", device_name="A", identifier="A")
            self.assertTrue(manager.restart_capture())
            self.assertTrue(manager.restart_capture())
            session = manager._session
            self.assertEqual(session.restarted, 2)
            manager.stop()
        self.assertFalse(manager.restart_capture())

    def test_restart_capture_rejects_stale_expected_session(self) -> None:
        class FakeSession:
            def __init__(self, **kwargs: object) -> None:
                self.restarted = 0

            def start(self) -> dict:
                return {"sessionId": "fake"}

            def stop(self) -> None:
                return None

            def status(self) -> dict:
                return {"active": True, "sessionId": "fake"}

            def restart_capture(self) -> bool:
                self.restarted += 1
                return True

        with mock.patch.object(mirror, "MirrorSession", FakeSession):
            manager = mirror.MirrorManager(log=lambda _message: None)
            manager.start(device_key="android:a", device_kind="android", device_name="A", identifier="A")
            # 旧旋转回调携带的 sessionId 已不是当前会话，必须直接拒绝。
            self.assertFalse(manager.restart_capture(expected_session_id="old-session"))
            self.assertEqual(manager._session.restarted, 0)
            self.assertTrue(manager.restart_capture(expected_session_id="fake"))
            self.assertEqual(manager._session.restarted, 1)
            manager.stop()

    def test_unsupported_kind_is_rejected(self) -> None:
        manager = mirror.MirrorManager(log=lambda _message: None)
        with self.assertRaises(mirror.MirrorError):
            manager.start(
                device_key="harmony:test",
                device_kind="harmony",
                device_name="Harmony Phone",
                identifier="HARMONY-1",
            )
        self.assertFalse(manager.status()["active"])

    def test_start_replaces_previous_session(self) -> None:
        created: list[object] = []

        class FakeSession:
            def __init__(self, **kwargs: object) -> None:
                self.kwargs = kwargs
                self.stopped = False
                created.append(self)

            def start(self) -> dict:
                return {"sessionId": "fake", "url": "http://127.0.0.1:1/stream/token"}

            def stop(self) -> None:
                self.stopped = True

            def status(self) -> dict:
                return {"active": True, "frames": 0}

        with mock.patch.object(mirror, "MirrorSession", FakeSession):
            manager = mirror.MirrorManager(log=lambda _message: None)
            manager.start(device_key="android:a", device_kind="android", device_name="A", identifier="A")
            manager.start(device_key="android:b", device_kind="android", device_name="B", identifier="B")
        self.assertEqual(len(created), 2)
        self.assertTrue(getattr(created[0], "stopped"))
        self.assertFalse(getattr(created[1], "stopped"))
        # 省略 quality 必须继续按 native 创建，旧调用方行为不变。
        self.assertEqual(getattr(created[0], "kwargs")["quality"], "native")

    def test_manager_forwards_explicit_quality(self) -> None:
        created: list[object] = []

        class FakeSession:
            def __init__(self, **kwargs: object) -> None:
                self.kwargs = kwargs
                created.append(self)

            def start(self) -> dict:
                return {"sessionId": "fake", "quality": self.kwargs["quality"]}

            def stop(self) -> None:
                return None

            def status(self) -> dict:
                return {"active": True, "quality": self.kwargs["quality"]}

        with mock.patch.object(mirror, "MirrorSession", FakeSession):
            manager = mirror.MirrorManager(log=lambda _message: None)
            started = manager.start(
                device_key="android:a",
                device_kind="android",
                device_name="A",
                identifier="A",
                quality="1080p",
            )
        self.assertEqual(started["quality"], "1080p")
        self.assertEqual(getattr(created[0], "kwargs")["quality"], "1080p")

    def test_manager_forwards_injected_tool_paths(self) -> None:
        created: list[object] = []

        class FakeSession:
            def __init__(self, **kwargs: object) -> None:
                self.kwargs = kwargs
                created.append(self)

            def start(self) -> dict:
                return {"sessionId": "fake"}

            def stop(self) -> None:
                return None

            def status(self) -> dict:
                return {"active": True}

        with mock.patch.object(mirror, "MirrorSession", FakeSession):
            manager = mirror.MirrorManager(log=lambda _message: None)
            manager.start(
                device_key="android:a",
                device_kind="android",
                device_name="A",
                identifier="A",
                adb_path="/opt/custom/bin/adb",
                ffmpeg_path="/opt/custom/bin/ffmpeg",
            )
        self.assertEqual(len(created), 1)
        kwargs = getattr(created[0], "kwargs")
        self.assertEqual(kwargs["adb_path"], "/opt/custom/bin/adb")
        self.assertEqual(kwargs["ffmpeg_path"], "/opt/custom/bin/ffmpeg")

    def test_manager_start_adds_quality_when_session_result_omits_it(self) -> None:
        class FakeSession:
            def __init__(self, **kwargs: object) -> None:
                self.kwargs = kwargs

            def start(self) -> dict:
                return {"sessionId": "fake"}

            def stop(self) -> None:
                return None

            def status(self) -> dict:
                return {}

        with mock.patch.object(mirror, "MirrorSession", FakeSession):
            manager = mirror.MirrorManager(log=lambda _message: None)
            started = manager.start(
                device_key="android:a",
                device_kind="android",
                device_name="A",
                identifier="A",
                quality="720p",
            )
        self.assertEqual(started["quality"], "720p")
        self.assertEqual(started["sessionId"], "fake")

    def test_manager_rejects_invalid_quality_before_creating_session(self) -> None:
        created: list[object] = []

        class FakeSession:
            def __init__(self, **kwargs: object) -> None:
                created.append(self)

            def start(self) -> dict:
                return {}

            def stop(self) -> None:
                return None

        with mock.patch.object(mirror, "MirrorSession", FakeSession):
            manager = mirror.MirrorManager(log=lambda _message: None)
            with self.assertRaises(mirror.MirrorError):
                manager.start(
                    device_key="android:a",
                    device_kind="android",
                    device_name="A",
                    identifier="A",
                    quality="4k",
                )
        self.assertEqual(created, [])
        self.assertIsNone(manager.status()["quality"])

    def test_status_and_stop_stay_responsive_while_start_blocks(self) -> None:
        entered = threading.Event()
        release = threading.Event()
        created: list[object] = []

        class BlockingSession:
            def __init__(self, **kwargs: object) -> None:
                self.stopped = 0
                created.append(self)

            def start(self) -> dict:
                entered.set()
                release.wait(5.0)
                return {"sessionId": "fake"}

            def stop(self) -> None:
                self.stopped += 1

            def status(self) -> dict:
                return {"active": False}

        errors: list[BaseException] = []

        with mock.patch.object(mirror, "MirrorSession", BlockingSession):
            manager = mirror.MirrorManager(log=lambda _message: None)

            def run() -> None:
                try:
                    manager.start(
                        device_key="android:a",
                        device_kind="android",
                        device_name="A",
                        identifier="A",
                    )
                except BaseException as exc:  # noqa: BLE001 - 测试线程收集异常
                    errors.append(exc)

            worker = threading.Thread(target=run, daemon=True)
            worker.start()
            self.assertTrue(entered.wait(5.0))
            # 2026-11-16 设备切换失效事故：start 阻塞时不能占着管理器锁。
            started_at = time.monotonic()
            status = manager.status()
            stop_result = manager.stop()
            elapsed = time.monotonic() - started_at
            self.assertLess(elapsed, 1.0)
            self.assertEqual(status["active"], False)
            self.assertTrue(stop_result)
            self.assertIsNone(manager._session)
            release.set()
            worker.join(5.0)
            self.assertFalse(worker.is_alive())

        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], mirror.MirrorError)
        self.assertIn("取消", str(errors[0]))
        # 取消由启动线程自己收尾：只 stop 一次，且不会留下会话。
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0].stopped, 1)
        self.assertIsNone(manager._session)
        self.assertFalse(manager.status()["active"])

    def test_concurrent_start_is_rejected_while_starting(self) -> None:
        entered = threading.Event()
        release = threading.Event()
        created: list[object] = []

        class BlockingSession:
            def __init__(self, **kwargs: object) -> None:
                created.append(self)
                self.stopped = 0

            def start(self) -> dict:
                entered.set()
                release.wait(5.0)
                return {"sessionId": "fake"}

            def stop(self) -> None:
                self.stopped += 1

            def status(self) -> dict:
                return {"active": True}

        with mock.patch.object(mirror, "MirrorSession", BlockingSession):
            manager = mirror.MirrorManager(log=lambda _message: None)
            worker = threading.Thread(
                target=lambda: manager.start(
                    device_key="android:a",
                    device_kind="android",
                    device_name="A",
                    identifier="A",
                ),
                daemon=True,
            )
            worker.start()
            self.assertTrue(entered.wait(5.0))
            with self.assertRaises(mirror.MirrorError) as caught:
                manager.start(
                    device_key="android:b",
                    device_kind="android",
                    device_name="B",
                    identifier="B",
                )
            self.assertIn("正在启动", str(caught.exception))
            self.assertEqual(len(created), 1)
            release.set()
            worker.join(5.0)
            self.assertFalse(worker.is_alive())
            self.assertTrue(manager.stop())

    def test_start_failure_clears_starting_state(self) -> None:
        class FailingSession:
            def __init__(self, **kwargs: object) -> None:
                self.stopped = 0

            def start(self) -> dict:
                raise mirror.MirrorError("采集失败")

            def stop(self) -> None:
                self.stopped += 1

            def status(self) -> dict:
                return {"active": False}

        with mock.patch.object(mirror, "MirrorSession", FailingSession):
            manager = mirror.MirrorManager(log=lambda _message: None)
            with self.assertRaises(mirror.MirrorError):
                manager.start(
                    device_key="android:a",
                    device_kind="android",
                    device_name="A",
                    identifier="A",
                )
            self.assertFalse(manager._starting)
            self.assertIsNone(manager._session)
            self.assertFalse(manager.status()["active"])
            # 失败不能把 _starting 留在 True，否则之后再也启动不了。
            with self.assertRaises(mirror.MirrorError):
                manager.start(
                    device_key="android:a",
                    device_kind="android",
                    device_name="A",
                    identifier="A",
                )
            self.assertFalse(manager._starting)


if __name__ == "__main__":
    unittest.main()

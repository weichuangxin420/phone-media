"""Android 免 adb push 的 screenrecord H.264 第二级通道离线单测（不连接真机）。"""
from __future__ import annotations

import io
import struct
import subprocess
import sys
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))

from android_screenrecord_h264 import (  # noqa: E402
    AndroidScreenrecordH264Session,
    AnnexBAccessUnitAssembler,
    screenrecord_h264_command,
    screenrecord_h264_size,
)
from h264_transport import STREAM_MAGIC_H264  # noqa: E402
from mirror import MirrorError, MirrorManager  # noqa: E402

# 真实 Android 编码器的纯 SPS/PPS（1200x2664），不含像素或设备标识。
SPS_NAL = bytes.fromhex("67640033acb402580a7fcb3505060506d0a135")
PPS_NAL = bytes.fromhex("68ee06f2c0")
# first_mb_in_slice=0 -> 切片头首比特为 1（0x80+）
IDR_SLICE_0 = b"\x65\x88\x84\x21\xaa\xbb"
IDR_SLICE_1 = b"\x65\x08\x84\x21\xcc\xdd"  # multi-slice continuation (first_mb_in_slice > 0)
P_SLICE_0 = b"\x41\x9a\x01\x02\x03"
P_SLICE_1 = b"\x41\x9b\x04\x05\x06"


class _FakePipeStream:
    """按块输出字节并在停止或结束时返回 EOF。"""

    def __init__(self, chunks: list[bytes], *, hold_open: bool = False) -> None:
        self._chunks = list(chunks)
        self._index = 0
        self._hold_open = hold_open
        self._closed = threading.Event()

    def read(self, _size: int = -1) -> bytes:
        if self._closed.is_set():
            return b""
        if self._index < len(self._chunks):
            chunk = self._chunks[self._index]
            self._index += 1
            return chunk
        if self._hold_open:
            self._closed.wait(5.0)
        return b""

    def close(self) -> None:
        self._closed.set()


class _FakePopen:
    def __init__(self, chunks: list[bytes], *, hold_open: bool = False) -> None:
        self.stdout = _FakePipeStream(chunks, hold_open=hold_open)
        self._rc: int | None = None
        self.terminated = False

    def poll(self) -> int | None:
        return self._rc

    def terminate(self) -> None:
        self.terminated = True
        self._rc = 0
        self.stdout.close()

    def kill(self) -> None:
        self.terminated = True
        self._rc = -9
        self.stdout.close()

    def wait(self, timeout: float | None = None) -> int:
        self._rc = 0 if self._rc is None else self._rc
        return self._rc


class AnnexBAssemblerTests(unittest.TestCase):
    def test_splits_3_and_4_byte_start_codes_across_arbitrary_chunk_boundaries(self) -> None:
        stream = (
            b"\x00\x00\x00\x01" + SPS_NAL
            + b"\x00\x00\x01" + PPS_NAL
            + b"\x00\x00\x00\x01" + IDR_SLICE_0
            + b"\x00\x00\x01" + P_SLICE_0
            + b"\x00\x00\x00\x01" + P_SLICE_1
        )
        assembler = AnnexBAccessUnitAssembler()
        emitted = []
        # 逐 3 字节切分，强制在各种起始码中间截断
        for i in range(0, len(stream), 3):
            emitted.extend(assembler.feed(stream[i : i + 3]))
        emitted.extend(assembler.flush())

        self.assertEqual(len(emitted), 4)
        self.assertTrue(emitted[0][0])  # CONFIG
        self.assertEqual(emitted[1][:2], (False, True))  # IDR
        self.assertEqual(emitted[2][:2], (False, False))  # P0
        self.assertEqual(emitted[3][:2], (False, False))  # P1
        # 所有输出 NAL 均规范化为 4 字节起始码
        self.assertTrue(emitted[1][2].startswith(b"\x00\x00\x00\x01" + IDR_SLICE_0))
        self.assertTrue(emitted[2][2].startswith(b"\x00\x00\x00\x01" + P_SLICE_0))

    def test_merges_multi_slice_frame_into_single_access_unit(self) -> None:
        stream = (
            b"\x00\x00\x00\x01" + SPS_NAL
            + b"\x00\x00\x00\x01" + PPS_NAL
            + b"\x00\x00\x00\x01" + IDR_SLICE_0
            + b"\x00\x00\x00\x01" + IDR_SLICE_1
            + b"\x00\x00\x00\x01" + P_SLICE_0
        )
        assembler = AnnexBAccessUnitAssembler()
        emitted = assembler.feed(stream) + assembler.flush()
        self.assertEqual(len(emitted), 3)
        self.assertEqual(emitted[1][1], True)
        self.assertEqual(
            emitted[1][2],
            b"\x00\x00\x00\x01" + IDR_SLICE_0 + b"\x00\x00\x00\x01" + IDR_SLICE_1,
        )

    def test_drops_vcl_before_sps_pps_and_guards_oversized_buffer(self) -> None:
        assembler = AnnexBAccessUnitAssembler(max_bytes=64)
        out = assembler.feed(b"\x00\x00\x00\x01" + P_SLICE_0 + b"\x00\x00\x00\x01" + P_SLICE_1)
        self.assertEqual(out, [])
        with self.assertRaises(MirrorError):
            assembler.feed(b"\x00\x00\x00\x01" + b"\x41\x9a" + b"x" * 80)


class SizeAndCommandTests(unittest.TestCase):
    def test_short_edge_scaling_matches_macos_and_respects_rotation(self) -> None:
        wm = "Physical size: 1200x2670\n"
        self.assertIsNone(screenrecord_h264_size("native", wm, rotation=0))
        self.assertEqual(screenrecord_h264_size("1080p", wm, rotation=0), (1080, 2400))
        self.assertEqual(screenrecord_h264_size("720p", wm, rotation=0), (720, 1600))
        # 横屏旋转后宽高互换
        self.assertEqual(screenrecord_h264_size("1080p", wm, rotation=1), (2400, 1080))
        self.assertEqual(screenrecord_h264_size("720p", wm, rotation=3), (1600, 720))
        # 小分辨率不放大
        self.assertEqual(screenrecord_h264_size("1080p", "Physical size: 720x1280", rotation=0), (720, 1280))
        self.assertIsNone(screenrecord_h264_size("1080p", "invalid output", rotation=0))

    def test_screenrecord_h264_command_format(self) -> None:
        cmd_native = screenrecord_h264_command("adb", "serial-1", "native", size=None)
        self.assertEqual(
            cmd_native,
            ["adb", "-s", "serial-1", "exec-out", "screenrecord", "--time-limit", "0",
             "--bit-rate", "16000000", "--output-format", "h264", "-"],
        )
        cmd_1080 = screenrecord_h264_command("adb", "serial-1", "1080p", size=(1080, 2400))
        self.assertIn("--size", cmd_1080)
        self.assertIn("1080x2400", cmd_1080)


class ScreenrecordH264SessionTests(unittest.TestCase):
    def test_session_streams_valid_h264_packets_with_adb_control_transport(self) -> None:
        payload = (
            b"\x00\x00\x00\x01" + SPS_NAL
            + b"\x00\x00\x00\x01" + PPS_NAL
            + b"\x00\x00\x00\x01" + IDR_SLICE_0
            + b"\x00\x00\x00\x01" + P_SLICE_0
        )
        fake_proc = _FakePopen([payload], hold_open=True)
        logs: list[str] = []
        session = AndroidScreenrecordH264Session(
            device_key="android:test",
            device_kind="android",
            device_name="Xiaomi 14",
            identifier="device-secret",
            adb_path="/usr/bin/adb",
            quality="native",
            log=logs.append,
            first_frame_timeout=3.0,
        )
        with (
            patch.object(session, "_spawn_screenrecord", return_value=fake_proc),
            patch.object(session, "_stop_remote_screenrecord") as remote_stop,
        ):
            started = session.start()
            try:
                self.assertEqual(started["transport"], "h264")
                self.assertEqual(started["controlTransport"], "adb")
                self.assertEqual(started["width"], 1200)
                self.assertEqual(started["height"], 2664)
                st = session.status()
                self.assertEqual(st["transport"], "h264")
                self.assertEqual(st["controlTransport"], "adb")
                self.assertTrue(st["active"])

                # 通过 loopback HTTP 读取 H.264 魔数头与首个 IDR 包
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(started["url"], timeout=3.0) as resp:
                    magic, w, h = struct.unpack(">III", resp.read(12))
                    self.assertEqual(magic, STREAM_MAGIC_H264)
                    self.assertEqual((w, h), (1200, 2664))
                    flags, pkt_len = struct.unpack(">QI", resp.read(12))
                    body = resp.read(pkt_len)
                    self.assertTrue(flags & (1 << 62))  # KEY_FLAG
                    self.assertIn(SPS_NAL, body)
                    self.assertIn(IDR_SLICE_0, body)
            finally:
                session.stop()
        self.assertTrue(fake_proc.terminated)
        remote_stop.assert_called()

    def test_mirror_manager_does_not_treat_screenrecord_h264_as_scrcpy(self) -> None:
        manager = MirrorManager(log=lambda _m: None)
        payload = (
            b"\x00\x00\x00\x01" + SPS_NAL
            + b"\x00\x00\x00\x01" + PPS_NAL
            + b"\x00\x00\x00\x01" + IDR_SLICE_0
            + b"\x00\x00\x00\x01" + P_SLICE_0
        )
        fake_proc = _FakePopen([payload], hold_open=True)
        with (
            patch.dict("os.environ", {"PMD_ANDROID_MIRROR_BACKEND": "screenrecord-h264"}),
            patch.object(AndroidScreenrecordH264Session, "_spawn_screenrecord", return_value=fake_proc),
            patch.object(AndroidScreenrecordH264Session, "_stop_remote_screenrecord"),
        ):
            started = manager.start(
                device_key="android:test",
                device_kind="android",
                device_name="Xiaomi 14",
                identifier="device-secret",
                adb_path="/usr/bin/adb",
                prefer_h264=True,
            )
            try:
                self.assertEqual(started["transport"], "h264")
                self.assertEqual(started["controlTransport"], "adb")
                self.assertFalse(manager.has_scrcpy_control(started["sessionId"], "android:test"))
                with self.assertRaises(MirrorError):
                    manager.android_session(started["sessionId"], "android:test")
            finally:
                manager.stop()

    def test_size_rejection_retries_once_without_size_argument(self) -> None:
        empty_proc = _FakePopen([], hold_open=False)
        good_payload = (
            b"\x00\x00\x00\x01" + SPS_NAL
            + b"\x00\x00\x00\x01" + PPS_NAL
            + b"\x00\x00\x00\x01" + IDR_SLICE_0
            + b"\x00\x00\x00\x01" + P_SLICE_0
        )
        good_proc = _FakePopen([good_payload], hold_open=True)
        spawn_sizes: list[tuple[int, int] | None] = []

        def fake_spawn(size: tuple[int, int] | None):
            spawn_sizes.append(size)
            return empty_proc if len(spawn_sizes) == 1 else good_proc

        session = AndroidScreenrecordH264Session(
            device_key="android:test",
            device_kind="android",
            device_name="Xiaomi 14",
            identifier="device-secret",
            adb_path="/usr/bin/adb",
            quality="1080p",
            log=lambda _m: None,
            first_frame_timeout=3.0,
        )
        with (
            patch.object(session, "_query_target_size", return_value=(1080, 2400)),
            patch.object(session, "_spawn_screenrecord", side_effect=fake_spawn),
            patch.object(session, "_stop_remote_screenrecord"),
        ):
            started = session.start()
            try:
                self.assertEqual(started["width"], 1200)
                self.assertEqual(spawn_sizes, [(1080, 2400), None])
            finally:
                session.stop()

    def test_wakes_asleep_display_on_unassigned_layer_stack_and_retries(self) -> None:
        asleep_proc = _FakePopen(
            [b"ERROR: UNASSIGNED_LAYER_STACK, please check your display state.\n"],
            hold_open=False,
        )
        good_payload = (
            b"\x00\x00\x00\x01" + SPS_NAL
            + b"\x00\x00\x00\x01" + PPS_NAL
            + b"\x00\x00\x00\x01" + IDR_SLICE_0
            + b"\x00\x00\x00\x01" + P_SLICE_0
        )
        good_proc = _FakePopen([good_payload], hold_open=True)
        calls = {"n": 0}

        def fake_spawn(_size):
            calls["n"] += 1
            return asleep_proc if calls["n"] == 1 else good_proc

        session = AndroidScreenrecordH264Session(
            device_key="android:test",
            device_kind="android",
            device_name="Xiaomi 14",
            identifier="device-secret",
            adb_path="/usr/bin/adb",
            quality="native",
            log=lambda _m: None,
            first_frame_timeout=3.0,
        )
        with (
            patch.object(session, "_spawn_screenrecord", side_effect=fake_spawn),
            patch.object(session, "_wake_display") as wake,
            patch.object(session, "_stop_remote_screenrecord"),
        ):
            started = session.start()
            try:
                self.assertEqual(started["width"], 1200)
                wake.assert_called_once()
            finally:
                session.stop()


    def test_idle_flush_emits_single_idr_on_static_screen_without_waiting_for_next_frame(self) -> None:
        # 静态锁屏下只有 SPS+PPS+IDR，没有后续帧起始码：静默 80 ms 后必须立刻发出首帧。
        static_idr_only = (
            b"\x00\x00\x00\x01" + SPS_NAL
            + b"\x00\x00\x00\x01" + PPS_NAL
            + b"\x00\x00\x00\x01" + IDR_SLICE_0
        )
        fake_proc = _FakePopen([static_idr_only], hold_open=True)
        session = AndroidScreenrecordH264Session(
            device_key="android:test",
            device_kind="android",
            device_name="Xiaomi 14",
            identifier="device-secret",
            adb_path="/usr/bin/adb",
            quality="native",
            log=lambda _m: None,
            first_frame_timeout=2.0,
        )
        with (
            patch.object(session, "_spawn_screenrecord", return_value=fake_proc),
            patch.object(session, "_stop_remote_screenrecord"),
        ):
            t0 = time.monotonic()
            started = session.start()
            elapsed = time.monotonic() - t0
            try:
                self.assertEqual(started["width"], 1200)
                self.assertEqual(started["height"], 2664)
                self.assertLess(elapsed, 1.0)
            finally:
                session.stop()


if __name__ == "__main__":
    unittest.main()

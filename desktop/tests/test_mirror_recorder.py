"""投屏无重编码 MP4 录屏封装器、H264StreamSession 录屏与 sidecar RPC 单元测试。"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

PYTHON_DIR = Path(__file__).resolve().parents[1] / "python"
if str(PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(PYTHON_DIR))

import h264_transport  # noqa: E402
import mirror  # noqa: E402
import mirror_recorder  # noqa: E402
import sidecar  # noqa: E402


# 最小合法 H.264 Baseline 320x240 SPS + PPS + IDR / P 切片（供无 ffmpeg 环境单测）
_SYNTHETIC_H264_CONFIG = (
    b"\x00\x00\x00\x01\x67\x42\xc0\x1e\xd9\x01\x41\xfb\x01\x10\x00\x00\x03\x00\x10\x00\x00\x03\x03\xc0\xf1\x62\xe4\x80"
    b"\x00\x00\x00\x01\x68\xcb\x83\xcb\x20"
)
_SYNTHETIC_H264_IDR = b"\x00\x00\x00\x01\x65\x88\x84\x00\x10\xff"
_SYNTHETIC_H264_P = b"\x00\x00\x00\x01\x41\x9a\x24\x6c\xff"


def _ffmpeg_annexb_stream(codec: str, width: int = 320, height: int = 240) -> bytes | None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    if codec == "hevc":
        enc_args = ["-c:v", "libx265", "-x265-params", "bframes=0:keyint=10:repeat-headers=1", "-f", "hevc"]
    else:
        enc_args = ["-c:v", "libx264", "-preset", "ultrafast", "-bf", "0", "-g", "10", "-f", "h264"]
    proc = subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc=size={width}x{height}:rate=15:duration=1",
            *enc_args,
            "pipe:1",
        ],
        capture_output=True,
        timeout=15,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout:
        return None
    return proc.stdout


def _split_h264_access_units(stream: bytes) -> tuple[bytes, list[tuple[int, bytes]]]:
    sps_pps: list[bytes] = []
    frames: list[tuple[int, bytes]] = []
    for nal in mirror_recorder.annexb_nals(stream):
        nt = nal[0] & 0x1F
        raw = b"\x00\x00\x00\x01" + nal
        if nt in {7, 8}:
            if raw not in sps_pps:
                sps_pps.append(raw)
        elif 1 <= nt <= 5:
            flags = h264_transport.KEY_FLAG if nt == 5 else 0
            frames.append((flags, raw))
    return b"".join(sps_pps), frames


def _split_hevc_access_units(stream: bytes) -> tuple[bytes, list[tuple[int, bytes]]]:
    params: list[bytes] = []
    frames: list[tuple[int, bytes]] = []
    for nal in mirror_recorder.annexb_nals(stream):
        if len(nal) < 2:
            continue
        nt = (nal[0] >> 1) & 0x3F
        raw = b"\x00\x00\x00\x01" + nal
        if nt in {32, 33, 34}:
            if raw not in params:
                params.append(raw)
        elif 0 <= nt <= 31:
            flags = h264_transport.KEY_FLAG if 16 <= nt <= 21 else 0
            frames.append((flags, raw))
    return b"".join(params), frames


class _DummyH264Session(h264_transport.H264StreamSession):
    def __init__(self, *, hevc: bool = False) -> None:
        if hevc:
            self._stream_magic = h266_magic = h264_transport.STREAM_MAGIC_HEVC
            self._codec_label = "hevc"
            _ = h266_magic
        super().__init__(
            device_key="android:test",
            device_kind="android",
            device_name="Test Phone",
            identifier="serial123",
            log=lambda _msg: None,
        )
        self._started = True


class MirrorRecorderTest(unittest.TestCase):
    def test_h264_mp4_muxer_produces_valid_iso_bmff_and_decodes_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "rec-h264.mp4"
            real_stream = _ffmpeg_annexb_stream("h264", 320, 240)
            if real_stream is not None:
                config, frames = _split_h264_access_units(real_stream)
            else:
                config = _SYNTHETIC_H264_CONFIG
                frames = [(h264_transport.KEY_FLAG, _SYNTHETIC_H264_IDR), (0, _SYNTHETIC_H264_P)]

            rec = mirror_recorder.Mp4StreamRecorder(
                recording_id="tok_h264_1234567890",
                target_path=out,
                codec="h264",
                config=config,
                initial_gop=[],
                width=320,
                height=240,
                dimensions_parser=h264_transport.h264_dimensions,
            )
            t0 = time.monotonic()
            for idx, (flags, data) in enumerate(frames):
                rec.offer(flags, data, t0 + idx * (1.0 / 15.0))
            result = rec.stop()

            self.assertTrue(out.is_file())
            self.assertGreater(result["size"], 128)
            self.assertEqual(result["width"], 320)
            self.assertEqual(result["height"], 240)
            self.assertEqual(result["frames"], len(frames))
            raw = out.read_bytes()
            self.assertIn(b"ftypmp42", raw[:32])
            self.assertIn(b"avc1", raw)
            self.assertIn(b"avcC", raw)

            ffmpeg = shutil.which("ffmpeg")
            if ffmpeg and real_stream is not None:
                verify = subprocess.run(
                    [ffmpeg, "-v", "error", "-i", str(out), "-f", "null", "-"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                self.assertEqual(verify.returncode, 0, msg=verify.stderr)
                self.assertEqual(verify.stderr.strip(), "")

    def test_hevc_mp4_muxer_sets_hvc1_array_completeness_and_decodes_cleanly(self) -> None:
        real_stream = _ffmpeg_annexb_stream("hevc", 320, 240)
        if real_stream is None:
            self.skipTest("当前环境缺少 libx265，跳过真实 HEVC 解码校验")
        config, frames = _split_hevc_access_units(real_stream)
        self.assertTrue(frames)
        hvcc = mirror_recorder.build_hvcc(config)
        # hvc1 要求每个参数集数组首字节最高位 array_completeness=1
        self.assertIn(bytes([0x80 | 32]), hvcc)
        self.assertIn(bytes([0x80 | 33]), hvcc)
        self.assertIn(bytes([0x80 | 34]), hvcc)

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "rec-hevc.mp4"
            rec = mirror_recorder.Mp4StreamRecorder(
                recording_id="tok_hevc_1234567890",
                target_path=out,
                codec="hevc",
                config=config,
                initial_gop=[],
                width=320,
                height=240,
                dimensions_parser=h264_transport.hevc_dimensions,
            )
            t0 = time.monotonic()
            for idx, (flags, data) in enumerate(frames):
                rec.offer(flags, data, t0 + idx * (1.0 / 15.0))
            result = rec.stop()
            self.assertEqual(result["codec"], "hevc")
            self.assertEqual(result["frames"], len(frames))

            ffmpeg = shutil.which("ffmpeg")
            if ffmpeg:
                verify = subprocess.run(
                    [ffmpeg, "-v", "error", "-i", str(out), "-f", "null", "-"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                self.assertEqual(verify.returncode, 0, msg=verify.stderr)
                self.assertEqual(verify.stderr.strip(), "")

    def test_static_screen_gop_seeding_records_without_new_live_frames(self) -> None:
        session = _DummyH264Session()
        session._publish_packet(h264_transport.CONFIG_FLAG, _SYNTHETIC_H264_CONFIG)
        session._publish_packet(h264_transport.KEY_FLAG | 1000, _SYNTHETIC_H264_IDR)
        session._publish_packet(2000, _SYNTHETIC_H264_P)

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "static.mp4"
            started = session.start_recording("tok_static_12345678", out)
            self.assertTrue(started["active"])
            time.sleep(0.12)
            # 期间没有任何新视频包到达（完全静止的手机屏幕）
            result = session.stop_recording()
            self.assertTrue(out.is_file())
            self.assertEqual(result["frames"], 2)
            self.assertGreaterEqual(result["durationMs"], 100)
        session.stop()

    def test_rotation_auto_stops_and_exposes_completed_recording_in_status(self) -> None:
        session = _DummyH264Session()
        session._publish_packet(h264_transport.CONFIG_FLAG, _SYNTHETIC_H264_CONFIG)
        session._publish_packet(h264_transport.KEY_FLAG | 1000, _SYNTHETIC_H264_IDR)

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "rotate.mp4"
            session.start_recording("tok_rotate_12345678", out)
            session._publish_packet(2000, _SYNTHETIC_H264_P)
            time.sleep(0.05)
            # 模拟横竖屏切换导致分辨率改变
            session._notify_recorder_config(_SYNTHETIC_H264_CONFIG, 240, 320)
            deadline = time.monotonic() + 2.0
            completed = None
            while time.monotonic() < deadline:
                rec_state = session.recording_status()
                if rec_state.get("completed") is not None:
                    completed = rec_state["completed"]
                    break
                time.sleep(0.02)
            self.assertIsNotNone(completed)
            assert completed is not None
            self.assertEqual(completed["autoStopReason"], "rotation")
            self.assertTrue(out.is_file())
            # 停止会话时未登记到 sidecar 的完成文件自动清理
            session.stop()
            self.assertFalse(out.exists())

    def test_session_stop_aborts_active_recording_and_deletes_temp_file(self) -> None:
        session = _DummyH264Session()
        session._publish_packet(h264_transport.CONFIG_FLAG, _SYNTHETIC_H264_CONFIG)
        session._publish_packet(h264_transport.KEY_FLAG | 1000, _SYNTHETIC_H264_IDR)

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "aborted.mp4"
            session.start_recording("tok_abort_123456789", out)
            self.assertTrue(out.exists())
            session.stop()
            self.assertFalse(out.exists())

    def test_sidecar_record_start_stop_and_release_handlers(self) -> None:
        session = _DummyH264Session()
        session._publish_packet(h264_transport.CONFIG_FLAG, _SYNTHETIC_H264_CONFIG)
        session._publish_packet(h264_transport.KEY_FLAG | 1000, _SYNTHETIC_H264_IDR)

        with tempfile.TemporaryDirectory() as tmp:
            rec_dir = Path(tmp) / "recordings"
            with (
                mock.patch.object(sidecar, "RECORDING_DIR", rec_dir),
                mock.patch.object(sidecar._MIRROR, "_session", session),
            ):
                sidecar._clear_all_recordings()
                params = {"deviceKey": session.device_key, "sessionId": session.token}
                started = sidecar.handle_mirror_record_start(params)
                self.assertTrue(started["active"])
                token = started["recordingId"]
                self.assertGreaterEqual(len(token), 16)

                time.sleep(0.06)
                stopped = sidecar.handle_mirror_record_stop(params)
                self.assertEqual(stopped["token"], token)
                rec_file = Path(stopped["path"])
                self.assertTrue(rec_file.is_file())
                self.assertGreater(stopped["size"], 0)

                released = sidecar.handle_mirror_record_release({"token": token})
                self.assertTrue(released["released"])
                self.assertFalse(rec_file.exists())
        session.stop()


if __name__ == "__main__":
    unittest.main()

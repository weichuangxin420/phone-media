"""H.264 framing, resolution and backpressure; no device operations."""
import queue
import struct
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
from android_video import (  # noqa: E402
    AndroidVideoSession, CONFIG_FLAG, KEY_FLAG, CLIENT_PACKETS, MAX_GOP_BYTES,
    _Client, capture_max_size, h264_dimensions, scrcpy_server_path,
)
from mirror import MirrorError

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

    def test_cancelled_push_does_not_create_a_new_forward_or_server(self):
        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test", identifier="test"
        )
        def cancel_push(*_args):
            session._stop.set()
            return subprocess.CompletedProcess([], 0, b"", b"")
        with patch.object(session, "_run_adb", side_effect=cancel_push) as adb, patch.object(session, "_cleanup_capture") as cleanup:
            session._capture_video(Path("server.jar"))
        self.assertEqual(adb.call_count, 1)
        self.assertEqual(adb.call_args.args[0], "push")
        cleanup.assert_called_once()


if __name__ == "__main__":
    unittest.main()

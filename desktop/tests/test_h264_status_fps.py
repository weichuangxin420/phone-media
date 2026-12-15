"""H264StreamSession.status 的 sourceFps 不能因两帧共享时间戳而除零。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))

from h264_transport import H264StreamSession  # noqa: E402


def make_session() -> H264StreamSession:
    return H264StreamSession(device_kind="iphone", device_key="iphone:test", device_name="test", identifier="test", log=lambda _line: None)


class H264StatusFpsTests(unittest.TestCase):
    def test_same_timestamp_frames_do_not_divide_by_zero(self) -> None:
        session = make_session()
        with session._lock:
            session._frame_times.extend([100.0, 100.0])
        with patch("h264_transport.time.monotonic", return_value=100.1):
            status = session.status()
        self.assertEqual(status["sourceFps"], 0.0)
        self.assertEqual(status["transport"], "h264")

    def test_distinct_timestamps_still_compute_fps(self) -> None:
        session = make_session()
        with session._lock:
            session._frame_times.extend([100.0, 100.1])
        with patch("h264_transport.time.monotonic", return_value=100.15):
            status = session.status()
        self.assertEqual(status["sourceFps"], 10.0)


if __name__ == "__main__":
    unittest.main()

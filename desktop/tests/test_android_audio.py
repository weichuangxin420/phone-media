"""Android 投屏音频握手/payload：不启动 scrcpy、不连接任何设备。"""
import io
import socket
import struct
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
from android_video import AndroidVideoSession  # noqa: E402
from mirror import MirrorError  # noqa: E402

# scrcpy 的 AudioCodec.RAW id 为 0x00726177（4 字节 00 72 61 77）。
RAW_CODEC = 0x00726177


def _session() -> AndroidVideoSession:
    return AndroidVideoSession(
        device_key="android:test", device_kind="android", device_name="test", identifier="test",
        log=lambda _message: None,
    )


class AndroidAudioTests(unittest.TestCase):
    def test_payload_only_advertises_audio_after_pcm_arrives(self):
        session = _session()
        session._port = 12345
        session._audio_socket = socket.socket()
        self.assertNotIn("audioUrl", session._session_payload("http://x/stream/t"))
        session._audio_broadcaster.publish(b"\x00" * 4096)
        payload = session._session_payload("http://x/stream/t")
        self.assertEqual(payload["audio"], {"codec": "pcm_s16le", "sampleRate": 48000, "channels": 2})
        self.assertEqual(payload["audioUrl"], "http://127.0.0.1:12345/audio/" + session.token)
        self.assertEqual(payload["transport"], "mjpeg")
        session._audio_socket.close()

    def test_audio_route_needs_the_same_token_as_the_stream(self):
        session = _session()
        self.assertFalse(session.authorized_audio_path("/audio/" + session.token))
        session._audio_broadcaster.publish(b"\x00" * 4)
        self.assertTrue(session.authorized_audio_path("/audio/" + session.token))
        self.assertTrue(session.authorized_audio_path("/audio/" + session.token + "?v=1"))
        self.assertFalse(session.authorized_audio_path("/stream/" + session.token))

    def _drain(self, session: AndroidVideoSession, expect: int) -> dict:
        thread = threading.Thread(target=session._read_audio, daemon=True)
        thread.start()
        deadline = time.monotonic() + 3.0
        while session._audio_broadcaster.stats()["packets"] < expect and time.monotonic() < deadline:
            time.sleep(0.01)
        stats = session._audio_broadcaster.stats()
        session._stop.set()
        session._close_audio()
        thread.join(timeout=2.0)
        self.assertFalse(thread.is_alive())
        return stats

    def test_handshake_and_pcm_frames_skip_codec_config(self):
        session = _session()
        ours, theirs = socket.socketpair()
        session._audio_socket = ours
        pcm = bytes(range(64))
        # 音频 socket 不是第一条连接，没有 dummy 字节，直接以 codec id 开头。
        theirs.sendall(struct.pack(">I", RAW_CODEC))
        theirs.sendall(struct.pack(">QI", 1 << 63, 3) + b"cfg")
        theirs.sendall(struct.pack(">QI", 42, len(pcm)) + pcm)
        stats = self._drain(session, 1)
        self.assertEqual(stats["packets"], 1)
        self.assertEqual(stats["bytes"], len(pcm))
        self.assertEqual(stats["ptsUs"], 42)
        theirs.close()

    def test_handshake_tolerates_a_leading_dummy_byte(self):
        session = _session()
        ours, theirs = socket.socketpair()
        session._audio_socket = ours
        # 音频 socket 若成为第一条连接，scrcpy 会先写 dummy 0x00，再写 codec id。
        theirs.sendall(b"\x00")
        theirs.sendall(struct.pack(">I", RAW_CODEC))
        theirs.sendall(struct.pack(">QI", 7, 4) + b"\x01\x02\x03\x04")
        stats = self._drain(session, 1)
        self.assertEqual(stats["packets"], 1)
        self.assertEqual(stats["bytes"], 4)
        theirs.close()

    def test_disabled_audio_stream_is_not_an_error(self):
        session = _session()
        ours, theirs = socket.socketpair()
        session._audio_socket = ours
        # scrcpy 在音频采集被禁用时写 4 字节 0，随后继续只投视频。
        theirs.sendall(b"\x00\x00\x00\x00")
        thread = threading.Thread(target=session._read_audio, daemon=True)
        thread.start()
        thread.join(timeout=2.0)
        self.assertFalse(thread.is_alive())
        self.assertEqual(session._audio_broadcaster.stats()["packets"], 0)
        theirs.close()



class AndroidAudioDegradeTests(unittest.TestCase):
    """音频失败边界：连接失败快速报错，仅线程启动失败可降级。"""

    def test_audio_connect_oserror_raises_clear_error_and_closes_broadcaster(self):
        logs: list[str] = []
        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test",
            identifier="test", log=logs.append,
        )
        session._port = 12345
        with mock.patch("android_video.socket.create_connection", side_effect=OSError("refused")):
            with self.assertRaises(MirrorError) as caught:
                session._start_audio()
        self.assertIn("手机声音通道握手失败", str(caught.exception))
        self.assertIsNone(session._audio_socket)
        self.assertTrue(session._audio_broadcaster._closed)
        self.assertTrue(any("capture audio-connect failed class=OSError" in line for line in logs))
        self.assertNotIn("audioUrl", session._session_payload("http://x/stream/t"))

    def test_capture_fails_fast_without_misaligned_control_connect(self):
        logs: list[str] = []
        session = AndroidVideoSession(
            device_key="android:test", device_kind="android", device_name="test",
            identifier="test", log=logs.append, audio=True,
        )
        video_local, video_remote = socket.socketpair()
        control_local, control_remote = socket.socketpair()
        fake_process = mock.Mock()
        fake_process.stdout = io.BytesIO(b"")
        fake_process.poll.return_value = None
        calls = {"count": 0}

        def fake_connect(address, timeout=None):
            calls["count"] += 1
            if calls["count"] == 1:
                # create_connection 会给 socket 设置 timeout；否则 _recv 会一直阻塞。
                video_local.settimeout(timeout)
                return video_local
            if calls["count"] == 2:
                raise OSError("audio refused")
            # 走到这里说明音频失败后仍尝试 control——正是协议错位。
            return control_local

        def fake_adb(*args, **_kwargs):
            if args and args[0] == "forward":
                return types.SimpleNamespace(returncode=0, stdout=b"45678\n", stderr=b"")
            return types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

        try:
            # 视频 socket 只发 dummy 字节：真实 scrcpy 要等三条 socket 接齐后
            # 才写 codec header，因此这里不应、也不能出现 streaming。
            video_remote.sendall(b"\x00")
            with mock.patch("android_video.socket.create_connection", side_effect=fake_connect), \
                 mock.patch("android_video.subprocess.Popen", return_value=fake_process), \
                 mock.patch("android_video.push_file_via_adbutils", return_value=90624), \
                 mock.patch.object(session, "_run_adb", side_effect=fake_adb):
                thread = threading.Thread(
                    target=session._capture_video, args=(Path("scrcpy-server.jar"),), daemon=True
                )
                thread.start()
                deadline = time.monotonic() + 5.0
                while session._error is None and time.monotonic() < deadline:
                    time.sleep(0.01)
                thread.join(timeout=5.0)
                self.assertFalse(thread.is_alive())
            self.assertIsNotNone(session._error)
            self.assertIn("手机声音通道握手失败", session._error)
            # 只发生 video + audio 两次连接，没有第 3 条错位的 control 连接。
            self.assertEqual(calls["count"], 2)
            self.assertFalse(any("capture streaming" in line for line in logs))
            self.assertFalse(any("capture stage=control-connect" in line for line in logs))
            self.assertTrue(
                any("capture diagnostic stage=audio-connect class=MirrorError" in line for line in logs)
            )
            self.assertIsNone(session._audio_socket)
            self.assertTrue(session._audio_broadcaster._closed)
        finally:
            for stream in (video_local, video_remote, control_local, control_remote):
                try:
                    stream.close()
                except OSError:
                    pass

if __name__ == "__main__":
    unittest.main()
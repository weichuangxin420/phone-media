"""iPhone 投屏音频：命令参数、回环握手、PCM 门控、协议校验与降级；不依赖真机。"""
import io
import socket
import struct
import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
from audio_transport import (
    AUDIO_CHANNELS, AUDIO_FORMAT_S16LE, AUDIO_MAGIC, AUDIO_SAMPLE_RATE,
    AUDIO_VERSION, audio_header_bytes,
)
from ios_video import (
    AUDIO_ACCEPT_TIMEOUT_SECONDS, AUDIO_PERMISSION_GRACE_SECONDS, IOSVideoSession, iphone_video_command,
)
from mirror import IPHONE_FIRST_FRAME_TIMEOUT_SECONDS, MirrorError


def _header(
    magic: bytes = AUDIO_MAGIC,
    version: int = AUDIO_VERSION,
    fmt: int = AUDIO_FORMAT_S16LE,
    rate: int = AUDIO_SAMPLE_RATE,
    channels: int = AUDIO_CHANNELS,
) -> bytes:
    return struct.pack(">4sHHII", magic, version, fmt, rate, channels)


def _wait_until(predicate, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


class IOSAudioTests(unittest.TestCase):
    def session(self):
        return IOSVideoSession(
            device_key="iphone:test", device_kind="iphone",
            device_name="测试手机", identifier="test",
        )

    def start_audio(self, first_pcm: float = 1.0, accept: float = 1.0, handshake: float = 1.0):
        session = self.session()
        session._audio_first_pcm_timeout = first_pcm
        session._audio_accept_timeout = accept
        session._audio_handshake_timeout = handshake
        session._start_audio_listener()
        thread = threading.Thread(target=session._accept_audio, daemon=True)
        session._audio_thread = thread
        thread.start()
        return session, thread

    def connect(self, session):
        return socket.create_connection(("127.0.0.1", session._audio_port), timeout=2)

    def handshake(self, client, session, payload: bytes = b"") -> None:
        client.sendall(session._audio_token.encode("ascii") + b"\n" + audio_header_bytes() + payload)

    def test_command_adds_audio_port_and_token_only_when_provided(self):
        plain = iphone_video_command("helper", "测试手机")
        self.assertNotIn("--audio-port", plain)
        command = iphone_video_command(
            "helper", "测试手机", "1080p", audio_port=45678, audio_token="a" * 32,
        )
        self.assertEqual(command[command.index("--audio-port") + 1], "45678")
        self.assertEqual(command[command.index("--audio-token") + 1], "a" * 32)
        self.assertEqual(command[command.index("--max-short-edge") + 1], "1080")
        with self.assertRaises(MirrorError):
            iphone_video_command("helper", "测试手机", audio_port=0, audio_token="a")

    def test_first_pcm_enables_payload_and_audio_path(self):
        session, thread = self.start_audio()
        client = self.connect(session)
        try:
            self.handshake(client, session, b"\x01\x02\x03\x04")
            self.assertTrue(_wait_until(lambda: session._audio_broadcaster.ready))
            payload = session._session_payload("http://127.0.0.1/stream/token")
            self.assertIn("/audio/" + session.token, payload["audioUrl"])
            self.assertEqual(payload["audio"]["codec"], "pcm_s16le")
            self.assertTrue(session.authorized_audio_path("/audio/" + session.token))
            self.assertFalse(session.authorized_audio_path("/audio/other"))
            client.sendall(b"\x05\x06\x07\x08")
            self.assertTrue(_wait_until(
                lambda: session._audio_broadcaster.stats()["bytes"] >= 8))
        finally:
            client.close()
            session._close_audio()
        thread.join(timeout=1)
        self.assertFalse(thread.is_alive())

    def test_header_without_pcm_does_not_advertise_audio(self):
        # helper 可能握手成功但随后因格式守卫/写失败禁用音频；不能提前 advertise。
        session, thread = self.start_audio()
        client = self.connect(session)
        try:
            self.handshake(client, session)
            time.sleep(0.1)
            payload = session._session_payload("http://127.0.0.1/stream/token")
            self.assertNotIn("audioUrl", payload)
            self.assertIsNone(session.status()["audioUrl"])
            self.assertFalse(session.authorized_audio_path("/audio/" + session.token))
            self.assertEqual(session._audio_broadcaster.stats()["bytes"], 0)
        finally:
            client.close()
            session._close_audio()
        thread.join(timeout=1)
        self.assertFalse(thread.is_alive())

    def test_eof_before_first_pcm_stays_silent_and_not_authorized(self):
        session, thread = self.start_audio()
        client = self.connect(session)
        self.handshake(client, session)
        client.close()
        thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        started = time.monotonic()
        payload = session._session_payload("http://127.0.0.1/stream/token")
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertNotIn("audioUrl", payload)
        self.assertFalse(session.authorized_audio_path("/audio/" + session.token))
        self.assertTrue(session._audio_broadcaster._closed)

    def test_invalid_header_is_rejected_before_publishing_pcm(self):
        cases = {
            "magic": _header(magic=b"XMD A"),
            "version": _header(version=2),
            "format": _header(fmt=2),
            "rate": _header(rate=44100),
            "channels": _header(channels=1),
        }
        for name, header in cases.items():
            with self.subTest(field=name):
                session, thread = self.start_audio()
                client = self.connect(session)
                try:
                    client.sendall(
                        session._audio_token.encode("ascii") + b"\n" + header
                        + b"\x01\x02\x03\x04")
                    time.sleep(0.15)
                    self.assertFalse(session._audio_broadcaster.ready)
                    self.assertFalse(
                        session.authorized_audio_path("/audio/" + session.token))
                    self.assertEqual(session._audio_broadcaster.stats()["bytes"], 0)
                finally:
                    client.close()
                    session._close_audio()
                thread.join(timeout=1)
                self.assertFalse(thread.is_alive())

    def test_pcm_is_published_on_four_byte_frame_boundaries(self):
        session, thread = self.start_audio()
        client = self.connect(session)
        try:
            self.handshake(client, session)
            client.sendall(b"\x01" * 6)
            self.assertTrue(_wait_until(
                lambda: session._audio_broadcaster.stats()["bytes"] > 0))
            self.assertEqual(session._audio_broadcaster.stats()["bytes"], 4)
            client.sendall(b"\x02\x02")
            self.assertTrue(_wait_until(
                lambda: session._audio_broadcaster.stats()["bytes"] == 8))
        finally:
            client.close()
            session._close_audio()
        thread.join(timeout=1)
        self.assertFalse(thread.is_alive())

    def test_audio_eof_keeps_video_publishing_and_clears_authorization(self):
        session, thread = self.start_audio()
        client = self.connect(session)
        self.handshake(client, session, b"\x01\x02\x03\x04")
        self.assertTrue(_wait_until(lambda: session._audio_broadcaster.ready))
        self.assertTrue(session.authorized_audio_path("/audio/" + session.token))
        client.close()
        thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        self.assertFalse(session.authorized_audio_path("/audio/" + session.token))
        self.assertIsNone(session.status()["audioUrl"])
        session._publish_packet(0, b"video")
        self.assertGreaterEqual(session._frames, 1)
        self.assertFalse(session._error)

    def test_close_audio_is_idempotent_and_releases_thread(self):
        session, thread = self.start_audio()
        client = self.connect(session)
        self.handshake(client, session, b"\x01\x02\x03\x04")
        self.assertTrue(_wait_until(lambda: session._audio_broadcaster.ready))
        session._close_audio()
        self.assertIsNone(session._audio_listener)
        self.assertIsNone(session._audio_conn)
        self.assertTrue(session._audio_broadcaster._closed)
        self.assertFalse(session.authorized_audio_path("/audio/" + session.token))
        session._close_audio()
        client.close()
        thread.join(timeout=1)
        self.assertFalse(thread.is_alive())

    def test_accept_timeout_closes_listener_and_broadcaster(self):
        session, thread = self.start_audio(accept=0.2)
        thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        self.assertIsNone(session._audio_listener)
        self.assertTrue(session._audio_broadcaster._closed)
        self.assertFalse(session.authorized_audio_path("/audio/" + session.token))

    def test_accept_timeout_covers_permission_prompts(self):
        self.assertGreaterEqual(AUDIO_ACCEPT_TIMEOUT_SECONDS,
                                IPHONE_FIRST_FRAME_TIMEOUT_SECONDS + AUDIO_PERMISSION_GRACE_SECONDS)

    def test_start_payload_never_waits_for_permission_and_late_pcm_updates_same_session(self):
        session, thread = self.start_audio(accept=5.0)
        try:
            started = time.monotonic()
            payload = session._session_payload("http://127.0.0.1/stream/token")
            self.assertLess(time.monotonic() - started, .3)
            self.assertNotIn("audioUrl", payload)
            self.assertIsNotNone(session._audio_listener)
            self.assertFalse(session.authorized_audio_path("/audio/" + session.token))
            self.assertIsNone(session.status()["audioUrl"])
            with self.connect(session) as client:
                self.handshake(client, session, b"\x01\x02\x03\x04")
                self.assertTrue(_wait_until(lambda: session.status()["audioUrl"] is not None))
                self.assertTrue(thread.is_alive())
                state = session.status()
                self.assertEqual(state["sessionId"], payload["sessionId"])
                self.assertEqual(state["audio"]["codec"], "pcm_s16le")
                self.assertTrue(session.authorized_audio_path("/audio/" + session.token))
        finally:
            session._close_audio()

    def test_helper_permission_denial_releases_pending_audio_listener(self):
        session, thread = self.start_audio(accept=30.0)
        try:
            session._drain_native_stderr(SimpleNamespace(stderr=io.BytesIO(
                b"[ios-capture] audio disabled reason=permission_denied\n")))
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())
            self.assertTrue(session._audio_finished.is_set())
            self.assertIsNone(session._audio_listener)
            self.assertIsNone(session.status()["audioUrl"])
        finally:
            session._close_audio()

    def test_valid_header_without_pcm_expires_without_exposing_http_audio(self):
        session, thread = self.start_audio(first_pcm=.15)
        try:
            with self.connect(session) as client:
                self.handshake(client, session)
                self.assertFalse(session._audio_finished.wait(.4), "首帧前已授权音频不能被过早关闭")
                session._first_frame.set()
                self.assertTrue(session._audio_finished.wait(2.0))
                self.assertIsNone(session.status()["audioUrl"])
                self.assertFalse(session.authorized_audio_path("/audio/" + session.token))
                self.assertIsNone(session._audio_conn)
        finally:
            session._close_audio()
        thread.join(timeout=1)
        self.assertFalse(thread.is_alive())

    def test_wrong_token_is_rejected_and_not_advertised(self):
        session, thread = self.start_audio(accept=5.0)
        client = self.connect(session)
        try:
            client.sendall(b"y" * 32 + b"\n" + audio_header_bytes())
            self.assertTrue(_wait_until(lambda: session._audio_finished.is_set()))
            self.assertFalse(session._audio_broadcaster.ready)
            payload = session._session_payload("http://127.0.0.1/stream/token")
            self.assertNotIn("audioUrl", payload)
            self.assertFalse(session.authorized_audio_path("/audio/" + session.token))
        finally:
            client.close()
            session._close_audio()
            thread.join(timeout=2)

    def test_handshake_deadline_releases_thread_when_client_stalls(self):
        session, thread = self.start_audio(handshake=0.2)
        client = self.connect(session)
        try:
            client.sendall(b"x")
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())
            self.assertIsNone(session._audio_listener)
            self.assertTrue(session._audio_broadcaster._closed)
        finally:
            client.close()
            session._close_audio()


if __name__ == "__main__":
    unittest.main()

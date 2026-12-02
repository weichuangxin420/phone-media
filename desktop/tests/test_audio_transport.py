"""Android 投屏音频广播：framing、有界缓冲与回环 HTTP 输出；不连接设备。"""
import http.server
import socketserver
import sys
import threading
import time
import unittest
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
from audio_transport import (  # noqa: E402
    AUDIO_CLIENT_BUFFER_BYTES, AUDIO_FRAME_BYTES, AUDIO_HEADER, AUDIO_MAGIC,
    AUDIO_SAMPLE_RATE, AUDIO_VERSION, PcmAudioBroadcaster, audio_header_bytes,
)


def _pcm(frames: int, value: int = 0x0100) -> bytes:
    return value.to_bytes(2, "little") * (frames * 2)


class AudioTransportTests(unittest.TestCase):
    def test_header_matches_the_browser_side_protocol(self):
        header = audio_header_bytes()
        self.assertEqual(len(header), 16)
        # 渲染层 audio.ts 的 parsePcmHeader 固定按这个偏移读取。
        self.assertEqual(header[0:4], b"PMDA")
        self.assertEqual(int.from_bytes(header[4:6], "big"), AUDIO_VERSION)
        self.assertEqual(int.from_bytes(header[6:8], "big"), 1)
        self.assertEqual(int.from_bytes(header[8:12], "big"), AUDIO_SAMPLE_RATE)
        self.assertEqual(int.from_bytes(header[12:16], "big"), 2)
        self.assertEqual(AUDIO_HEADER.size, 16)

    def test_publish_before_any_client_does_not_grow_unbounded(self):
        broadcaster = PcmAudioBroadcaster()
        for _ in range(10):
            broadcaster.publish(_pcm(4096))
        self.assertEqual(broadcaster.stats()["clients"], 0)
        self.assertTrue(broadcaster.ready)

    def test_client_gets_frames_in_order_and_is_bounded(self):
        broadcaster = PcmAudioBroadcaster()
        self.assertTrue(broadcaster.ready is False)
        clients = []
        handler = _FakeHandler(clients)
        thread = threading.Thread(target=broadcaster.serve_client, args=(handler,), daemon=True)
        thread.start()
        deadline = time.monotonic() + 2.0
        while not clients and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertTrue(clients, "client was not registered")
        broadcaster.publish(_pcm(1024, 1))
        self.assertTrue(broadcaster.ready)
        received = clients[0].read(4096, timeout=2.0)
        self.assertEqual(len(received), 4096)
        self.assertEqual(received, _pcm(1024, 1))
        self.assertEqual(handler.protocol_header, audio_header_bytes())
        # 持续写入超过客户端上限：最旧数据被丢弃，但进程不阻塞、连接不报错。
        chunk = _pcm(4096, 2)
        for _ in range(int(AUDIO_CLIENT_BUFFER_BYTES / len(chunk)) + 4):
            broadcaster.publish(chunk)
        self.assertGreater(broadcaster.stats()["droppedBytes"], 0)
        broadcaster.close()
        thread.join(timeout=2.0)

    def test_close_wakes_blocked_client(self):
        broadcaster = PcmAudioBroadcaster()
        clients = []
        handler = _FakeHandler(clients)
        thread = threading.Thread(target=broadcaster.serve_client, args=(handler,), daemon=True)
        thread.start()
        deadline = time.monotonic() + 2.0
        while not clients and time.monotonic() < deadline:
            time.sleep(0.005)
        broadcaster.close()
        thread.join(timeout=2.0)
        self.assertFalse(thread.is_alive())

    def test_http_client_reads_header_then_pcm(self):
        broadcaster = PcmAudioBroadcaster()

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                broadcaster.serve_client(self)

            def log_message(self, *_args):
                pass

        server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            def feed():
                time.sleep(0.1)
                broadcaster.publish(_pcm(1024, 3))

            threading.Thread(target=feed, daemon=True).start()
            with urllib.request.urlopen(
                "http://127.0.0.1:%d/audio/token" % server.server_address[1], timeout=5
            ) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers.get("Access-Control-Allow-Origin"), "*")
                self.assertEqual(response.read(16), audio_header_bytes())
                body = response.read(4096)
            self.assertEqual(body, _pcm(1024, 3))
            self.assertEqual(len(body) % AUDIO_FRAME_BYTES, 0)
        finally:
            broadcaster.close()
            server.shutdown()
            server.server_close()


class _FakeHandler:
    """只实现 serve_client 用到的 HTTP 写接口，避免占用真实端口。"""

    def __init__(self, clients):
        self._clients = clients
        self.headers = []
        self.protocol_header = None
        self.wfile = _RecordingStream(clients, self)

    def send_response(self, status):
        self.status = status

    def send_header(self, name, value):
        self.headers.append((name, value))

    def end_headers(self):
        self.status = 200

    def send_error(self, status, message=""):
        self.status = status


class _RecordingStream:
    def __init__(self, clients, handler):
        self._clients = clients
        self._handler = handler
        self._buffer = bytearray()
        self._condition = threading.Condition()

    def write(self, data):
        if len(data) == 16 and bytes(data) == audio_header_bytes():
            self._handler.protocol_header = bytes(data)
            self._clients.append(self)
            return
        with self._condition:
            self._buffer.extend(data)
            self._condition.notify_all()

    def flush(self):
        pass

    def read(self, count, timeout=1.0):
        deadline = time.monotonic() + timeout
        with self._condition:
            while len(self._buffer) < count and time.monotonic() < deadline:
                self._condition.wait(0.05)
            data = bytes(self._buffer[:count])
            del self._buffer[:count]
            return data


if __name__ == "__main__":
    unittest.main()
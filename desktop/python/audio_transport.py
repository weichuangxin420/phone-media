"""Android / iPhone 投屏音频（手机侧原始 PCM）的本地广播与 HTTP 输出。

手机侧只传原始 PCM：scrcpy server 用 `audio_codec=raw` 输出 48 kHz / 双声道 /
16-bit 小端，服务端不加任何编码；这里做「按客户端的有界缓冲 + 丢最旧」广播，
再通过同一个回环 HTTP 服务（与视频同 token 校验）发给投屏窗口。
浏览器端只拿到 16 字节头 + 连续 PCM，不经过 FFmpeg，也不落盘。
"""
from __future__ import annotations

import http.server
import socket
import struct
import threading
from collections import deque
from typing import Callable

AUDIO_MAGIC = b"PMDA"
AUDIO_VERSION = 1
AUDIO_CHANNELS = 2
AUDIO_SAMPLE_RATE = 48000
AUDIO_FORMAT_S16LE = 1
# 16-bit * 双声道 = 每帧 4 字节；播放端按固定帧数切 AudioBuffer。
AUDIO_FRAME_BYTES = AUDIO_CHANNELS * 2
# 16 字节，大端：magic(4) | version(u16) | format(u16) | sampleRate(u32) | channels(u32)。
# 字段顺序与渲染层 audio.ts 的 parsePcmHeader 一一对应，改动必须两边同步。
AUDIO_HEADER = struct.Struct(">4sHHII")
# 每个客户端最多缓冲 400 ms：投屏窗口解码偶尔卡顿时丢最旧音频，而不是无限增长。
AUDIO_CLIENT_BUFFER_BYTES = int(AUDIO_SAMPLE_RATE * AUDIO_FRAME_BYTES * 0.4)
AUDIO_MAX_CLIENTS = 2
# 渲染层停读/假死时不能永久占住 HTTP handler 线程；视频通道同样有 2 秒写超时。
AUDIO_CLIENT_WRITE_TIMEOUT_SECONDS = 2.0


class PcmAudioBroadcaster:
    """把 PCM 帧广播给最多两个本地播放客户端；没有客户端时直接丢弃。"""

    def __init__(self, log: Callable[[str], None] | None = None) -> None:
        self._log = log
        self._lock = threading.Lock()
        self._clients: set[_AudioClient] = set()
        self._closed = False
        self._ready = threading.Event()
        self._packets = 0
        self._bytes = 0
        self._dropped_bytes = 0
        self._last_pts_us = 0

    # ---------- 采集侧 ----------

    def publish(self, data: bytes, pts_us: int = 0) -> None:
        """写入一块 PCM；服务端已按帧对齐，这里只负责分发和统计。"""
        if not data:
            return
        with self._lock:
            if self._closed:
                return
            clients = tuple(self._clients)
            self._packets += 1
            self._bytes += len(data)
            self._last_pts_us = int(pts_us)
        for client in clients:
            dropped = client.offer(data)
            if dropped:
                with self._lock:
                    self._dropped_bytes += dropped
        if not self._ready.is_set():
            self._ready.set()

    @property
    def ready(self) -> bool:
        return self._ready.is_set()

    def wait_ready(self, timeout: float) -> bool:
        return self._ready.wait(timeout)

    def stats(self) -> dict:
        with self._lock:
            return {
                "packets": self._packets,
                "bytes": self._bytes,
                "droppedBytes": self._dropped_bytes,
                "clients": len(self._clients),
                "ptsUs": self._last_pts_us,
            }

    # ---------- HTTP 输出 ----------

    def serve_client(self, handler: http.server.BaseHTTPRequestHandler) -> None:
        """发送 16 字节头后持续写 PCM，直到客户端断开或会话关闭。"""
        client = _AudioClient()
        rejected: str | None = None
        with self._lock:
            if self._closed:
                rejected = "audio is not available"
            elif len(self._clients) >= AUDIO_MAX_CLIENTS:
                self._log_client("rejected reason=busy clients=%d" % len(self._clients))
                rejected = "too many audio clients"
            else:
                self._clients.add(client)
                client_count = len(self._clients)
        if rejected is not None:
            # 503 在锁外发送：客户端假死时不能连 publish 一起卡住；连接已断时
            # send_error 自身可能抛 BrokenPipe/ConnectionReset，不能再冒到 socketserver。
            try:
                handler.send_error(503, rejected)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            return
        self._log_client("client connected clients=%d" % client_count)
        started = threading.Event()
        try:
            # 音频包只有几百字节；不关 Nagle 会被延迟 ACK 聚成 100–300 ms 的批次，
            # 表现为声音明显晚于画面。视频通道早已同样处理。
            connection = getattr(handler, "connection", None)
            if connection is not None:
                try:
                    connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    connection.settimeout(AUDIO_CLIENT_WRITE_TIMEOUT_SECONDS)
                except (OSError, AttributeError):
                    pass
            header = AUDIO_HEADER.pack(
                AUDIO_MAGIC, AUDIO_VERSION, AUDIO_FORMAT_S16LE,
                AUDIO_SAMPLE_RATE, AUDIO_CHANNELS,
            )
            handler.send_response(200)
            handler.send_header("Content-Type", "application/octet-stream")
            handler.send_header("Cache-Control", "no-store")
            handler.send_header("X-PMD-Audio", "pcm_s16le")
            # 开发模式页面来自 http://localhost:5173，与回环音频端口不同源；
            # 安装版是 file:// 同样按跨源处理。不放行则 dev 下音频被静默拦截。
            handler.send_header("Access-Control-Allow-Origin", "*")
            handler.send_header("Connection", "close")
            handler.end_headers()
            handler.wfile.write(header)
            handler.wfile.flush()
            started.set()
            sent = 0
            while not self._closed:
                chunk = client.get(0.2)
                if chunk is None:
                    break
                if not chunk:
                    continue
                handler.wfile.write(chunk)
                handler.wfile.flush()
                sent += len(chunk)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            with self._lock:
                self._clients.discard(client)
                remaining = len(self._clients)
            self._log_client("client closed clients=%d sentBytes=%d" % (remaining, sent if started.is_set() else 0))

    def close(self) -> None:
        with self._lock:
            self._closed = True
            clients = tuple(self._clients)
        for client in clients:
            client.close()

    # ---------- 日志 ----------

    def _log_client(self, message: str) -> None:
        if self._log is not None:
            self._log("audio " + message)


class _AudioClient:
    """单个播放客户端的有界缓冲；溢出时丢掉最旧的整块 PCM。"""

    def __init__(self) -> None:
        self._chunks: deque[bytes] = deque()
        self._bytes = 0
        self._condition = threading.Condition()
        self._closed = False

    def offer(self, data: bytes) -> int:
        """把数据放进队列；返回为腾空间丢掉的字节数。"""
        dropped = 0
        with self._condition:
            if self._closed:
                return 0
            self._chunks.append(data)
            self._bytes += len(data)
            # 至少保留最新一块，避免一次超大写入把队列清空成静音。
            while self._bytes > AUDIO_CLIENT_BUFFER_BYTES and len(self._chunks) > 1:
                chunk = self._chunks.popleft()
                self._bytes -= len(chunk)
                dropped += len(chunk)
            self._condition.notify()
        return dropped

    def get(self, timeout: float) -> bytes | None:
        with self._condition:
            if not self._chunks and not self._closed:
                self._condition.wait(timeout)
            if self._closed and not self._chunks:
                return None
            if not self._chunks:
                return b""
            chunk = self._chunks.popleft()
            self._bytes -= len(chunk)
            return chunk

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._condition.notify_all()


def audio_header_bytes() -> bytes:
    """给测试/文档用的固定头。"""
    return AUDIO_HEADER.pack(
        AUDIO_MAGIC, AUDIO_VERSION, AUDIO_FORMAT_S16LE, AUDIO_SAMPLE_RATE, AUDIO_CHANNELS
    )
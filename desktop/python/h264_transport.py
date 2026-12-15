"""Shared bounded H.264 transport for real Android / iPhone capture sources."""
from __future__ import annotations

import http.server
import queue
import re
import socket
import struct
import time
import threading
from collections import deque
from pathlib import Path

from mirror import MirrorError, MirrorSession
from mirror_recorder import Mp4StreamRecorder

CONFIG_FLAG = 1 << 63
KEY_FLAG = 1 << 62
PTS_MASK = KEY_FLAG - 1
STREAM_MAGIC_H264 = 0x68323634
STREAM_MAGIC_HEVC = 0x68657663
MAX_PACKET_BYTES = 8 * 1024 * 1024
MAX_GOP_BYTES = 12 * 1024 * 1024
MAX_GOP_PACKETS = 120
CLIENT_PACKETS = 8


def annexb_nals(data: bytes) -> list[bytes]:
    return [part for part in re.split(b"\x00\x00\x00?\x01", data) if part]


class _Bits:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def read(self, count: int = 1) -> int:
        value = 0
        for _ in range(count):
            if self.pos >= len(self.data) * 8:
                raise ValueError("truncated SPS")
            value = (value << 1) | ((self.data[self.pos // 8] >> (7 - self.pos % 8)) & 1)
            self.pos += 1
        return value

    def ue(self) -> int:
        zeros = 0
        while self.read() == 0:
            zeros += 1
            if zeros > 31:
                raise ValueError("invalid SPS")
        return (1 << zeros) - 1 + self.read(zeros)

    def se(self) -> int:
        value = self.ue()
        return (value + 1) // 2 if value & 1 else -(value // 2)


def h264_dimensions(config: bytes) -> tuple[int, int] | None:
    """Read SPS dimensions, including crop and rotation-triggered reconfiguration."""
    for nal in annexb_nals(config):
        if nal[0] & 31 != 7:
            continue
        try:
            rbsp = nal[1:].replace(b"\x00\x00\x03", b"\x00\x00")
            bits = _Bits(rbsp)
            profile = bits.read(8)
            bits.read(16)
            bits.ue()
            chroma = 1
            if profile in {100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135}:
                chroma = bits.ue()
                if chroma == 3 and bits.read():
                    chroma = 0
                bits.ue()
                bits.ue()
                bits.read()
                if bits.read():
                    for index in range(8 if chroma != 3 else 12):
                        if bits.read():
                            last = next_scale = 8
                            for _ in range(16 if index < 6 else 64):
                                if next_scale:
                                    next_scale = (last + bits.se() + 256) % 256
                                last = next_scale or last
            bits.ue()
            order = bits.ue()
            if order == 0:
                bits.ue()
            elif order == 1:
                bits.read()
                bits.se()
                bits.se()
                for _ in range(min(bits.ue(), 256)):
                    bits.se()
            bits.ue()
            bits.read()
            width = (bits.ue() + 1) * 16
            height_units = bits.ue() + 1
            frame_only = bits.read()
            height = height_units * 16 * (2 - frame_only)
            if not frame_only:
                bits.read()
            bits.read()
            if bits.read():
                left, right, top, bottom = (bits.ue() for _ in range(4))
                crop_x = 2 if chroma in {1, 2} else 1
                crop_y = (2 if chroma == 1 else 1) * (2 - frame_only)
                width -= (left + right) * crop_x
                height -= (top + bottom) * crop_y
            if 0 < width <= 16384 and 0 < height <= 16384:
                return width, height
        except (ValueError, IndexError):
            return None
    return None


def hevc_dimensions(config: bytes) -> tuple[int, int] | None:
    """Read HEVC SPS luma dimensions including conformance window crop (ITU-T H.265 §7.3.2.2.1)."""
    for nal in annexb_nals(config):
        if len(nal) < 3 or ((nal[0] >> 1) & 0x3F) != 33:
            continue
        try:
            rbsp = nal[2:].replace(b"\x00\x00\x03", b"\x00\x00")
            bits = _Bits(rbsp)
            bits.read(4)  # sps_video_parameter_set_id
            max_sub = bits.read(3)  # sps_max_sub_layers_minus1
            bits.read(1)  # sps_temporal_id_nesting_flag
            # general profile_tier_level (12 bytes = 96 bits)
            for _ in range(3):
                bits.read(32)
            sub_profile = [bits.read(1) for _ in range(max_sub)]
            sub_level = [bits.read(1) for _ in range(max_sub)]
            if max_sub > 0:
                for _ in range(max_sub, 8):
                    bits.read(2)
            for index in range(max_sub):
                if sub_profile[index]:
                    bits.read(32)
                    bits.read(32)
                    bits.read(24)
                if sub_level[index]:
                    bits.read(8)
            bits.ue()  # sps_seq_parameter_set_id
            chroma = bits.ue()  # chroma_format_idc
            separate_plane = bits.read(1) if chroma == 3 else 0
            width = bits.ue()
            height = bits.ue()
            if bits.read(1):  # conformance_window_flag
                left, right, top, bottom = (bits.ue() for _ in range(4))
                eff_chroma = 0 if separate_plane else chroma
                sub_w = 2 if eff_chroma in {1, 2} else 1
                sub_h = 2 if eff_chroma == 1 else 1
                width -= (left + right) * sub_w
                height -= (top + bottom) * sub_h
            if 0 < width <= 16384 and 0 < height <= 16384:
                return width, height
        except (ValueError, IndexError):
            return None
    return None


class _Client:
    def __init__(self) -> None:
        self._packets: deque[bytes] = deque()
        self._bytes = 0
        self._condition = threading.Condition()
        self.waiting_key = False

    def offer(self, packet: bytes, key: bool) -> None:
        with self._condition:
            if self.waiting_key and not key:
                return
            if len(self._packets) >= CLIENT_PACKETS or self._bytes + len(packet) > MAX_GOP_BYTES:
                self._packets.clear()
                self._bytes = 0
                self.waiting_key = True
                if not key:
                    return
            self.waiting_key = False
            self._packets.append(packet)
            self._bytes += len(packet)
            self._condition.notify()

    def reset(self) -> None:
        with self._condition:
            self._packets.clear()
            self._bytes = 0
            self.waiting_key = True

    def get(self, timeout: float) -> bytes:
        with self._condition:
            if not self._packets:
                self._condition.wait(timeout)
            if not self._packets:
                raise queue.Empty
            packet = self._packets.popleft()
            self._bytes -= len(packet)
            return packet


class H264StreamSession(MirrorSession):
    _stream_magic = STREAM_MAGIC_H264
    _codec_label = "h264"

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self._video_clients: set[_Client] = set()
        self._config = b""
        self._gop: deque[bytes] = deque()
        self._gop_bytes = 0
        self._frame_times: deque[float] = deque(maxlen=240)
        self._encoded_bytes = 0
        self._metrics_at = time.monotonic()
        self._metrics_frames = 0
        self._metrics_bytes = 0

    def _geometry_changed(self) -> None:
        pass

    def _publish_packet(self, flags: int, data: bytes) -> None:
        if flags & CONFIG_FLAG:
            changed = False
            with self._lock:
                self._config = data
                dimensions = (
                    hevc_dimensions(data)
                    if self._stream_magic == STREAM_MAGIC_HEVC
                    else h264_dimensions(data)
                )
                if dimensions is None:
                    dimensions = h264_dimensions(data) or hevc_dimensions(data)
                if dimensions:
                    changed = dimensions != (self._width, self._height)
                    self._width, self._height = dimensions
                self._gop.clear()
                self._gop_bytes = 0
                for client in self._video_clients:
                    client.reset()
            if changed:
                self._geometry_changed()
            self._notify_recorder_config(data, self._width, self._height)
            return
        key = bool(flags & KEY_FLAG)
        metrics = None
        now_monotonic = time.monotonic()
        with self._lock:
            if key:
                data = self._config + data
                self._gop.clear()
                self._gop_bytes = 0
            if len(data) > MAX_PACKET_BYTES:
                raise MirrorError("视频帧超出大小限制。")
            packet = struct.pack(">QI", flags, len(data)) + data
            if (key or self._gop) and self._gop_bytes + len(packet) <= MAX_GOP_BYTES and len(self._gop) < MAX_GOP_PACKETS:
                self._gop.append(packet)
                self._gop_bytes += len(packet)
            else:
                self._gop.clear()
                self._gop_bytes = 0
            self._frames += 1
            self._encoded_bytes += len(data)
            self._frame_times.append(now_monotonic)
            elapsed = now_monotonic - self._metrics_at
            if elapsed >= 10.0:
                metrics = "video %s sourceFps=%.1f mbps=%.2f frames=%d clients=%d" % (
                    self._codec_label,
                    (self._frames - self._metrics_frames) / elapsed,
                    (self._encoded_bytes - self._metrics_bytes) * 8 / elapsed / 1_000_000,
                    self._frames, len(self._video_clients),
                )
                self._metrics_at = now_monotonic
                self._metrics_frames = self._frames
                self._metrics_bytes = self._encoded_bytes
            for client in self._video_clients:
                client.offer(packet, key)
        self._offer_recorder_packet(flags, data, now_monotonic)
        if key:
            self._first_frame.set()
        if metrics:
            self._log(metrics)

    def status(self) -> dict:
        result = super().status()
        now = time.monotonic()
        with self._lock:
            times = [value for value in self._frame_times if value >= now - 2.0]
            # Windows monotonic ticks can be coarse; two frames may share a timestamp.
            # Avoid ZeroDivisionError while keeping the true 0 fps for a single frame.
            span = times[-1] - times[0] if len(times) > 1 else 0.0
            fps = (len(times) - 1) / span if span > 0 and now - times[-1] < 0.5 else 0.0
            result.update(transport="h264", sourceFps=round(fps, 1), encodedBytes=self._encoded_bytes)
        return result

    def serve_client(self, handler: http.server.BaseHTTPRequestHandler) -> None:
        client = _Client()
        with self._lock:
            if len(self._video_clients) >= 4 or self._error or self._stop.is_set():
                reason = "busy" if len(self._video_clients) >= 4 else "unavailable"
                # 只记原因与数量：客户端地址、设备 ID 都不进日志。
                self._log("client rejected reason=%s clients=%d transport=%s" % (reason, len(self._video_clients), self._codec_label))
                handler.send_error(503, "video unavailable")
                return
            initial = list(self._gop)
            client.waiting_key = not bool(initial)
            self._video_clients.add(client)
            clients = len(self._video_clients)
            header = struct.pack(">III", self._stream_magic, self._width or 0, self._height or 0)
        self._log("client joined clients=%d transport=%s" % (clients, self._codec_label))
        started_at = time.perf_counter()
        sent = 0
        try:
            # Small P-frames must not wait for TCP's Nagle/delayed-ACK cycle.
            # On loopback that can batch several 60fps frames and inflate latency
            # without consuming bandwidth. Keep source resolution/bitrate intact.
            handler.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            handler.connection.settimeout(2.0)
            handler.send_response(200)
            handler.send_header("Content-Type", "application/octet-stream")
            handler.send_header("Access-Control-Allow-Origin", "*")
            handler.send_header("Cache-Control", "no-store")
            handler.send_header("X-Content-Type-Options", "nosniff")
            handler.send_header("Connection", "close")
            handler.end_headers()
            handler.wfile.write(header)
            for packet in initial:
                handler.wfile.write(packet)
                self._sent_frames += 1
                sent += 1
            handler.wfile.flush()
            while not self._stop.is_set() and not self._error:
                try:
                    packet = client.get(timeout=0.5)
                except queue.Empty:
                    continue
                if packet is None:
                    break
                handler.wfile.write(packet)
                handler.wfile.flush()
                self._sent_frames += 1
                sent += 1
        except (OSError, ValueError):
            pass
        finally:
            with self._lock:
                self._video_clients.discard(client)
                remaining = len(self._video_clients)
            self._log(
                "client left clients=%d frames=%d totalMs=%.0f transport=%s"
                % (remaining, sent, (time.perf_counter() - started_at) * 1000.0, self._codec_label)
            )

    def restart_capture(self) -> bool:
        # MediaCodec's display listener restarts on rotation itself, preserving
        # timestamps and the HTTP connection. A manual screenrecord restart here
        # would unnecessarily disconnect this stream.
        return self.active

    def start_recording(self, recording_id: str, target_path: Path) -> dict:
        with self._record_lock:
            if not self.active:
                raise MirrorError("投屏尚未启动，无法开始录屏。")
            if self._recorder is not None and self._recorder.active:
                raise MirrorError("当前已在录屏中。")
            self._discard_completed_recording_locked()
            with self._lock:
                config = self._config
                gop = list(self._gop)
                width = self._width
                height = self._height
            codec = "hevc" if self._stream_magic == STREAM_MAGIC_HEVC else "h264"
            dim_parser = hevc_dimensions if codec == "hevc" else h264_dimensions
            recorder = Mp4StreamRecorder(
                recording_id=recording_id,
                target_path=target_path,
                codec=codec,
                config=config,
                initial_gop=gop,
                width=width,
                height=height,
                dimensions_parser=dim_parser,
                on_auto_stop=self._handle_recorder_auto_stop,
            )
            self._recorder = recorder
            self._log("record start codec=%s seedPackets=%d size=%sx%s" % (codec, len(gop), width, height))
            return recorder.status()

    def _notify_recorder_config(self, config: bytes, width: int | None, height: int | None) -> None:
        with self._record_lock:
            recorder = self._recorder
        if isinstance(recorder, Mp4StreamRecorder):
            recorder.on_config(config, width, height)

    def _offer_recorder_packet(self, flags: int, data: bytes, now_monotonic: float) -> None:
        with self._record_lock:
            recorder = self._recorder
        if isinstance(recorder, Mp4StreamRecorder):
            recorder.offer(flags, data, now_monotonic)

    def stop(self, reason: str = "") -> None:
        super().stop(reason)
        with self._lock:
            self._video_clients.clear()
            self._gop.clear()
            self._gop_bytes = 0

# SPDX-License-Identifier: GPL-3.0-or-later
"""Selected-device CoreDevice video / HID / plain-text clipboard worker. No HTTP server."""
from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager, suppress
import json
import logging
import math
import os
from pathlib import Path
import re
import signal
import socket
import struct
import sys
import threading
import time
import uuid

from packaging.version import Version
from pymobiledevice3.exceptions import (
    ChannelClosedError,
    ConnectionFailedError,
    ConnectionTerminatedError,
    NoDeviceConnectedError,
    NotConnectedError,
    NotPairedError,
    PairingDialogResponsePendingError,
)
from pymobiledevice3.remote.core_device.device_info import DeviceInfoService
from pymobiledevice3.remote.core_device.display_service import DisplayService, is_media_in_use_error
from pymobiledevice3.remote.core_device.hid_service import (
    HID_BUTTON_STATE_DOWN, HID_BUTTON_STATE_UP, IndigoHIDService,
    TOUCHSCREEN_STATE_CONTACT, TOUCHSCREEN_STATE_RELEASE, UniversalHIDServiceService,
)
from pymobiledevice3.remote.core_device.orientation_service import OrientationService
from pymobiledevice3.remote.core_device.pasteboard_service import (
    PasteboardService, POLICY_ALL_PROMISED, POLICY_PROMISE_SECONDARY, snapshot_text, text_item,
)
from pymobiledevice3.remote.core_device.screen_capture_service import ScreenCaptureService
from pymobiledevice3.services.power_assertion import PowerAssertionService

import native_scroll
from policy import (
    MAX_LINE_BYTES, _is_key_nal, choose_display, depacketize_hevc,
    hevc_codec_string_from_sps, number, owned_stream_tokens,
    pure_text_primary, text_value, touchscreen_id,
)

KEYBOARD_KEYS = {"enter": (0x28,), "delete": (0x2A,), "copy": (0xE3, 0x06), "select_all": (0xE3, 0x04)}
BUTTONS = {"home": 0x40, "power": 0x30, "volume_up": 0xE9, "volume_down": 0xEA}
SERVICES = (DisplayService.SERVICE_NAME, UniversalHIDServiceService.SERVICE_NAME)
MIN_TOUCH_INTERVAL = 1 / 60
MAX_TOUCH_STEP = 0.12
TRACKPAD_TOUCH_MARGIN = 0.08
NATIVE_SCROLL_FRAME_GAP_SECONDS = 0.02
MCP_PNG_LIMIT = 20 * 1024 * 1024
MCP_DISPLAY_CHECK_INTERVAL = 0.2
CONFIG_FLAG = 1 << 63
KEY_FLAG = 1 << 62
# 音频标记必须与 desktop/python/ios_coredevice_video.py 的 AUDIO_FLAG 一致；
# 低 61 位仍放 PTS 微秒，不能与 CONFIG/KEY 冲突。
AUDIO_FLAG = 1 << 61
AUDIO_ERROR_FLAG = 1 << 60
AUDIO_CONFIG_FLAG = 1 << 59
# PTS 只用低 59 位；错误/配置标记不能落进音频 PTS。
AUDIO_PTS_MASK = AUDIO_CONFIG_FLAG - 1
RETIRE_EXCEPTIONS = (
    TimeoutError,
    OSError,
    ConnectionError,
    EOFError,
    ConnectionTerminatedError,
    ChannelClosedError,
    NotConnectedError,
    NoDeviceConnectedError,
    ConnectionFailedError,
)
PTS_MASK = KEY_FLAG - 1
AUDIO_RTP_PAYLOAD_TYPE = 101
AUDIO_RTCP_INTERVAL_SECONDS = 1.0
MAX_AU_BYTES = 8 * 1024 * 1024
SAFE_LOG_RE = re.compile(r"^[A-Za-z0-9_.:=,/+ -]{1,240}$")
_WRITE_STDOUT_LOCK = threading.Lock()


def _screenshot_open_flags() -> int:
    """Windows 没有 O_NOFOLLOW；缺失时按 0 处理，POSIX 仍禁止跟随符号链接。"""
    return os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)


@asynccontextmanager
async def _mcp_remote_service(service, timeout):
    # RemoteService.__aexit__ 不会在 __aenter__ 超时时执行；连接开始前安排有界清理。
    try:
        async with asyncio.timeout(timeout):
            await service.connect()
            yield service
    finally:
        with suppress(Exception):
            async with asyncio.timeout(0.25):
                await service.close()


def error_code(exc: BaseException) -> str:
    if is_media_in_use_error(exc):
        return "camera_or_mic_in_use"
    if isinstance(exc, (NotPairedError, PairingDialogResponsePendingError)):
        return "not_paired"
    return str(exc) if isinstance(exc, (ValueError, RuntimeError)) and re.fullmatch(r"[a-z_]{1,80}", str(exc)) else type(exc).__name__


def emit(value: dict) -> None:
    raw = (json.dumps(value, ensure_ascii=False) + "\n").encode("utf-8")
    if len(raw) > MAX_LINE_BYTES:
        raise ValueError("text_too_large")
    with _WRITE_STDOUT_LOCK:
        sys.stdout.buffer.write(raw)
        sys.stdout.buffer.flush()


def emit_log(msg: str) -> None:
    """Strictly ASCII metric/stage whitelist: never emits serials, names or clipboard text."""
    text = " ".join(str(msg or "").split())[:240]
    if SAFE_LOG_RE.fullmatch(text):
        with suppress(Exception):
            emit({"event": "log", "msg": text})


def _safe_token(value: object, fallback: str = "unknown") -> str:
    raw = str(value or "").strip()
    return raw if re.fullmatch(r"[A-Za-z0-9_.:+-]{1,48}", raw) else fallback


def parse_audio_rtp(data: bytes) -> tuple[bytes, int, int] | None:
    """Strip one RTP v2 header and return (AAC-ELD AU, seq, timestamp).

    The iPhone CoreDevice audio stream uses PT=101 (AAC-ELD). RTCP packets
    (PT 64-95) are ignored; CSRC list and header extension are skipped. The
    remaining payload is one AAC-ELD access unit (pymobiledevice3 does the
    same in screen_stream._audio_udp_recv). Returns None for anything that
    is not a complete audio packet.
    """
    if len(data) < 12 or (data[0] >> 6) != 2:
        return None
    pt = data[1] & 0x7F
    if 64 <= pt <= 95 or pt != AUDIO_RTP_PAYLOAD_TYPE:
        return None
    header_len = 12 + (data[0] & 0x0F) * 4
    if data[0] & 0x10:
        if header_len + 4 > len(data):
            return None
        extension_words = int.from_bytes(data[header_len + 2 : header_len + 4], "big")
        header_len += 4 + extension_words * 4
    if header_len >= len(data):
        return None
    payload = data[header_len:]
    if not payload:
        return None
    seq = int.from_bytes(data[2:4], "big")
    timestamp = int.from_bytes(data[4:8], "big")
    return payload, seq, timestamp


def infer_audio_samples(deltas: list[int]) -> int | None:
    """Infer AAC-ELD frame length from consecutive RTP timestamp deltas.

    The device advertises 512 in its ASC but has been observed sending 480
    sample frames.  A delta that is a clean multiple of only one candidate
    identifies it; a 7680-sample delta (a multiple of both) stays ambiguous.
    """
    hits: set[int] = set()
    for delta in deltas:
        if delta <= 0:
            continue
        if delta % 512 == 0 and delta % 480 != 0:
            hits.add(512)
        elif delta % 480 == 0 and delta % 512 != 0:
            hits.add(480)
    if len(hits) == 1:
        return hits.pop()
    return None


class VideoPacketSink:
    """Loopback binary writer feeding Annex-B HEVC packets to the parent MirrorSession."""

    def __init__(self, port: int, token: str, log_cb=emit_log) -> None:
        self._port = port
        self._token = token
        self._log = log_cb
        self._writer: asyncio.StreamWriter | None = None
        self._queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=24)
        # Audio has its own bounded queue: dropping a video frame must not
        # silently drop the whole 10 ms audio cadence (or vice versa).
        self._audio_queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=64)
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self.needs_key = True
        self.queue_drops = 0
        self.audio_drops = 0
        self.audio_packets = 0
        self.audio_bytes = 0
        self.audio_config_sent = 0
        self.closed = False

    async def open(self) -> None:
        if not (0 < self._port <= 65535) or not re.fullmatch(r"[0-9a-f]{32}", self._token):
            raise ValueError("invalid_input")
        _reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", self._port), 5.0)
        sock = writer.get_extra_info("socket")
        if sock is not None:
            with suppress(OSError):
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        writer.write(self._token.encode("ascii"))
        await asyncio.wait_for(writer.drain(), 5.0)
        self._writer = writer
        self._task = asyncio.create_task(self._pump())

    async def _pump(self) -> None:
        assert self._writer is not None
        try:
            while True:
                wrote = False
                # Audio first: 10 ms cadence, tiny packets. Video bursts can
                # wait one loop turn without hurting latency.
                while True:
                    try:
                        packet = self._audio_queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                    if packet is None:
                        return
                    self._writer.write(packet)
                    wrote = True
                while True:
                    try:
                        packet = self._queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                    if packet is None:
                        return
                    self._writer.write(packet)
                    wrote = True
                if wrote:
                    await self._writer.drain()
                    continue
                self._wake.clear()
                if not self._queue.empty() or not self._audio_queue.empty():
                    continue
                await self._wake.wait()
        except (OSError, asyncio.CancelledError):
            self.closed = True

    def send_config(self, config_annexb: bytes) -> None:
        if self.closed or not config_annexb or len(config_annexb) > MAX_AU_BYTES:
            return
        while not self._queue.empty():
            with suppress(asyncio.QueueEmpty):
                self._queue.get_nowait()
        self.needs_key = True
        packet = struct.pack(">QI", CONFIG_FLAG, len(config_annexb)) + config_annexb
        with suppress(asyncio.QueueFull):
            self._queue.put_nowait(packet)
        self._wake.set()

    def send_frame(self, pts_us: int, au_annexb: bytes, is_key: bool) -> bool:
        """Enqueue one Annex-B AU. Returns False on backpressure drop so caller requests IDR."""
        if self.closed or not au_annexb or len(au_annexb) > MAX_AU_BYTES:
            return True
        if self._queue.full():
            while not self._queue.empty():
                with suppress(asyncio.QueueEmpty):
                    self._queue.get_nowait()
            self.needs_key = True
            self.queue_drops += 1
            if not is_key:
                return False
        if self.needs_key and not is_key:
            return True
        self.needs_key = False
        flags = (pts_us & PTS_MASK) | (KEY_FLAG if is_key else 0)
        packet = struct.pack(">QI", flags, len(au_annexb)) + au_annexb
        with suppress(asyncio.QueueFull):
            self._queue.put_nowait(packet)
        self._wake.set()
        return True

    def send_audio(self, pts_us: int, au: bytes) -> bool:
        """Enqueue one AAC-ELD AU with AUDIO_FLAG; drop oldest audio on pressure."""
        if self.closed or not au or len(au) > MAX_AU_BYTES:
            return False
        flags = AUDIO_FLAG | (int(pts_us) & AUDIO_PTS_MASK)
        packet = struct.pack(">QI", flags, len(au)) + bytes(au)
        if self._audio_queue.full():
            with suppress(asyncio.QueueEmpty):
                self._audio_queue.get_nowait()
                self.audio_drops += 1
        with suppress(asyncio.QueueFull):
            self._audio_queue.put_nowait(packet)
            self.audio_packets += 1
            self.audio_bytes += len(au)
            self._wake.set()
            return True
        return False

    def send_audio_config(self, samples: int) -> bool:
        """Tell the parent which AAC-ELD frame length the RTP timestamps use."""
        if self.closed or samples not in (480, 512):
            return False
        payload = ("samples=%d" % samples).encode("ascii")
        packet = struct.pack(">QI", AUDIO_CONFIG_FLAG, len(payload)) + payload
        if self._audio_queue.full():
            with suppress(asyncio.QueueEmpty):
                self._audio_queue.get_nowait()
                self.audio_drops += 1
        with suppress(asyncio.QueueFull):
            self._audio_queue.put_nowait(packet)
            self.audio_config_sent += 1
            self._wake.set()
            return True
        return False

    def send_audio_error(self, reason: str) -> None:
        """Tell the parent session why audio stopped without touching video."""
        if self.closed:
            return
        text = _safe_token(reason, "unknown")
        payload = text.encode("ascii", "replace")[:96]
        packet = struct.pack(">QI", AUDIO_ERROR_FLAG, len(payload)) + payload
        if self._audio_queue.full():
            with suppress(asyncio.QueueEmpty):
                self._audio_queue.get_nowait()
        with suppress(asyncio.QueueFull):
            self._audio_queue.put_nowait(packet)
            self._wake.set()

    async def close(self) -> None:
        self.closed = True
        if self._task is not None:
            with suppress(asyncio.QueueFull):
                self._queue.put_nowait(None)
            with suppress(asyncio.QueueFull):
                self._audio_queue.put_nowait(None)
            self._wake.set()
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        if self._writer is not None:
            with suppress(Exception):
                self._writer.close()
                await asyncio.wait_for(self._writer.wait_closed(), 1.0)
            self._writer = None


class BoundedPasteboard(PasteboardService):
    """Pin-specific receive guard, scoped to this service, before XPC decoding.

    Metadata-first reads never resolve rich secondary data; the byte cap also
    protects against an unexpectedly huge primary text or malformed peer.
    """
    async def connect(self):
        connection = self.rsd.start_remote_service(self.service_name)
        self._service = connection
        read_exact = connection._recvall
        next_data = connection._receive_next_data_frame

        async def bounded_exact(size):
            if size > 256 * 1024:
                raise ValueError("text_too_large")
            return await read_exact(size)

        async def bounded_frame():
            frame = await next_data()
            if len(connection._previous_frame_data) + len(frame.data) > 256 * 1024:
                raise ValueError("text_too_large")
            return frame

        connection._recvall = bounded_exact
        connection._receive_next_data_frame = bounded_frame
        await connection.connect()


class KernelReceiver:
    def __init__(self):
        self.sock = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
        self.sock.setblocking(False)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
        self.sock.bind(("::", 0))
        self.port = self.sock.getsockname()[1]

    async def recv(self):
        return await asyncio.get_running_loop().sock_recv(self.sock, 65535)

    async def sendto(self, data, ip, port):
        await asyncio.get_running_loop().sock_sendto(self.sock, data, (ip, port, 0, 0))

    def close(self):
        self.sock.close()


class AuxiliaryMedia:
    """DisplayService RTP receiver: discard RTP in control-only mode, or depacketize HEVC in --video mode.

    Some DDIs omit numeric stop tokens. In that case close only our sockets;
    the device reclaims this session at its negotiated RTCP timeout. Never
    guess a token from SSRC/UDP ports or touch someone else's video session.
    """
    def __init__(self, rsd, display_id, *, video_sink: VideoPacketSink | None = None,
                 audio_enabled: bool = False, log_cb=emit_log):
        self.rsd, self.display_id = rsd, display_id
        self.video_sink = video_sink
        self.audio_enabled = bool(audio_enabled)
        self.log = log_cb
        self.session_id = uuid.uuid4()
        self.svc = DisplayService(rsd)
        self.receiver = None
        self.tasks = []
        self.tokens = []
        self.first_packet = asyncio.Event()
        self.first_keyframe = asyncio.Event()
        self.last_packet = time.monotonic()
        self.started_at = time.monotonic()
        self.highest_seq = 0
        self.last_seq = None
        self.seq_cycles = 0
        self.cfg = {}
        self.last_probe = time.monotonic()
        self.rtp_packets_received = 0
        self.rtp_last_ts = 0
        self.rtp_cur_frame_pkts = 0
        self.rtp_last_frame_pkts = 0
        self.last_pli_at = 0.0
        self.total_plis = 0
        self.total_aus = 0
        self.total_keys = 0
        self.audio_svc = None
        self.audio_receiver = None
        self.audio_task = None
        self.audio_drain_task = None
        self.audio_feedback_task = None
        self.audio_cfg = {}
        self.audio_rtcp_dest = None
        self.audio_error = ""
        self.audio_rtcp_sent = 0
        self.audio_au_count = 0
        self.audio_rtp_packets = 0
        self.audio_last_seq = None
        self.audio_seq_cycles = 0
        self.audio_highest_seq = 0
        self.audio_ts_prev = None
        self.audio_pts_us = 0
        self.audio_samples_per_frame = None
        self.audio_pending: list[tuple[int, bytes]] = []
        self.audio_window_started = 0.0
        self.audio_window_pkts = 0
        self.audio_window_aus = 0

    async def open(self):
        self.started_at = time.monotonic()
        await self.svc.connect()
        existing = await self.svc.get_media_stream_server_status()
        if existing.get("sessions"):
            # Starting a competing stream can make some DDIs replace a capture.
            # Refuse known existing sessions instead of disturbing Xcode/others.
            raise ValueError("media_session_in_use")
        from pymobiledevice3.remote import userspace_tunnel
        if userspace_tunnel.USERSPACE_ACTIVE:
            self.receiver = userspace_tunnel.UserspaceUdp()
            ip = self.receiver.local_ip
            tunnel_kind = "userspace"
        else:
            self.receiver = KernelReceiver()
            ip = self.svc.service.local_address[0]
            tunnel_kind = "native"
        self.tasks.append(asyncio.create_task(self.drain()))
        answer = await self.svc.start_video_stream(
            receiver_ip=ip, receiver_port=self.receiver.port,
            sender_ip=self.rsd.service.address[0], display_id=self.display_id,
            client_session_id=self.session_id,
        )
        connection = answer.get("connection", {})
        echoed = connection.get("options", {}).get("avcMediaStreamOptionClientSessionID", {}).get("uuid")
        if str(echoed).lower() != str(self.session_id):
            raise ValueError("stream_owner_unconfirmed")
        self.cfg = connection.get("streamConfig", {})
        if not all(isinstance(self.cfg.get(k), int) and self.cfg[k] > 0 for k in ("SourcePort", "RemoteSSRC", "LocalSSRC")):
            raise ValueError("stream_owner_unconfirmed")
        self.tokens = owned_stream_tokens(await self.svc.get_media_stream_server_status(), self.session_id)
        self.tasks.append(asyncio.create_task(self.feedback()))
        if self.video_sink is not None:
            self.tasks.append(asyncio.create_task(self.rctl_feedback()))
            # Audio is optional and negotiated in the background so a slow or
            # failing audio session can never delay the first video frame.
            # The user preference is carried in --audio; without it the worker
            # must not start an audio stream on the device at all.
            if self.audio_enabled:
                self.audio_task = asyncio.create_task(self._open_audio())
        await asyncio.wait_for(self.first_packet.wait(), 6 if self.video_sink is not None else 5)
        pkt_ms = int(round((time.monotonic() - self.started_at) * 1000))
        self.log(
            f"stream opened mode={'video' if self.video_sink is not None else 'aux'} "
            f"tunnel={tunnel_kind} display={int(self.display_id)} tokens={len(self.tokens)} firstPktMs={pkt_ms}"
        )
        if self.video_sink is None:
            await asyncio.sleep(0.3)

    def _build_rtcp_pli(self) -> bytes:
        own, peer = int(self.cfg["RemoteSSRC"]) & 0xFFFFFFFF, int(self.cfg["LocalSSRC"]) & 0xFFFFFFFF
        return struct.pack("!BBHII", 0x81, 0xCE, 2, own, peer)

    def _build_rctl_packet(self) -> bytes:
        own = int(self.cfg["RemoteSSRC"]) & 0xFFFFFFFF
        ts = self.rtp_last_ts & 0xFFFFFFFF
        w2 = ((ts >> 8) & 0xFFFF) << 16
        w3 = self.rtp_last_frame_pkts & 0xFFFFFFFF
        arrival_ms = (ts // 24) & 0xFFFF
        w4 = (arrival_ms << 16) | 0
        w5 = ((self.rtp_packets_received & 0xFFFF) << 16) | 0xEA61
        return struct.pack("!BBHI4sIIIII", 0x80, 0xCC, 7, own, b"RCTL", 0x85000004, w2, w3, w4, w5)

    def _build_rctl_receipt(self) -> bytes:
        own = int(self.cfg["RemoteSSRC"]) & 0xFFFFFFFF
        return struct.pack("!BBHIII", 0x80, 0xCC, 3, own, 5, self.rtp_last_ts & 0xFFFFFFFF)

    async def _request_pli(self, reason: str) -> None:
        now = time.monotonic()
        if now - self.last_pli_at < 0.25 or not self.cfg:
            return
        self.last_pli_at = now
        self.total_plis += 1
        with suppress(OSError):
            await self.receiver.sendto(self._build_rtcp_pli(), self.rsd.service.address[0], int(self.cfg["SourcePort"]))
            self.log(f"video pli reason={_safe_token(reason)} count={self.total_plis}")

    async def drain(self):
        if self.video_sink is None:
            while True:
                data = await self.receiver.recv()
                if len(data) < 12 or data[0] >> 6 != 2 or 192 <= data[1] <= 223:
                    continue
                seq = struct.unpack_from("!H", data, 2)[0]
                if self.last_seq is not None and seq < self.last_seq and self.last_seq - seq > 32768:
                    self.seq_cycles += 65536
                # A delayed packet from the previous cycle must not advance the RR.
                if self.last_seq is None or (seq - self.last_seq) % 65536 < 32768:
                    self.last_seq = seq
                    self.highest_seq = self.seq_cycles + seq
                self.rtp_packets_received += 1
                self.last_packet = time.monotonic()
                self.first_packet.set()

        await self._drain_video()

    async def _drain_video(self) -> None:
        assert self.video_sink is not None
        fu_buffer = bytearray()
        nals: list[bytes] = []
        current_au: list[bytes] = []
        au_is_key = False
        au_corrupt = False
        vps_nal: bytes | None = None
        sps_nal: bytes | None = None
        pps_nal: bytes | None = None
        last_config = b""
        codec_str = "unknown"
        base_rtp_ts: int | None = None
        rtp_ts_cycles = 0
        prev_rtp_ts: int | None = None
        last_pts_us = 0

        window_started = time.monotonic()
        win_pkts = 0
        win_aus = 0
        win_keys = 0
        win_gaps = 0
        win_reorders = 0
        win_corrupt = 0

        while True:
            data = await self.receiver.recv()
            if len(data) < 12 or (data[0] >> 6) != 2:
                continue
            pt = data[1] & 0x7F
            if 64 <= pt <= 95 or 192 <= data[1] <= 223:
                continue
            marker = (data[1] >> 7) & 1
            cc = data[0] & 0x0F
            header_len = 12 + cc * 4
            if data[0] & 0x10:
                if header_len + 4 > len(data):
                    continue
                ext_len = int.from_bytes(data[header_len + 2 : header_len + 4], "big")
                header_len += 4 + ext_len * 4
            if header_len >= len(data):
                continue
            payload = data[header_len:]

            seq = struct.unpack_from("!H", data, 2)[0]
            rtp_ts = struct.unpack_from("!I", data, 4)[0]
            self.rtp_packets_received += 1
            self.rtp_last_ts = rtp_ts
            self.rtp_cur_frame_pkts += 1
            win_pkts += 1
            self.last_packet = time.monotonic()
            self.first_packet.set()

            if self.last_seq is not None and seq != ((self.last_seq + 1) & 0xFFFF):
                forward = ((seq - self.last_seq) & 0xFFFF) < 0x8000
                if forward:
                    win_gaps += 1
                else:
                    win_reorders += 1
                fu_buffer.clear()
                au_corrupt = True

            if self.last_seq is not None and seq < self.last_seq and self.last_seq - seq > 32768:
                self.seq_cycles += 65536
            if self.last_seq is None or (seq - self.last_seq) % 65536 < 32768:
                self.last_seq = seq
                self.highest_seq = self.seq_cycles + seq

            if marker:
                self.rtp_last_frame_pkts = self.rtp_cur_frame_pkts
                self.rtp_cur_frame_pkts = 0
                if self.cfg.get("SourcePort") and self.cfg.get("RemoteSSRC"):
                    with suppress(OSError):
                        await self.receiver.sendto(
                            self._build_rctl_receipt(),
                            self.rsd.service.address[0],
                            int(self.cfg["SourcePort"]),
                        )

            nals.clear()
            try:
                depacketize_hevc(payload, fu_buffer, nals)
            except IndexError:
                fu_buffer.clear()
                au_corrupt = True
                nals.clear()

            for nal in nals:
                if len(nal) < 2:
                    continue
                nt = (nal[0] >> 1) & 0x3F
                if nt == 32:
                    vps_nal = nal
                elif nt == 33:
                    sps_nal = nal
                elif nt == 34:
                    pps_nal = nal
                else:
                    if _is_key_nal(nt):
                        au_is_key = True
                    current_au.append(nal)

            if marker:
                if vps_nal and sps_nal and pps_nal:
                    next_config = b"\x00\x00\x00\x01" + vps_nal + b"\x00\x00\x00\x01" + sps_nal + b"\x00\x00\x00\x01" + pps_nal
                    if next_config != last_config:
                        last_config = next_config
                        with suppress(Exception):
                            codec_str = _safe_token(hevc_codec_string_from_sps(sps_nal))
                        self.video_sink.send_config(next_config)
                        self.log(f"video config codec={codec_str} bytes={len(next_config)}")

                if au_corrupt:
                    win_corrupt += 1
                    self.video_sink.needs_key = True
                    await self._request_pli("rtp_gap")
                elif current_au and last_config:
                    if base_rtp_ts is None:
                        base_rtp_ts = rtp_ts
                        prev_rtp_ts = rtp_ts
                    elif prev_rtp_ts is not None and rtp_ts < prev_rtp_ts and (prev_rtp_ts - rtp_ts) > 0x80000000:
                        rtp_ts_cycles += 1 << 32
                    prev_rtp_ts = rtp_ts
                    ticks = max(0, (rtp_ts_cycles + rtp_ts) - base_rtp_ts)
                    pts_us = (ticks * 1_000_000) // 24_000
                    if pts_us <= last_pts_us and self.total_aus > 0:
                        pts_us = last_pts_us + 1
                    last_pts_us = pts_us

                    au_bytes = b"".join(b"\x00\x00\x00\x01" + nal for nal in current_au)
                    ok = self.video_sink.send_frame(pts_us, au_bytes, au_is_key)
                    self.total_aus += 1
                    win_aus += 1
                    if au_is_key:
                        self.total_keys += 1
                        win_keys += 1
                        if not self.first_keyframe.is_set():
                            self.first_keyframe.set()
                            key_ms = int(round((time.monotonic() - self.started_at) * 1000))
                            self.log(f"video first_keyframe ms={key_ms} codec={codec_str} bytes={len(au_bytes)}")
                    if not ok:
                        await self._request_pli("sink_overflow")

                current_au.clear()
                au_is_key = False
                au_corrupt = False

            now = time.monotonic()
            if now - window_started >= 5.0:
                win_ms = int(round((now - window_started) * 1000))
                self.log(
                    f"video rtp windowMs={win_ms} pkts={win_pkts} aus={win_aus} keys={win_keys} "
                    f"gaps={win_gaps} reorders={win_reorders} droppedAus={win_corrupt} "
                    f"queueDrops={self.video_sink.queue_drops} plis={self.total_plis}"
                )
                window_started = now
                win_pkts = win_aus = win_keys = win_gaps = win_reorders = win_corrupt = 0

    def receiver_report(self):
        own, peer = int(self.cfg["RemoteSSRC"]), int(self.cfg["LocalSSRC"])
        rr = struct.pack("!BBHII4B4I", 0x81, 201, 7, own, peer, 0, 0, 0, 0,
                         self.highest_seq & 0xFFFFFFFF, 0, 0, 0)
        return rr + struct.pack("!BBHI4B", 0x81, 202, 2, own, 1, 0, 0, 0)

    async def feedback(self):
        while True:
            await asyncio.sleep(1)
            with suppress(OSError):
                await self.receiver.sendto(self.receiver_report(), self.rsd.service.address[0], int(self.cfg["SourcePort"]))

    async def rctl_feedback(self):
        while True:
            await asyncio.sleep(0.05)
            if self.rtp_packets_received == 0 or not self.cfg.get("SourcePort"):
                continue
            with suppress(OSError):
                await self.receiver.sendto(self._build_rctl_packet(), self.rsd.service.address[0], int(self.cfg["SourcePort"]))

    async def _open_audio(self) -> None:
        """Start DisplayService audio in the background; failure only loses sound."""
        svc = None
        receiver = None
        try:
            from pymobiledevice3.remote import userspace_tunnel

            svc = DisplayService(self.rsd)
            await svc.connect()
            if userspace_tunnel.USERSPACE_ACTIVE:
                receiver = userspace_tunnel.UserspaceUdp()
                receiver_ip = receiver.local_ip
                tunnel_kind = "userspace"
            else:
                receiver = KernelReceiver()
                # Match upstream open_media_receiver: advertise the audio
                # service connection's local address, not the video one.
                receiver_ip = svc.service.local_address[0]
                tunnel_kind = "native"
            answer = await asyncio.wait_for(
                svc.start_audio_stream(
                    receiver_ip=receiver_ip,
                    receiver_port=receiver.port,
                    sender_ip=self.rsd.service.address[0],
                    client_session_id=self.session_id,
                ),
                timeout=25,
            )
            connection = answer.get("connection", {})
            cfg = connection.get("streamConfig", {}) if isinstance(connection, dict) else {}
            echoed = (
                connection.get("options", {})
                .get("avcMediaStreamOptionClientSessionID", {})
                .get("uuid")
                if isinstance(connection, dict)
                else None
            )
            if echoed is not None and str(echoed).lower() != str(self.session_id).lower():
                raise ValueError("audio_session_unconfirmed")
            if not all(
                isinstance(cfg.get(key), int) and cfg.get(key) > 0
                for key in ("SourcePort", "RemoteSSRC", "LocalSSRC")
            ):
                raise ValueError("audio_config_unconfirmed")
            self.audio_svc = svc
            self.audio_receiver = receiver
            self.audio_cfg = cfg
            self.audio_rtcp_dest = (self.rsd.service.address[0], int(cfg["SourcePort"]))
            self.audio_drain_task = asyncio.create_task(self._audio_drain())
            self.audio_feedback_task = asyncio.create_task(self._audio_feedback())
            self.audio_window_started = time.monotonic()
            self.log(
                "audio stream started tunnel=%s pt=%s mode=%s"
                % (
                    tunnel_kind,
                    int(cfg.get("RxPayloadType", 0) or 0),
                    int(cfg.get("AudioStreamMode", 0) or 0),
                )
            )
            # Both streams share client_session_id; refresh the token list so a
            # later stop_media_stream can stop the audio stream too.
            with suppress(Exception):
                # Merge rather than replace: a status envelope that only lists
                # the new audio stream must not forget the video token.
                tokens = set(self.tokens)
                tokens.update(
                    owned_stream_tokens(
                        await svc.get_media_stream_server_status(), self.session_id
                    )
                )
                self.tokens = sorted(tokens)
        except asyncio.CancelledError:
            if receiver is not None:
                receiver.close()
            if svc is not None:
                with suppress(Exception):
                    await asyncio.wait_for(svc.close(), 0.5)
            raise
        except Exception as exc:
            if receiver is not None:
                receiver.close()
            self.audio_error = error_code(exc)
            self.log("audio unavailable reason=%s" % _safe_token(self.audio_error))
            if self.video_sink is not None:
                self.video_sink.send_audio_error(self.audio_error)
            if svc is not None:
                with suppress(Exception):
                    await asyncio.wait_for(svc.close(), 0.5)
            self.audio_svc = None
            self.audio_receiver = None

    async def _audio_drain(self) -> None:
        """Receive PT=101 RTP, infer frame length, normalize PTS and forward AUs."""
        receiver = self.audio_receiver
        if receiver is None:
            return
        try:
            while True:
                data = await receiver.recv()
                parsed = parse_audio_rtp(data)
                if parsed is None:
                    continue
                payload, seq, timestamp = parsed
                self.audio_rtp_packets += 1
                self.audio_window_pkts += 1
                if (
                    self.audio_last_seq is not None
                    and seq < self.audio_last_seq
                    and self.audio_last_seq - seq > 32768
                ):
                    self.audio_seq_cycles += 65536
                if self.audio_last_seq is None or (seq - self.audio_last_seq) % 65536 < 32768:
                    self.audio_last_seq = seq
                    self.audio_highest_seq = self.audio_seq_cycles + seq
                if self.audio_ts_prev is None:
                    self.audio_ts_prev = timestamp
                    pts_us = 0
                else:
                    delta = (
                        (timestamp - self.audio_ts_prev + 0x80000000) & 0xFFFFFFFF
                    ) - 0x80000000
                    if delta <= 0:
                        continue
                    self.audio_ts_prev = timestamp
                    self.audio_pts_us += (delta * 1_000_000) // 48000
                    pts_us = self.audio_pts_us
                self._forward_audio(pts_us, payload)
                now = time.monotonic()
                if now - self.audio_window_started >= 5.0:
                    self.log(
                        "audio rtp windowMs=%d pkts=%d aus=%d rr=%d"
                        % (
                            int(round((now - self.audio_window_started) * 1000)),
                            self.audio_window_pkts,
                            self.audio_window_aus,
                            self.audio_rtcp_sent,
                        )
                    )
                    self.audio_window_started = now
                    self.audio_window_pkts = 0
                    self.audio_window_aus = 0
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.audio_error = error_code(exc)
            self.log("audio stopped reason=%s" % _safe_token(self.audio_error))
            if self.video_sink is not None:
                self.video_sink.send_audio_error(self.audio_error)

    def _note_audio_au(self, payload: bytes) -> None:
        self.audio_au_count += 1
        self.audio_window_aus += 1
        if self.audio_au_count == 1:
            self.log("audio first au bytes=%d" % len(payload))

    def _forward_audio(self, pts_us: int, payload: bytes) -> None:
        """Buffer the first AUs until the RTP timestamp delta identifies 480/512."""
        sink = self.video_sink
        if sink is None:
            return
        if self.audio_samples_per_frame is not None:
            sink.send_audio(pts_us, payload)
            self._note_audio_au(payload)
            return
        self.audio_pending.append((pts_us, payload))
        if len(self.audio_pending) < 2:
            return
        deltas = [
            int(round((self.audio_pending[i + 1][0] - self.audio_pending[i][0]) * 48000 / 1_000_000))
            for i in range(len(self.audio_pending) - 1)
        ]
        samples = infer_audio_samples(deltas)
        if samples is None and len(self.audio_pending) >= 4:
            # Ambiguous (e.g. 7680-sample multiple) or damaged timestamps:
            # the historical default is 480 and remains the safer fallback.
            samples = 480
        if samples is None:
            return
        self.audio_samples_per_frame = samples
        sink.send_audio_config(samples)
        self.log("audio frame samples=%d" % samples)
        pending = self.audio_pending
        self.audio_pending = []
        for pending_pts, pending_au in pending:
            sink.send_audio(pending_pts, pending_au)
            self._note_audio_au(pending_au)

    def _build_audio_rr(self) -> bytes:
        own = int(self.audio_cfg["RemoteSSRC"]) & 0xFFFFFFFF
        peer = int(self.audio_cfg["LocalSSRC"]) & 0xFFFFFFFF
        rr = struct.pack(
            "!BBHII4B4I",
            0x81,
            201,
            7,
            own,
            peer,
            0,
            0,
            0,
            0,
            self.audio_highest_seq & 0xFFFFFFFF,
            0,
            0,
            0,
        )
        return rr + struct.pack("!BBHI4B", 0x81, 202, 2, own, 1, 0, 0, 0)

    async def _audio_feedback(self) -> None:
        """Keepalive RR every second; without it the device reaps audio in ~20 s."""
        try:
            while True:
                await asyncio.sleep(AUDIO_RTCP_INTERVAL_SECONDS)
                dest = self.audio_rtcp_dest
                receiver = self.audio_receiver
                if dest is None or receiver is None:
                    continue
                try:
                    await receiver.sendto(self._build_audio_rr(), *dest)
                except OSError:
                    continue
                self.audio_rtcp_sent += 1
                if self.audio_rtcp_sent == 1 or self.audio_rtcp_sent % 5 == 0:
                    self.log(
                        "audio rtcp sent=%d highestSeq=%d"
                        % (self.audio_rtcp_sent, self.audio_highest_seq & 0xFFFFFFFF)
                    )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.log("audio rtcp stopped reason=%s" % _safe_token(error_code(exc)))

    async def check_alive(self):
        if any(task.done() for task in self.tasks):
            raise ValueError("stream_stalled")
        if self.video_sink is not None and self.video_sink.closed:
            raise ValueError("stream_stalled")
        # A static screen legitimately sends no RTP for seconds. Probe actual
        # session ownership instead of equating "no new pixels" with disconnect.
        if time.monotonic() - self.last_probe >= 10:
            status = await asyncio.wait_for(self.svc.get_media_stream_server_status(), 2)
            own = [s for s in status.get("sessions", [])
                   if str(s.get("connection", {}).get("options", {}).get("avcMediaStreamOptionClientSessionID", {}).get("uuid")).lower() == str(self.session_id)]
            if len(own) != 1:
                raise ValueError("stream_stalled")
            self.last_probe = time.monotonic()

    async def close(self):
        audio_tasks = [
            task
            for task in (self.audio_task, self.audio_drain_task, self.audio_feedback_task)
            if task is not None
        ]
        for task in audio_tasks:
            task.cancel()
        if audio_tasks:
            await asyncio.gather(*audio_tasks, return_exceptions=True)
        self.audio_task = self.audio_drain_task = self.audio_feedback_task = None
        if self.audio_receiver is not None:
            self.audio_receiver.close()
            self.audio_receiver = None
        # Only explicitly owned numeric tokens are eligible for targeted stop.
        if self.tokens:
            with suppress(Exception):
                await asyncio.wait_for(self.svc.stop_media_stream(stop_all=False, identifiers=self.tokens), 1.5)
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.receiver:
            self.receiver.close()
        if self.audio_svc is not None:
            with suppress(Exception):
                await asyncio.wait_for(self.audio_svc.close(), 1)
            self.audio_svc = None
        with suppress(Exception):
            await asyncio.wait_for(self.svc.close(), 1)


class Controller:
    def __init__(self, identifier: str, *, log_cb=emit_log):
        self.identifier = identifier
        self.log = log_cb
        self.stack = AsyncExitStack()
        self.aux = None
        self.hid = self.buttons = None
        self.orientation_supported = False
        self.touch_id = None
        self.point = (0.5, 0.5)
        self.position = (32768, 32768)
        self.last_touch_at = 0.0
        self.pressed = False
        self.trackpad_pressed = False
        self.native_scroll_id: int | None = None
        self.native_scroll_supported = False
        self.native_scroll_active = False
        self.native_scroll_ended = False
        self.native_scroll_momentum_started = False
        self.mcp_touch_owner: str | None = None
        self.mcp_display_identity: tuple[int, object] | None = None
        self.mcp_last_display_check = 0.0
        self.mcp_capture_supported = False
        self.clipboard = False
        self.ready = False
        self.session_broken = False
        self.keep_awake_task: asyncio.Task[None] | None = None
        self.input_count = 0
        self.input_errors = 0
        self.clip_gets = 0
        self.clip_sets = 0

    async def _keep_awake_loop(self, rsd) -> None:
        try:
            async with PowerAssertionService(lockdown=rsd) as power:
                while True:
                    async with power.create_power_assertion("PreventUserIdleDisplaySleep", "Phone Media USB Mirror", 60):
                        await asyncio.sleep(45)
        except (asyncio.CancelledError, Exception):
            return

    async def connect(
        self,
        prepare_image: bool = False,
        *,
        allow_ddi_download: bool = False,
        video_sink: VideoPacketSink | None = None,
        audio_enabled: bool = False,
        no_aux: bool = False,
    ):
        if not self.identifier:
            raise ValueError("invalid_input")
        self.session_broken = False
        connect_started = time.monotonic()
        self.log(
            f"connect start prepare={int(bool(prepare_image))} "
            f"ddiDownload={int(bool(allow_ddi_download))} video={int(video_sink is not None)} noaux={int(bool(no_aux))}"
        )
        from prepare import (
            DEFAULT_RESTORE,
            UnsupportedIOSVersionError,
            check_usb_lockdown,
            has_installed_ddi_cryptex,
            open_usb_rsd_tunnel,
            prepare,
            read_developer_mode,
        )

        exact_serial, pre_ios = await check_usb_lockdown(
            self.identifier,
            require_dev_mode=prepare_image or sys.platform == "win32",
            log_cb=self.log,
        )
        if prepare_image:
            restore = os.environ.get("PMD_COREDEVICE_DDI", "").strip()
            restore_path = Path(restore) if restore else DEFAULT_RESTORE

            def progress(stage):
                self.log(f"prepare progress stage={_safe_token(stage)}")
                emit({"event": "state", "phase": "starting", "ready": False, "stage": _safe_token(stage)})

            result = await prepare(
                exact_serial,
                restore_path,
                progress,
                allow_download=allow_ddi_download,
                log_cb=self.log,
                prechecked_serial=exact_serial,
            )
            if not result.get("prepared"):
                raise ValueError(result.get("code", "services_unavailable"))
        tunnel_started = time.monotonic()
        rsd = await self.stack.enter_async_context(open_usb_rsd_tunnel(exact_serial))
        ios_ver = _safe_token(getattr(rsd, "product_version", "") or pre_ios)
        self.log(f"connect tunnel_ready ios={ios_ver} ms={int(round((time.monotonic() - tunnel_started) * 1000))}")
        if Version(rsd.product_version) < Version("27.0"):
            raise UnsupportedIOSVersionError(ios_ver)
        services = (rsd.peer_info or {}).get("Services", {})
        missing_services = [name for name in SERVICES if name not in services]
        if missing_services:
            # 画面采集不依赖开发者镜像；控制服务缺失时进一步分辨是开发者模式没开、
            # 镜像根本不在，还是镜像已在但服务尚未就绪，避免把三种情况都说成同一错误。
            dev_mode: bool | None = True if (prepare_image or sys.platform == "win32") else None
            if dev_mode is None:
                try:
                    dev_mode = await read_developer_mode(exact_serial)
                except Exception:
                    dev_mode = None
            ddi_installed: bool | None = None
            if dev_mode is not False:
                ddi_installed = await has_installed_ddi_cryptex(rsd)
            missing_label = ",".join("display" if name == SERVICES[0] else "hid" for name in missing_services)
            self.log(
                "connect services_missing=%s devmode=%s ddi_installed=%s"
                % (
                    missing_label,
                    "true" if dev_mode is True else "false" if dev_mode is False else "unknown",
                    "true" if ddi_installed is True else "false" if ddi_installed is False else "unknown",
                )
            )
            if dev_mode is False:
                raise ValueError("developer_mode_required")
            if ddi_installed is True:
                raise ValueError("ddi_installed_services_unavailable")
            raise ValueError("developer_image_required")
        async with DeviceInfoService(rsd) as info:
            display = choose_display(await info.get_display_info())
        self.mcp_display_identity = (display["displayId"], display.get("uniqueId"))
        self.mcp_capture_supported = ScreenCaptureService.SERVICE_NAME in services
        # 未投屏手动控制常驻会话（no_aux）只开 HID/剪贴板/截图 RSD 服务，不开画面流：
        # 不占用 DisplayService 媒体会话（避免与投屏 media_session_in_use 冲突）、
        # 不后台跑手机硬件编码器/RTP 流量，也不会因手机熄屏无视频帧而误报 stream_stalled。
        if not no_aux:
            if video_sink is not None:
                await video_sink.open()
                self.stack.push_async_callback(video_sink.close)
            self.aux = AuxiliaryMedia(rsd, display["displayId"], video_sink=video_sink,
                                      audio_enabled=audio_enabled, log_cb=self.log)
            # Register cleanup BEFORE open so a partial start cannot leak its receiver.
            self.stack.push_async_callback(self.aux.close)
            await self.aux.open()
        self.hid = await self.stack.enter_async_context(UniversalHIDServiceService(rsd))
        self._apply_hid_services(await self.hid.list_connected_services(), display)
        # 不在这里注册虚拟键盘：iOS 只要看到键盘 HID 表面在线，就把手机当成接了硬件键盘，
        # 隐藏屏幕软键盘。键盘只在真正发送按键时按需另开连接，发完即关（见 _keyboard_session）。
        self.buttons = await self.stack.enter_async_context(IndigoHIDService(rsd)) if IndigoHIDService.SERVICE_NAME in services else None
        self.orientation_supported = OrientationService.SERVICE_NAME in services
        self.rsd = rsd
        self.clipboard = PasteboardService.SERVICE_NAME in services
        if video_sink is not None:
            self.keep_awake_task = asyncio.create_task(self._keep_awake_loop(rsd))
        self.ready = True
        total_ms = int(round((time.monotonic() - connect_started) * 1000))
        self.log(
            f"connect ready buttons={int(self.buttons is not None)} clipboard={int(self.clipboard)} "
            f"rotate={int(self.orientation_supported)} totalMs={total_ms}"
        )
        emit({"event": "state", "phase": "connected", "ready": True,
              "supportedKeys": list(KEYBOARD_KEYS) + (list(BUTTONS) if self.buttons else []),
              "clipboard": self.clipboard, "textInput": self.clipboard,
              "nativeScroll": self.native_scroll_supported})

    def _apply_hid_services(self, reply, display):
        """Bind the touchscreen and the 0x501 trackpad surface from one enumeration."""
        self.touch_id = touchscreen_id(reply, display)
        self.native_scroll_id = native_scroll.native_scroll_service_id(reply)
        self.native_scroll_supported = self.native_scroll_id is not None
        if not self.native_scroll_supported:
            self._native_scroll_reset()

    def _native_scroll_reset(self) -> None:
        self.native_scroll_active = False
        self.native_scroll_ended = False
        self.native_scroll_momentum_started = False

    async def _native_scroll_pointer(self, x, y) -> None:
        await self.hid.send_report(
            self.native_scroll_id,
            native_scroll.build_absolute_pointer_report(x, y),
        )

    async def _native_scroll_frame(self, phase, *, momentum=0, delta_x=0, delta_y=0) -> None:
        await self.hid.send_report(
            self.native_scroll_id,
            native_scroll.build_scroll_report(
                phase, momentum=momentum, delta_x=delta_x, delta_y=delta_y
            ),
        )

    async def _native_scroll_finish(self, *, force=False, quiet=False) -> None:
        """Send the phase-0x04 cleanup frame and reset local state before I/O."""
        service_id = self.native_scroll_id
        was_active = self.native_scroll_active
        self._native_scroll_reset()
        if service_id is None or not (force or was_active):
            return
        try:
            await self.hid.send_report(
                service_id, native_scroll.build_scroll_report(native_scroll.PHASE_END)
            )
        except BaseException:
            if not quiet:
                raise

    async def native_scroll(self, event) -> None:
        """Drive the trackpad-style gesture surface with native scroll frames."""
        if not self.native_scroll_supported or self.native_scroll_id is None:
            raise ValueError("unsupported_input")
        phase = event.get("phase")
        if phase not in {"begin", "change", "end", "cancel"}:
            raise ValueError("invalid_input")
        momentum = event.get("momentum", False)
        if not isinstance(momentum, bool) or (momentum and phase != "change"):
            raise ValueError("invalid_input")
        x, y = number(event.get("x"), 0, 1), number(event.get("y"), 0, 1)
        if phase in {"begin", "change"}:
            delta_x = number(event.get("deltaX"), -10000, 10000)
            delta_y = number(event.get("deltaY"), -10000, 10000)
        else:
            # end/cancel 不携带滚动量；显式 null 也归一化为 0，避免清理路径
            # 在 try 之前抛错而漏发 0x04。
            delta_x = 0
            delta_y = 0
        try:
            if phase == "cancel":
                await self._native_scroll_finish(force=True)
                return
            if phase == "begin":
                if self.native_scroll_active:
                    await self._native_scroll_finish()
                self.native_scroll_active = True
                self.native_scroll_ended = False
                self.native_scroll_momentum_started = False
                # Device Hub spaces the pointer and both phase openers by a HID
                # frame; three back-to-back reports are coalesced or dropped.
                await self._native_scroll_pointer(x, y)
                await asyncio.sleep(NATIVE_SCROLL_FRAME_GAP_SECONDS)
                await self._native_scroll_frame(native_scroll.PHASE_MAY_BEGIN)
                await asyncio.sleep(NATIVE_SCROLL_FRAME_GAP_SECONDS)
                await self._native_scroll_frame(
                    native_scroll.PHASE_BEGIN, delta_x=delta_x, delta_y=delta_y
                )
                return
            if phase == "change":
                if not self.native_scroll_active:
                    return
                if momentum:
                    if not self.native_scroll_ended:
                        await self._native_scroll_frame(native_scroll.PHASE_END)
                        self.native_scroll_ended = True
                    momentum_kind = (
                        native_scroll.MOMENTUM_CONTINUE
                        if self.native_scroll_momentum_started
                        else native_scroll.MOMENTUM_START
                    )
                    self.native_scroll_momentum_started = True
                    await self._native_scroll_frame(
                        native_scroll.PHASE_MOMENTUM,
                        momentum=momentum_kind,
                        delta_x=delta_x,
                        delta_y=delta_y,
                    )
                else:
                    await self._native_scroll_frame(
                        native_scroll.PHASE_CHANGE, delta_x=delta_x, delta_y=delta_y
                    )
                return
            if not self.native_scroll_active:
                return
            # The first end keeps the gesture alive so macOS momentum frames can
            # follow; the second end (or a momentum end) releases local state.
            await self._native_scroll_frame(native_scroll.PHASE_END)
            if self.native_scroll_ended:
                self._native_scroll_reset()
            else:
                self.native_scroll_ended = True
        except BaseException:
            await self._native_scroll_finish(quiet=True)
            raise

    async def touch(self, x, y, down, landscape=False, *, deadline=None, trackpad=False):
        x, y = number(x, 0, 1), number(y, 0, 1)
        if deadline is not None:
            # 实时触控不在 HID 的 60 Hz 限流中等待到过期，也不补插丢掉的帧。
            now = time.monotonic()
            earliest = max(now, self.last_touch_at + MIN_TOUCH_INTERVAL)
            if earliest >= deadline:
                return
            if earliest > now:
                await asyncio.sleep(earliest - now)
            if time.monotonic() >= deadline:
                return
        self.point = (x, y)
        if landscape:
            x, y = 1 - y, x
        target = (round(x * 65535), round(y * 65535))
        if self.pressed and not trackpad:
            # Sparse pointer sources (or a coalesced renderer queue) can jump
            # across half the display in one MOVE. SpringBoard may reject that
            # as a discontinuity although a scrolling list accepts it. Preserve
            # a short, bounded path, including a final position carried by UP.
            origin = self.position
            distance = max(abs(target[i] - origin[i]) for i in (0, 1)) / 65535
            steps = min(9, max(1, math.ceil(distance / MAX_TOUCH_STEP)))
            for step in range(1, steps):
                self.position = tuple(round(origin[i] + (target[i] - origin[i]) * step / steps) for i in (0, 1))
                await self.touch_report(TOUCHSCREEN_STATE_CONTACT)
            if not down and target != origin:
                self.position = target
                await self.touch_report(TOUCHSCREEN_STATE_CONTACT)
        # Mark pressed before the write, so even an ambiguous write failure gets
        # a release attempt during cleanup. A release failure must stay pressed.
        if down:
            self.pressed = True
        self.position = target
        await self.touch_report(TOUCHSCREEN_STATE_CONTACT if down else TOUCHSCREEN_STATE_RELEASE,
                                force=deadline is not None)
        self.pressed = down
        self.trackpad_pressed = down and trackpad

    async def touch_report(self, state, *, force=False):
        # A sub-frame down/move/up burst can be coalesced by backboardd into
        # one event. Preserve 60 Hz sample boundaries without slowing normal
        # mouse moves, which the renderer already limits to this cadence.
        delay = MIN_TOUCH_INTERVAL - (time.monotonic() - self.last_touch_at)
        if not force and delay > 0:
            await asyncio.sleep(delay)
        await self.hid.send_touchscreen(state, *self.position, service_id=self.touch_id)
        self.last_touch_at = time.monotonic()

    async def release(self, *, force=False):
        await self.touch_report(TOUCHSCREEN_STATE_RELEASE, force=force)
        self.pressed = False
        self.trackpad_pressed = False
        self.mcp_touch_owner = None

    async def mcp_display(self) -> str | None:
        """只接受已绑定的唯一内屏和明确的正向竖屏，不能用宽高猜方向。"""
        try:
            async with _mcp_remote_service(DeviceInfoService(self.rsd), 0.8) as info:
                display_info = await info.get_display_info()
        except Exception as exc:
            self.log(f"mcp_display failed class={_safe_token(type(exc).__name__)}")
            self.session_broken = True
            raise ValueError("orientation_unavailable") from None
        try:
            display = choose_display(display_info)
        except Exception:
            raise ValueError("orientation_unavailable") from None
        uid = display.get("uniqueId")
        if ((display["displayId"], uid) != self.mcp_display_identity or display.get("currentOrientation") != "rot0"
                or display.get("backlightState") == "off"
                or not (isinstance(uid, (str, uuid.UUID)) and str(uid) or uid is None and display.get("primary") is True)):
            raise ValueError("orientation_unavailable")
        self.mcp_last_display_check = time.monotonic()
        return None if uid is None else str(uid)

    async def mcp_screenshot(self, target) -> dict:
        if not self.mcp_capture_supported:
            raise ValueError("ios_capture_unavailable")
        # 此路径由上层 USB 桥在权限为 0700 的临时目录里分配，不来自 MCP 客户端。
        if not isinstance(target, str) or not os.path.isabs(target) or os.path.basename(target) != "capture.png":
            raise ValueError("invalid_input")
        display_uid = await self.mcp_display()
        try:
            async with _mcp_remote_service(ScreenCaptureService(self.rsd), 4) as capture:
                reply = await capture.capture_screenshot(display_unique_id=display_uid)
        except TimeoutError as exc:
            self.log(f"mcp_screenshot failed stage=capture class={_safe_token(type(exc).__name__)}")
            self.session_broken = True
            raise ValueError("timeout") from None
        except Exception as exc:
            self.log(f"mcp_screenshot failed stage=capture class={_safe_token(type(exc).__name__)}")
            self.session_broken = True
            raise ValueError("ios_capture_unavailable") from None
        await self.mcp_display()
        if not isinstance(reply, dict) or (display_uid is not None and str(reply.get("displayUniqueID", "")) != display_uid):
            raise ValueError("invalid_image")
        png = reply.get("image")
        if not isinstance(png, bytes) or not png.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("invalid_image")
        if len(png) > MCP_PNG_LIMIT:
            raise ValueError("too_large")
        fd = os.open(target, _screenshot_open_flags(), 0o600)
        with os.fdopen(fd, "wb") as output:
            output.write(png)
        return {"size": len(png)}

    async def mcp_touch(self, owner, event, deadline):
        if not isinstance(owner, str) or not re.fullmatch(r"[0-9a-f]{32}", owner) or not isinstance(event, dict):
            raise ValueError("invalid_input")
        action = event.get("action")
        if action == "cancel":
            # 不查方向即可释放，但只能释放这个租约的触点，不能动用户的触点。
            if owner == self.mcp_touch_owner:
                await self.release(force=True)
            return
        if action not in {"down", "move", "up"}:
            raise ValueError("invalid_input")
        # 单调时钟在同一台 Mac 的进程间共用，排队或方向探测之后也要校验。
        deadline = number(deadline, 0, 1e12)
        if time.monotonic() >= deadline:
            raise ValueError("timeout")
        x, y = number(event.get("x"), 0, 1), number(event.get("y"), 0, 1)
        if action == "down":
            if self.pressed or self.mcp_touch_owner is not None:
                raise ValueError("manual_control")
            await self.mcp_display()
        elif self.mcp_touch_owner != owner or not self.pressed:
            raise ValueError("cancelled")
        elif action == "move" and time.monotonic() - self.mcp_last_display_check >= MCP_DISPLAY_CHECK_INTERVAL:
            await self.mcp_display()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError("timeout")
        try:
            async with asyncio.timeout(remaining):
                if action == "up":
                    # 抬起只在上一次位置释放，不补发位移，也不为查方向延长点击。
                    await self.release()
                else:
                    if action == "down":
                        self.mcp_touch_owner = owner
                    await self.touch(x, y, True)
        except TimeoutError:
            # 上层仍会对该 owner 发送 cancel，超时不等于已经发送的 HID 报文被撤回。
            raise ValueError("timeout") from None

    async def trackpad_touch(self, event, landscape):
        action = event.get("action")
        if action in {"up", "cancel"}:
            if self.trackpad_pressed:
                await self.release(force=True)
            return
        origin = event.get("scrollFrom")
        if action != "move" or not isinstance(origin, dict):
            raise ValueError("invalid_input")
        deadline = number(event.get("_deadlineMonotonic"), 0, 1e12)
        requested_from = (number(origin.get("x"), 0, 1), number(origin.get("y"), 0, 1))
        requested_to = (number(event.get("x"), 0, 1), number(event.get("y"), 0, 1))
        if self.pressed and not self.trackpad_pressed:
            return  # 精确滚动不能接管其他来源的触点。
        start = self.point if self.trackpad_pressed else requested_from
        # 只移动这一帧的距离；被丢弃的绝对坐标误差不能在后续帧被补回来。
        delta = tuple(end - begin for begin, end in zip(requested_from, requested_to))
        scale = max(1, max(map(abs, delta)) / MAX_TOUCH_STEP)
        end = tuple(max(TRACKPAD_TOUCH_MARGIN, min(1 - TRACKPAD_TOUCH_MARGIN, value + shift / scale))
                    for value, shift in zip(start, delta))
        if max(abs(b - a) for a, b in zip(start, end)) < 1 / 65535:
            return
        if self.trackpad_pressed:
            await self.touch(*end, True, landscape, deadline=deadline, trackpad=True)
            return
        # 包括等候时钟的时间在内，起手前必须至少为第一步留一个 HID 帧间隔。
        await self.touch(*start, True, landscape, deadline=deadline - MIN_TOUCH_INTERVAL, trackpad=True)
        if self.trackpad_pressed:
            # 两次 HID 报文作为同一次输入执行。已经发出 CONTACT 就必须完成首段位移；
            # 不让两个报文之间的延时把这段拖动变成同坐标的点击。之后的帧仍受时效限制。
            await self.touch(*end, True, landscape, trackpad=True)

    @asynccontextmanager
    async def _keyboard_session(self):
        """为一次按键临时注册虚拟 HID 键盘，退出上下文时关闭连接。

        iOS 把宿主注册的虚拟键盘视为外接硬件键盘：只要该键盘表面在线，backboardd
        就会隐藏屏幕软键盘。因此不能随控制会话常驻，也不能挂在主 HID 连接上：
        每次按键单独开一条 universalhidservice 连接，发完（包括失败清理）立即关闭，
        让 iPhone 的屏幕键盘马上恢复。
        """
        keyboard_stack = AsyncExitStack()
        try:
            async with asyncio.timeout(3):
                keyboard_hid = await keyboard_stack.enter_async_context(UniversalHIDServiceService(self.rsd))
                service_id = await keyboard_hid.create_keyboard_service(
                    service_id=0x70000000 | (uuid.uuid4().int & 0xFFFFFF),
                    product="Phone Media USB Keyboard", manufacturer="Phone Media",
                )
            yield keyboard_hid, service_id
        finally:
            with suppress(Exception):
                async with asyncio.timeout(1):
                    await keyboard_stack.aclose()

    async def key(self, usages):
        modifiers = tuple(code for code in usages if 0xE0 <= code <= 0xE7)
        async with self._keyboard_session() as (keyboard_hid, service_id):
            try:
                # dtuhidd expands a bitmap in usage order: sending Cmd+V in one
                # frame can deliver V before Cmd. Stage modifiers separately.
                if modifiers:
                    await keyboard_hid.send_keyboard(service_id, modifiers)
                    await asyncio.sleep(0.04)
                await keyboard_hid.send_keyboard(service_id, usages)
                await asyncio.sleep(0.04)
                if modifiers:
                    await keyboard_hid.send_keyboard(service_id, modifiers)
                    await asyncio.sleep(0.02)
            finally:
                # 异常也必须尝试松开所有按键；超时或断链不得挂起或覆盖原始异常。
                with suppress(Exception):
                    async with asyncio.timeout(0.5):
                        await keyboard_hid.send_keyboard(service_id, ())

    async def get_clipboard(self, copy=False):
        if not self.clipboard:
            raise ValueError("clipboard_unavailable")
        self.clip_gets += 1
        if copy:
            await self.key(KEYBOARD_KEYS["copy"])
            await asyncio.sleep(0.12)
        async with BoundedPasteboard(self.rsd) as service:
            metadata = await service.get(data_policy=POLICY_ALL_PROMISED)
            if not pure_text_primary(metadata):
                return None
            snapshot = await service.get(data_policy=POLICY_PROMISE_SECONDARY)
        before = metadata.get("pasteboard", {}).get("metadata")
        after = snapshot.get("pasteboard", {}).get("metadata")
        if before != after:
            raise ValueError("clipboard_changed")
        value = snapshot_text(snapshot)
        return text_value(value) if value is not None else None

    async def set_clipboard(self, text, paste=False):
        text = text_value(text)
        if not self.clipboard:
            raise ValueError("clipboard_unavailable")
        self.clip_sets += 1
        async with BoundedPasteboard(self.rsd) as service:
            await service.set([text_item(text, utis=["public.utf8-plain-text"])])
        if await self.get_clipboard() != text:
            raise ValueError("clipboard_not_confirmed")
        if paste:
            await self.key((0xE3, 0x19))  # UIKit paste: Unicode never enters a shell.

    async def screenshot_capture(self, target) -> dict:
        """未投屏 F3 截图：走 ScreenCaptureService，允许横屏，只拒绝熄屏与显示身份不一致。"""
        if not self.mcp_capture_supported:
            raise ValueError("ios_capture_unavailable")
        if not isinstance(target, str) or not os.path.isabs(target) or os.path.basename(target) != "capture.png":
            raise ValueError("invalid_input")
        try:
            async with _mcp_remote_service(DeviceInfoService(self.rsd), 1.5) as info:
                display_info = await info.get_display_info()
        except TimeoutError as exc:
            self.log(f"screenshot_capture failed stage=display_info class={_safe_token(type(exc).__name__)}")
            self.session_broken = True
            raise ValueError("timeout") from None
        except Exception as exc:
            self.log(f"screenshot_capture failed stage=display_info class={_safe_token(type(exc).__name__)}")
            self.session_broken = True
            raise ValueError("ios_capture_unavailable") from None
        try:
            display = choose_display(display_info)
        except Exception:
            raise ValueError("ios_capture_unavailable") from None
        if display.get("backlightState") == "off":
            raise ValueError("backlight_off")
        uid = display.get("uniqueId")
        if ((display["displayId"], uid) != self.mcp_display_identity
                or not (isinstance(uid, (str, uuid.UUID)) and str(uid) or uid is None and display.get("primary") is True)):
            raise ValueError("ios_capture_unavailable")
        display_uid = None if uid is None else str(uid)
        try:
            async with _mcp_remote_service(ScreenCaptureService(self.rsd), 4) as capture:
                reply = await capture.capture_screenshot(display_unique_id=display_uid)
        except TimeoutError as exc:
            self.log(f"screenshot_capture failed stage=capture class={_safe_token(type(exc).__name__)}")
            self.session_broken = True
            raise ValueError("timeout") from None
        except Exception as exc:
            self.log(f"screenshot_capture failed stage=capture class={_safe_token(type(exc).__name__)}")
            self.session_broken = True
            raise ValueError("ios_capture_unavailable") from None
        if not isinstance(reply, dict) or (display_uid is not None and str(reply.get("displayUniqueID", "")) != display_uid):
            raise ValueError("invalid_image")
        png = reply.get("image")
        if not isinstance(png, bytes) or len(png) < 33 or not png.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("invalid_image")
        if len(png) > MCP_PNG_LIMIT:
            raise ValueError("too_large")
        width = int.from_bytes(png[16:20], "big")
        height = int.from_bytes(png[20:24], "big")
        if not (0 < width <= 20000 and 0 < height <= 20000):
            raise ValueError("invalid_image")
        fd = os.open(target, _screenshot_open_flags(), 0o600)
        with os.fdopen(fd, "wb") as output:
            output.write(png)
        return {"size": len(png), "width": width, "height": height}

    async def gesture(self, start, end, duration, landscape):
        for value in (*start, *end):
            number(value, 0, 1)
        number(duration, 20, 2000)
        await self.touch(*start, True, landscape)
        try:
            steps = max(1, min(120, int(duration / 16)))
            began = time.monotonic()
            for step in range(1, steps + 1):
                await asyncio.sleep(max(0, began + duration / 1000 * step / steps - time.monotonic()))
                await self.touch(start[0] + (end[0] - start[0]) * step / steps,
                                 start[1] + (end[1] - start[1]) * step / steps, True, landscape)
        finally:
            await self.release()

    async def input(self, event, landscape=False):
        if not isinstance(event, dict) or not isinstance(landscape, bool):
            raise ValueError("invalid_input")
        if self.mcp_touch_owner is not None:
            await self.release(force=True)  # 已在队列里的人工输入也能接管，迟到的 AI MOVE 会被拒绝。
        self.input_count += 1
        kind = event.get("type")
        if kind == "touch":
            action = event.get("action")
            if action not in {"down", "move", "up", "cancel"}:
                raise ValueError("invalid_input")
            if event.get("scrollGesture") is True:
                await self.trackpad_touch(event, landscape)
                return
            if action == "move" and (not self.pressed or self.trackpad_pressed):
                return
            if action == "cancel":
                await self.release(force=True)
                return
            if action == "down" and self.trackpad_pressed:
                await self.release(force=True)
            x, y = event.get("x"), event.get("y")
            await self.touch(x, y, action in {"down", "move"}, landscape)
        elif kind == "native_scroll":
            await self.native_scroll(event)
        elif kind in {"tap", "long_press"}:
            duration = 30 if kind == "tap" else number(event.get("durationMs", 600), 500, 2000)
            point = (event.get("x"), event.get("y"))
            await self.gesture(point, point, duration, landscape)
        elif kind == "swipe":
            await self.gesture((event.get("fromX"), event.get("fromY")), (event.get("toX"), event.get("toY")),
                               number(event.get("durationMs", 180), 40, 2000), landscape)
        elif kind == "scroll":
            dx = max(-0.4, min(0.4, number(event.get("deltaX", 0), -10000, 10000) / 500))
            dy = max(-0.4, min(0.4, number(event.get("deltaY", 0), -10000, 10000) / 500))
            ox = number(event.get("x", 0.5), 0, 1) if "x" in event else 0.5
            oy = number(event.get("y", 0.5), 0, 1) if "y" in event else 0.5
            if dx or dy:
                sx = max(0.05, min(0.95, ox + dx / 2))
                sy = max(0.05, min(0.95, oy + dy / 2))
                ex = max(0.05, min(0.95, ox - dx / 2))
                ey = max(0.05, min(0.95, oy - dy / 2))
                await self.gesture((sx, sy), (ex, ey), 160, landscape)
        elif kind == "key" and event.get("key") in KEYBOARD_KEYS:
            await self.key(KEYBOARD_KEYS[event["key"]])
        elif kind == "key" and event.get("key") in BUTTONS and self.buttons:
            usage = BUTTONS[event["key"]]
            hold = 0.45 if event.get("key") == "power" else 0.03
            try:
                await self.buttons.send_button(0x0C, usage, HID_BUTTON_STATE_DOWN)
                await asyncio.sleep(hold)
            finally:
                await self.buttons.send_button(0x0C, usage, HID_BUTTON_STATE_UP)
        elif kind == "rotate" and self.orientation_supported:
            async with OrientationService(self.rsd) as orientation:
                await orientation.rotate()
        elif kind == "text":
            await self.set_clipboard(event.get("text"), paste=True)
        else:
            raise ValueError("unsupported_input")

    async def close(self):
        was_ready = self.ready
        self.ready = False
        if self.keep_awake_task is not None:
            self.keep_awake_task.cancel()
            await asyncio.gather(self.keep_awake_task, return_exceptions=True)
            self.keep_awake_task = None
        if self.hid:
            if self.native_scroll_active:
                with suppress(Exception):
                    await asyncio.wait_for(self._native_scroll_finish(quiet=True), 0.6)
            if self.pressed:
                with suppress(Exception):
                    await asyncio.wait_for(self.release(force=True), 0.8)
        with suppress(Exception):
            await asyncio.wait_for(self.stack.aclose(), 3)
        if was_ready or self.input_count or self.aux is not None:
            pkts = self.aux.rtp_packets_received if self.aux else 0
            aus = self.aux.total_aus if self.aux else 0
            self.log(
                f"close inputs={self.input_count} inputErrors={self.input_errors} "
                f"clipGets={self.clip_gets} clipSets={self.clip_sets} rtpPkts={pkts} aus={aus}"
            )


def _install_stop_signals(loop: asyncio.AbstractEventLoop, stop: asyncio.Event) -> None:
    for sig_name in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, sig_name, None)
        if sig is None:
            continue
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError, ValueError):
            with suppress(ValueError, OSError):
                signal.signal(sig, lambda *_args: loop.call_soon_threadsafe(stop.set))


def _start_stdin_reader(
    loop: asyncio.AbstractEventLoop,
    queue: asyncio.Queue[dict],
    stop: asyncio.Event,
    stdin_stream=None,
) -> threading.Thread:
    """Cross-platform binary stdin JSONL reader (works on Windows pipes and POSIX)."""
    raw_in = stdin_stream if stdin_stream is not None else sys.stdin.buffer

    def run() -> None:
        try:
            while not stop.is_set():
                line = raw_in.readline(MAX_LINE_BYTES + 1)
                if not line:
                    break
                if len(line) > MAX_LINE_BYTES:
                    loop.call_soon_threadsafe(emit, {"event": "state", "phase": "error", "ready": False, "code": "invalid_input"})
                    break
                request = json.loads(line)
                if not isinstance(request, dict) or not isinstance(request.get("id"), int):
                    loop.call_soon_threadsafe(emit, {"event": "state", "phase": "error", "ready": False, "code": "invalid_input"})
                    break
                if request.get("op") == "close":
                    break
                fut = asyncio.run_coroutine_threadsafe(queue.put(request), loop)
                while not stop.is_set():
                    try:
                        fut.result(timeout=0.5)
                        break
                    except TimeoutError:
                        continue
        except Exception:
            pass
        finally:
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(stop.set)

    thread = threading.Thread(target=run, name="coredevice-stdin", daemon=True)
    thread.start()
    return thread


def mcp_ops_supported(video_mode: bool, platform: str | None = None) -> bool:
    """Windows 的 CoreDevice 画面与控制共用 helper，MCP 仍可走 ScreenCaptureService。"""
    return (not video_mode) or (platform or sys.platform) == "win32"


async def serve():
    stop = asyncio.Event()
    queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=8)
    loop = asyncio.get_running_loop()
    _install_stop_signals(loop, stop)
    _start_stdin_reader(loop, queue, stop)

    prepare_image = "--confirm-apple-personalization" in sys.argv
    allow_ddi_download = "--allow-ddi-download" in sys.argv
    video_mode = "--video" in sys.argv
    no_aux_mode = "--no-aux" in sys.argv
    audio_mode = "--audio" in sys.argv
    mcp_ops = mcp_ops_supported(video_mode)
    video_sink: VideoPacketSink | None = None
    if video_mode:
        port_text = os.environ.get("PMD_COREDEVICE_VIDEO_PORT", "0")
        token_text = os.environ.get("PMD_COREDEVICE_VIDEO_TOKEN", "")
        video_sink = VideoPacketSink(int(port_text) if port_text.isdigit() else 0, token_text)

    controller = Controller(os.environ.get("PMD_COREDEVICE_ID", ""))
    connect_timeout = 185 if (prepare_image and allow_ddi_download) else (105 if prepare_image else 30)
    init = asyncio.create_task(
        asyncio.wait_for(
            controller.connect(
                prepare_image,
                allow_ddi_download=allow_ddi_download,
                video_sink=video_sink,
                audio_enabled=audio_mode,
                no_aux=no_aux_mode,
            ),
            connect_timeout,
        )
    )
    stopping = asyncio.create_task(stop.wait())
    current = None
    emit({"event": "state", "phase": "starting", "ready": False})
    try:
        done, _ = await asyncio.wait((init, stopping), return_when=asyncio.FIRST_COMPLETED)
        if stopping in done:
            return
        try:
            await init
        except Exception as exc:
            code = error_code(exc)
            ios_ver = getattr(exc, "ios_version", None)
            emit_log(f"connect failed code={_safe_token(code)}")
            payload = {"event": "state", "phase": "error", "ready": False, "code": code}
            if isinstance(ios_ver, str) and re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3}){0,2}", ios_ver):
                payload["iosVersion"] = ios_ver
            emit(payload)
            await controller.close()
            if video_mode or no_aux_mode:
                return
            await stop.wait()  # Keep the safe error state visible until explicit retry/close.
            return
        while not stop.is_set():
            current = asyncio.create_task(queue.get())
            done, _ = await asyncio.wait((current, stopping), timeout=1, return_when=asyncio.FIRST_COMPLETED)
            if stopping in done:
                return
            if current not in done:
                current.cancel()
                await asyncio.gather(current, return_exceptions=True)
                if controller.aux is not None:
                    await controller.aux.check_alive()
                continue
            request = current.result()
            current = None
            try:
                op = request.get("op")
                async with asyncio.timeout(7 if op in ("mcp_screenshot", "screenshot_capture") else (5 if op in ("clipboard_get", "clipboard_set") else 3)):
                    if op == "input":
                        await controller.input(request.get("event"), request.get("landscape", False))
                        result = {}
                    elif op == "mcp_screenshot" and mcp_ops:
                        result = await controller.mcp_screenshot(request.get("target"))
                    elif op == "mcp_touch" and mcp_ops:
                        await controller.mcp_touch(request.get("owner"), request.get("event"), request.get("deadline"))
                        result = {}
                    elif op == "clipboard_get" and isinstance(request.get("copy", False), bool):
                        result = {"text": await controller.get_clipboard(request.get("copy", False))}
                    elif op == "clipboard_set" and isinstance(request.get("paste", False), bool):
                        await controller.set_clipboard(request.get("text"), request.get("paste", False))
                        result = {}
                    elif op == "screenshot_capture":
                        result = await controller.screenshot_capture(request.get("target"))
                    else:
                        raise ValueError("invalid_input")
                emit({"id": request["id"], "ok": True, **result})
            except Exception as exc:
                controller.input_errors += 1
                code = error_code(exc)
                should_retire = isinstance(exc, RETIRE_EXCEPTIONS) or controller.session_broken
                emit_log(f"rpc failed op={_safe_token(request.get('op'))} code={_safe_token(code)}")
                reply = {"id": request["id"], "ok": False, "code": code}
                if should_retire:
                    reply["retire"] = True
                emit(reply)
                # Timeout or broken tunnel is ambiguous/unrecoverable: release and retire, never replay.
                if should_retire:
                    raise
    except Exception as exc:
        code = error_code(exc)
        emit_log(f"worker error code={_safe_token(code)}")
        emit({"event": "state", "phase": "error", "ready": False, "code": code})
        await controller.close()
        if not video_mode and not no_aux_mode:
            await stop.wait()
    finally:
        stop.set()
        for task in (init, stopping, current):
            if task:
                task.cancel()
        await asyncio.gather(*(t for t in (init, stopping, current) if t), return_exceptions=True)
        await controller.close()


def main():
    logging.disable(logging.CRITICAL)
    asyncio.run(serve())


if __name__ == "__main__":
    main()

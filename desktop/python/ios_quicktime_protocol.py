"""Bounded, video-only QuickTime USB protocol; no USB access at import time.

Protocol reference: danielpaulus/quicktime_video_hack (MIT), pinned at
d81396e2e7758d98c2a594853b64f98b54a8a871. See third_party/quicktime-NOTICE.txt.
No Wormhole binaries or decompiler output are included in this implementation.
"""
from __future__ import annotations

import struct
import time
from dataclasses import dataclass

MAX_VIDEO_BYTES = 8 * 1024 * 1024
MAX_USB_PACKET = MAX_VIDEO_BYTES + 256 * 1024
USB_READ_SIZE = 64 * 1024
CONFIG_FLAG = 1 << 63
KEY_FLAG = 1 << 62
START_CODE = b"\x00\x00\x00\x01"


class ProtocolError(ValueError):
    """Messages are fixed codes: never include device bytes or identifiers."""


def fourcc(value: str) -> int:
    return int.from_bytes(value.encode("ascii"), "big")


def atom(name: str, payload: bytes = b"") -> bytes:
    return struct.pack("<II", len(payload) + 8, fourcc(name)) + payload


def atoms(data: bytes, *, depth: int = 0):
    if depth > 8 or len(data) > MAX_USB_PACKET:
        raise ProtocolError("atom_limit")
    position = 0
    count = 0
    while position < len(data):
        if len(data) - position < 8:
            raise ProtocolError("atom_truncated")
        size, tag = struct.unpack_from("<II", data, position)
        if size < 8 or size > len(data) - position:
            raise ProtocolError("atom_size")
        count += 1
        if count > 4096:
            raise ProtocolError("atom_count")
        yield tag, data[position + 8:position + size]
        position += size


def dictionary(data: bytes, *, depth: int = 0) -> dict:
    result = {}
    for tag, pair in atoms(data, depth=depth):
        if tag != fourcc("keyv"):
            raise ProtocolError("dictionary_pair")
        fields = list(atoms(pair, depth=depth + 1))
        if len(fields) != 2:
            raise ProtocolError("dictionary_fields")
        key_tag, key_data = fields[0]
        if key_tag == fourcc("idxk") and len(key_data) == 2:
            key = struct.unpack("<H", key_data)[0]
        elif key_tag == fourcc("strk") and len(key_data) <= 1024:
            try:
                key = key_data.decode("utf-8")
            except UnicodeError as exc:
                raise ProtocolError("dictionary_key") from exc
        else:
            raise ProtocolError("dictionary_key")
        if key in result:
            raise ProtocolError("dictionary_duplicate")
        value_tag, value_data = fields[1]
        result[key] = (dictionary(value_data, depth=depth + 1)
                       if value_tag == fourcc("dict") else value_data)
    return result


def encode_dict(values: dict) -> bytes:
    def encode(value):
        if isinstance(value, bool):
            return atom("bulv", bytes([value]))
        if isinstance(value, dict):
            return encode_dict(value)
        if isinstance(value, int):
            return atom("nmbv", b"\x03" + struct.pack("<I", value))
        raise ProtocolError("dictionary_value")
    return atom("dict", b"".join(
        atom("keyv", atom("strk", key.encode("utf-8")) + encode(value))
        for key, value in values.items()
    ))


class PacketFramer:
    def __init__(self):
        self.buffer = bytearray()

    def feed(self, chunk: bytes):
        if len(chunk) > USB_READ_SIZE:
            raise ProtocolError("read_limit")
        self.buffer.extend(chunk)
        if len(self.buffer) > MAX_USB_PACKET + USB_READ_SIZE:
            raise ProtocolError("buffer_limit")
        while len(self.buffer) >= 4:
            size = struct.unpack_from("<I", self.buffer)[0]
            if not 8 <= size <= MAX_USB_PACKET:
                raise ProtocolError("packet_size")
            if len(self.buffer) < size:
                return
            packet = bytes(self.buffer[:size])
            del self.buffer[:size]
            yield packet


def avc_config(data: bytes) -> tuple[bytes, int]:
    """Parse AVCDecoderConfigurationRecord, including 16-bit SPS/PPS sizes."""
    if len(data) < 7 or data[0] != 1:
        raise ProtocolError("avcc_header")
    length_size = (data[4] & 3) + 1
    position = 6
    nals = []
    counts = [data[5] & 31]
    for group in range(2):
        if group:
            if position >= len(data):
                raise ProtocolError("avcc_pps")
            counts.append(data[position])
            position += 1
        if not 0 < counts[group] <= 32:
            raise ProtocolError("avcc_count")
        for _ in range(counts[group]):
            if position + 2 > len(data):
                raise ProtocolError("avcc_length")
            size = int.from_bytes(data[position:position + 2], "big")
            position += 2
            if size == 0 or size > len(data) - position:
                raise ProtocolError("avcc_nal")
            nal = data[position:position + size]
            if nal[0] & 31 != (7 if group == 0 else 8):
                raise ProtocolError("avcc_parameter_set")
            nals.append(START_CODE + nal)
            position += size
    return b"".join(nals), length_size


def format_description(data: bytes) -> tuple[int, int, bytes, int]:
    fields = {}
    for tag, value in atoms(data):
        if tag in fields:
            raise ProtocolError("format_duplicate")
        fields[tag] = value
    if fields.get(fourcc("mdia")) != struct.pack("<I", fourcc("vide")):
        raise ProtocolError("video_media_type")
    dimensions = fields.get(fourcc("vdim"), b"")
    if len(dimensions) != 8:
        raise ProtocolError("video_dimensions")
    width, height = struct.unpack("<II", dimensions)
    if not (0 < width <= 16384 and 0 < height <= 16384):
        raise ProtocolError("video_dimensions")
    if fields.get(fourcc("codc")) != struct.pack("<I", fourcc("avc1")):
        raise ProtocolError("video_codec")
    extensions = dictionary(fields.get(fourcc("extn"), b""))
    try:
        record = extensions[49][105]
    except (KeyError, TypeError) as exc:
        raise ProtocolError("video_avcc_missing") from exc
    if not isinstance(record, bytes):
        raise ProtocolError("video_avcc_missing")
    config, length_size = avc_config(record)
    return width, height, config, length_size


def time_us(data: bytes) -> int:
    if len(data) != 24:
        raise ProtocolError("timestamp_size")
    value, scale, flags, _epoch = struct.unpack("<qiIq", data)
    if value < 0 or scale <= 0 or flags & 0x1C:
        raise ProtocolError("timestamp_invalid")
    timestamp = value * 1_000_000 // scale
    if timestamp >= KEY_FLAG:
        raise ProtocolError("timestamp_limit")
    return timestamp


@dataclass(frozen=True)
class VideoFrame:
    width: int
    height: int
    config: bytes | None
    data: bytes
    pts: int
    key: bool


class VideoParser:
    def __init__(self):
        self.width = self.height = 0
        self.config = b""
        self.length_size = 4

    def parse(self, data: bytes) -> VideoFrame:
        root = list(atoms(data))
        if len(root) != 1 or root[0][0] != fourcc("sbuf"):
            raise ProtocolError("sample_header")
        fields = {}
        for tag, value in atoms(root[0][1]):
            if tag in fields:
                raise ProtocolError("sample_duplicate")
            fields[tag] = value
        config = None
        if fourcc("fdsc") in fields:
            self.width, self.height, new_config, self.length_size = format_description(fields[fourcc("fdsc")])
            if self.config != new_config:
                self.config = config = new_config
        count = fields.get(fourcc("nsmp"), struct.pack("<I", 1))
        if len(count) != 4 or struct.unpack("<I", count)[0] != 1:
            raise ProtocolError("sample_count")
        sample = fields.get(fourcc("sdat"), b"")
        if len(sample) > MAX_VIDEO_BYTES:
            raise ProtocolError("sample_limit")
        size_array = fields.get(fourcc("ssiz"))
        if size_array is not None and size_array != struct.pack("<I", len(sample)):
            raise ProtocolError("sample_size")
        timestamp = fields.get(fourcc("opts"))
        if timestamp is None:
            timing = fields.get(fourcc("stia"), b"")
            if len(timing) != 72:
                raise ProtocolError("sample_timing")
            timestamp = timing[24:48]
        pts = time_us(timestamp)
        position = 0
        nals = []
        key = False
        while position < len(sample):
            if len(sample) - position < self.length_size:
                raise ProtocolError("nal_length")
            size = int.from_bytes(sample[position:position + self.length_size], "big")
            position += self.length_size
            if not 0 < size <= len(sample) - position:
                raise ProtocolError("nal_size")
            nal = sample[position:position + size]
            nal_type = nal[0] & 31
            if nal[0] & 128 or not 1 <= nal_type <= 23:
                raise ProtocolError("nal_type")
            key = key or nal_type == 5
            nals.append(START_CODE + nal)
            if len(nals) > 512:
                raise ProtocolError("nal_count")
            position += size
        encoded = b"".join(nals)
        if len(encoded) + len(self.config) > MAX_VIDEO_BYTES:
            raise ProtocolError("annexb_limit")
        return VideoFrame(self.width, self.height, config, encoded, pts, key)


def async_packet(name: str, clock: int = 1, payload: bytes = b"") -> bytes:
    return atom("asyn", struct.pack("<QI", clock, fourcc(name)) + payload)


def reply(correlation: int, payload: bytes) -> bytes:
    return atom("rply", struct.pack("<QI", correlation, 0) + payload)


class QuickTimeProtocol:
    def __init__(self):
        self.video = VideoParser()
        self.need_clock: int | None = None
        self.clock_at = time.monotonic_ns()
        self.stopping = False
        self.released = False

    def receive(self, packet: bytes) -> tuple[list[bytes], VideoFrame | None]:
        if len(packet) < 8 or len(packet) > MAX_USB_PACKET:
            raise ProtocolError("packet_header")
        size, kind = struct.unpack_from("<II", packet)
        if size != len(packet):
            raise ProtocolError("packet_length")
        if kind == fourcc("ping"):
            if size != 16:
                raise ProtocolError("ping_size")
            return [atom("ping", struct.pack("<Q", 1 << 32))], None
        if kind == fourcc("rply"):
            return [], None
        if kind not in {fourcc("asyn"), fourcc("sync")} or size < 20:
            raise ProtocolError("packet_kind")
        clock, subtype = struct.unpack_from("<QI", packet, 8)
        if kind == fourcc("asyn"):
            if subtype == fourcc("rels"):
                self.released = True
            if subtype != fourcc("feed") or self.stopping:
                return [], None  # No audio request, playback, persistence or forwarding.
            if self.need_clock is None:
                raise ProtocolError("video_before_clock")
            frame = self.video.parse(packet[20:])
            return [async_packet("need", self.need_clock)], frame
        if size < 28:
            raise ProtocolError("sync_header")
        correlation = struct.unpack_from("<Q", packet, 20)[0]
        if subtype == fourcc("cwpa"):
            if size < 36:
                raise ProtocolError("cwpa_size")
            device_clock = struct.unpack_from("<Q", packet, 28)[0]
            # Omit DisplaySize to request native geometry. Do NOT advertise HEVC:
            # our existing Electron decoder consumes H.264. No HPA1/audio request.
            request = async_packet("hpd1", payload=encode_dict({"Valeria": True, "HEVCDecoderSupports444": False}))
            return [request, request, reply(correlation, struct.pack("<Q", (device_clock + 1000) & ((1 << 64) - 1)))], None
        if subtype == fourcc("cvrp"):
            if size < 36:
                raise ProtocolError("cvrp_size")
            self.need_clock = struct.unpack_from("<Q", packet, 28)[0]
            return [async_packet("need", self.need_clock), reply(correlation, struct.pack("<Q", (self.need_clock + 0x1000AF) & ((1 << 64) - 1)))], None
        if subtype == fourcc("clok"):
            self.clock_at = time.monotonic_ns()
            payload = struct.pack("<Q", (clock + 0x10000) & ((1 << 64) - 1))
        elif subtype == fourcc("time"):
            payload = struct.pack("<qIIq", time.monotonic_ns() - self.clock_at, 1_000_000_000, 1, 0)
        elif subtype == fourcc("afmt"):
            payload = encode_dict({"Error": 0})
        elif subtype == fourcc("skew"):
            payload = struct.pack("<d", 48000.0)
        elif subtype in {fourcc("go! "), fourcc("stop")}:
            if subtype == fourcc("stop"):
                self.stopping = True
            payload = struct.pack("<I", 0)
        else:
            raise ProtocolError("sync_unknown")
        return [reply(correlation, payload)], None

    def stop_packet(self) -> bytes:
        self.stopping = True
        return async_packet("hpd0")

"""投屏视频流无重编码 MP4 封装器与 MJPEG 兜底录屏器。

设计目标：
- H.264（Android scrcpy / macOS iPhone / Windows QuickTime）与 HEVC（Windows CoreDevice iPhone）
  直接复用已采集的编码帧做 ISO BMFF MP4（avc1 / hvc1）流式写盘，0% 重编码 CPU 开销；
- 按真实单调时钟记录可变帧率（VFR）stts 帧时长，并用当前 GOP 预热首帧，保证静态画面录屏
  同样从第 0 秒立即可见、停顿时长 1:1 还原；
- 采集线程只向有界队列投递字节，磁盘写入在独立后台线程完成，不阻塞实时投屏显示；
- 单次录屏严格限制最大体积（500 MiB）与最大时长（30 分钟），超限或屏幕旋转改变分辨率时
  自动安全收尾生成合法 MP4，绝不留下半截损坏文件或孤儿进程。
"""
from __future__ import annotations

import os
import queue
import re
import shutil
import struct
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

from mirror import MirrorError, _CREATION_FLAGS

KEY_FLAG = 1 << 62
MP4_TIMESCALE = 90_000
MVHD_TIMESCALE = 1_000
MIN_SAMPLE_TICKS = 45  # 90kHz 下约 0.5ms，确保 stts delta 严格为正整数
FINAL_FRAME_MIN_TICKS = 1_500  # 尾帧保底约 16.7ms
MAX_RECORDING_BYTES = 500 * 1024 * 1024
MAX_RECORDING_SECONDS = 30 * 60.0
MAX_QUEUE_PACKETS = 240
MAX_MOOV_HEADROOM_BYTES = 4 * 1024 * 1024

_UNITY_MATRIX = struct.pack(
    ">9I",
    0x00010000, 0, 0,
    0, 0x00010000, 0,
    0, 0, 0x40000000,
)


def annexb_nals(data: bytes) -> list[bytes]:
    return [part for part in re.split(b"\x00\x00\x00?\x01", data) if part]


def _rbsp(payload: bytes) -> bytes:
    return payload.replace(b"\x00\x00\x03", b"\x00\x00")


class _BitReader:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def read(self, count: int = 1) -> int:
        value = 0
        total_bits = len(self.data) * 8
        for _ in range(count):
            if self.pos >= total_bits:
                raise ValueError("truncated bitstream")
            value = (value << 1) | ((self.data[self.pos >> 3] >> (7 - (self.pos & 7))) & 1)
            self.pos += 1
        return value

    def ue(self) -> int:
        zeros = 0
        while self.read(1) == 0:
            zeros += 1
            if zeros > 31:
                raise ValueError("invalid exp-golomb")
        return (1 << zeros) - 1 + self.read(zeros)


def _box(fourcc: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), fourcc) + payload


def _full_box(fourcc: bytes, version: int, flags: int, payload: bytes) -> bytes:
    version_flags = ((version & 0xFF) << 24) | (flags & 0xFFFFFF)
    return struct.pack(">I4sI", 12 + len(payload), fourcc, version_flags) + payload


def _parse_h264_high_profile_fields(sps: bytes) -> tuple[int, int, int]:
    """从 H.264 SPS 读取 chroma_format_idc 与 bit_depth_minus8；异常时回退 4:2:0 8-bit。"""
    try:
        bits = _BitReader(_rbsp(sps[1:]))
        bits.read(8)  # profile_idc
        bits.read(16)  # constraint flags + level_idc
        bits.ue()  # seq_parameter_set_id
        chroma = bits.ue()
        if chroma == 3:
            bits.read(1)
        bit_luma = bits.ue()
        bit_chroma = bits.ue()
        return chroma & 0x03, bit_luma & 0x07, bit_chroma & 0x07
    except (ValueError, IndexError):
        return 1, 0, 0


def build_avcc(config_annexb: bytes) -> bytes:
    """按 ISO/IEC 14496-15 §5.3.3.1 构造 AVCDecoderConfigurationRecord。"""
    sps_list: list[bytes] = []
    pps_list: list[bytes] = []
    for nal in annexb_nals(config_annexb):
        if not nal:
            continue
        nal_type = nal[0] & 0x1F
        if nal_type == 7 and len(nal) >= 4 and nal not in sps_list:
            sps_list.append(nal)
        elif nal_type == 8 and len(nal) >= 1 and nal not in pps_list:
            pps_list.append(nal)
    if not sps_list or not pps_list:
        raise MirrorError("缺少 H.264 参数集，无法生成 MP4 视频头。")
    sps0 = sps_list[0]
    out = bytearray([
        1,
        sps0[1],
        sps0[2],
        sps0[3],
        0xFF,  # 4-byte NALU length prefix
        0xE0 | (len(sps_list) & 0x1F),
    ])
    for sps in sps_list:
        out.extend(struct.pack(">H", len(sps)))
        out.extend(sps)
    out.append(len(pps_list) & 0xFF)
    for pps in pps_list:
        out.extend(struct.pack(">H", len(pps)))
        out.extend(pps)
    if sps0[1] in {100, 110, 122, 144}:
        chroma, bit_luma, bit_chroma = _parse_h264_high_profile_fields(sps0)
        out.extend([0xFC | chroma, 0xF8 | bit_luma, 0xF8 | bit_chroma, 0x00])
    return bytes(out)


def _parse_hevc_sps_color_fields(rbsp: bytes) -> tuple[int, int, int]:
    """从 HEVC SPS RBSP 读取 chroma_format_idc 与 bit_depth_minus8；异常时回退 4:2:0 8-bit。"""
    try:
        bits = _BitReader(rbsp)
        bits.read(4)  # sps_video_parameter_set_id
        max_sub = bits.read(3)
        bits.read(1)  # sps_temporal_id_nesting_flag
        for _ in range(3):
            bits.read(32)
        sub_profile = [bits.read(1) for _ in range(max_sub)]
        sub_level = [bits.read(1) for _ in range(max_sub)]
        if max_sub > 0:
            for _ in range(max_sub, 8):
                bits.read(2)
        for idx in range(max_sub):
            if sub_profile[idx]:
                bits.read(32)
                bits.read(32)
                bits.read(24)
            if sub_level[idx]:
                bits.read(8)
        bits.ue()  # sps_seq_parameter_set_id
        chroma = bits.ue()
        if chroma == 3:
            bits.read(1)
        bits.ue()  # pic_width_in_luma_samples
        bits.ue()  # pic_height_in_luma_samples
        if bits.read(1):  # conformance_window_flag
            for _ in range(4):
                bits.ue()
        bit_luma = bits.ue()
        bit_chroma = bits.ue()
        return chroma & 0x03, bit_luma & 0x07, bit_chroma & 0x07
    except (ValueError, IndexError):
        return 1, 0, 0


def build_hvcc(config_annexb: bytes) -> bytes:
    """按 ISO/IEC 14496-15 §8.3.3.1 构造 hvc1 兼容的 HEVCDecoderConfigurationRecord。"""
    vps_list: list[bytes] = []
    sps_list: list[bytes] = []
    pps_list: list[bytes] = []
    for nal in annexb_nals(config_annexb):
        if len(nal) < 2:
            continue
        nal_type = (nal[0] >> 1) & 0x3F
        if nal_type == 32 and nal not in vps_list:
            vps_list.append(nal)
        elif nal_type == 33 and nal not in sps_list:
            sps_list.append(nal)
        elif nal_type == 34 and nal not in pps_list:
            pps_list.append(nal)
    if not vps_list or not sps_list or not pps_list:
        raise MirrorError("缺少 HEVC 参数集，无法生成 MP4 视频头。")
    sps_rbsp = _rbsp(sps_list[0][2:])
    if len(sps_rbsp) < 13:
        raise MirrorError("HEVC SPS 数据不完整，无法生成 MP4 视频头。")
    max_sub_layers_minus1 = (sps_rbsp[0] >> 1) & 0x07
    temporal_id_nested = sps_rbsp[0] & 0x01
    ptl = sps_rbsp[1:13]
    chroma, bit_luma, bit_chroma = _parse_hevc_sps_color_fields(sps_rbsp)

    out = bytearray([1, ptl[0]])
    out.extend(ptl[1:12])
    out.extend([
        0xF0, 0x00,  # min_spatial_segmentation_idc = 0
        0xFC,        # parallelismType = 0
        0xFC | chroma,
        0xF8 | bit_luma,
        0xF8 | bit_chroma,
        0x00, 0x00,  # avgFrameRate = 0 (VFR)
        (((max_sub_layers_minus1 + 1) & 0x07) << 3) | ((temporal_id_nested & 0x01) << 2) | 0x03,
        3,           # VPS / SPS / PPS arrays
    ])
    for nal_type, nals in ((32, vps_list), (33, sps_list), (34, pps_list)):
        # hvc1 要求 array_completeness=1（0x80），供 macOS QuickTime 原生硬解。
        out.append(0x80 | nal_type)
        out.extend(struct.pack(">H", len(nals)))
        for nal in nals:
            out.extend(struct.pack(">H", len(nal)))
            out.extend(nal)
    return bytes(out)


def extract_mp4_sample(codec: str, flags: int, annexb_data: bytes) -> tuple[bytes, bool, bytes]:
    """将 Annex-B 访问单元转为 4 字节长度前缀的 MP4 样本载荷，并分离内联参数集。"""
    kept: list[bytes] = []
    inline_config: list[bytes] = []
    has_vcl = False
    is_key = bool(flags & KEY_FLAG)
    if codec == "hevc":
        for nal in annexb_nals(annexb_data):
            if len(nal) < 2:
                continue
            nal_type = (nal[0] >> 1) & 0x3F
            if nal_type in {32, 33, 34}:
                inline_config.append(b"\x00\x00\x00\x01" + nal)
                continue
            if nal_type in {35, 38}:
                continue
            if 0 <= nal_type <= 31:
                has_vcl = True
                if 16 <= nal_type <= 21:
                    is_key = True
            kept.append(nal)
    else:
        for nal in annexb_nals(annexb_data):
            if not nal:
                continue
            nal_type = nal[0] & 0x1F
            if nal_type in {7, 8}:
                inline_config.append(b"\x00\x00\x00\x01" + nal)
                continue
            if nal_type in {9, 12}:
                continue
            if 1 <= nal_type <= 5:
                has_vcl = True
                if nal_type == 5:
                    is_key = True
            kept.append(nal)
    if not has_vcl or not kept:
        return b"", False, b"".join(inline_config)
    sample = b"".join(struct.pack(">I", len(nal)) + nal for nal in kept)
    return sample, is_key, b"".join(inline_config)


def _compress_stts(deltas: list[int]) -> list[tuple[int, int]]:
    if not deltas:
        return []
    runs: list[tuple[int, int]] = []
    current = deltas[0]
    count = 1
    for delta in deltas[1:]:
        if delta == current:
            count += 1
        else:
            runs.append((count, current))
            current = delta
            count = 1
    runs.append((count, current))
    return runs


def build_moov_box(
    *,
    codec: str,
    config_record: bytes,
    width: int,
    height: int,
    mdat_data_offset: int,
    sample_sizes: list[int],
    sample_deltas: list[int],
    sync_samples: list[int],
) -> bytes:
    """生成单视频轨 ISO BMFF moov 盒（兼容 QuickTime / Windows / Chrome / 微信 / 飞书）。"""
    total_ticks = sum(sample_deltas)
    movie_duration_ms = max(1, int(round(total_ticks * MVHD_TIMESCALE / MP4_TIMESCALE)))

    entry_fourcc = b"hvc1" if codec == "hevc" else b"avc1"
    cfg_fourcc = b"hvcC" if codec == "hevc" else b"avcC"
    visual_header = (
        b"\x00" * 6
        + struct.pack(">H", 1)
        + b"\x00" * 16
        + struct.pack(">HHIIIH", width, height, 0x00480000, 0x00480000, 0, 1)
        + (b"\x00" * 32)
        + struct.pack(">Hh", 0x0018, -1)
    )
    pasp = _box(b"pasp", struct.pack(">II", 1, 1))
    sample_entry = _box(entry_fourcc, visual_header + _box(cfg_fourcc, config_record) + pasp)
    stsd = _full_box(b"stsd", 0, 0, struct.pack(">I", 1) + sample_entry)

    stts_runs = _compress_stts(sample_deltas)
    stts_body = struct.pack(">I", len(stts_runs)) + b"".join(
        struct.pack(">II", count, delta) for count, delta in stts_runs
    )
    stts = _full_box(b"stts", 0, 0, stts_body)

    stss_body = struct.pack(">I", len(sync_samples)) + b"".join(
        struct.pack(">I", index) for index in sync_samples
    )
    stss = _full_box(b"stss", 0, 0, stss_body)

    stsc = _full_box(b"stsc", 0, 0, struct.pack(">IIII", 1, 1, len(sample_sizes), 1))
    stsz_body = struct.pack(">II", 0, len(sample_sizes)) + b"".join(
        struct.pack(">I", size) for size in sample_sizes
    )
    stsz = _full_box(b"stsz", 0, 0, stsz_body)
    co64 = _full_box(b"co64", 0, 0, struct.pack(">IQ", 1, mdat_data_offset))

    stbl = _box(b"stbl", stsd + stts + stss + stsc + stsz + co64)
    vmhd = _full_box(b"vmhd", 0, 1, struct.pack(">HHHH", 0, 0, 0, 0))
    dref = _full_box(b"dref", 0, 0, struct.pack(">I", 1) + _full_box(b"url ", 0, 1, b""))
    dinf = _box(b"dinf", dref)
    minf = _box(b"minf", vmhd + dinf + stbl)

    if total_ticks < (1 << 32):
        mdhd = _full_box(b"mdhd", 0, 0, struct.pack(">IIIIHH", 0, 0, MP4_TIMESCALE, total_ticks, 0x55C4, 0))
    else:
        mdhd = _full_box(b"mdhd", 1, 0, struct.pack(">QQIQHH", 0, 0, MP4_TIMESCALE, total_ticks, 0x55C4, 0))
    hdlr = _full_box(b"hdlr", 0, 0, struct.pack(">I4s12x", 0, b"vide") + b"VideoHandler\x00")
    mdia = _box(b"mdia", mdhd + hdlr + minf)

    tkhd_payload = (
        struct.pack(">IIIII8xhhhh", 0, 0, 1, 0, movie_duration_ms, 0, 0, 0, 0)
        + _UNITY_MATRIX
        + struct.pack(">II", width << 16, height << 16)
    )
    tkhd = _full_box(b"tkhd", 0, 0x000003, tkhd_payload)
    elst = _full_box(b"elst", 0, 0, struct.pack(">IIIhh", 1, movie_duration_ms, 0, 1, 0))
    edts = _box(b"edts", elst)
    trak = _box(b"trak", tkhd + edts + mdia)

    mvhd_payload = (
        struct.pack(">IIIIih10x", 0, 0, MVHD_TIMESCALE, movie_duration_ms, 0x00010000, 0x0100)
        + _UNITY_MATRIX
        + (b"\x00" * 24)
        + struct.pack(">I", 2)
    )
    mvhd = _full_box(b"mvhd", 0, 0, mvhd_payload)
    return _box(b"moov", mvhd + trak)


class Mp4StreamRecorder:
    """异步流式写入 H.264 / HEVC 编码包到标准 .mp4 文件。"""

    def __init__(
        self,
        *,
        recording_id: str,
        target_path: Path,
        codec: str,
        config: bytes,
        initial_gop: list[bytes],
        width: int | None,
        height: int | None,
        max_bytes: int = MAX_RECORDING_BYTES,
        max_seconds: float = MAX_RECORDING_SECONDS,
        dimensions_parser: Callable[[bytes], tuple[int, int] | None] | None = None,
        on_auto_stop: Callable[[dict], None] | None = None,
    ) -> None:
        if codec not in {"h264", "hevc"}:
            raise MirrorError("不支持的录屏编码格式。")
        self.recording_id = recording_id
        self.target_path = target_path
        self.codec = codec
        self._config = config
        self._dimensions_parser = dimensions_parser
        self._on_auto_stop = on_auto_stop
        self._max_payload_bytes = max(64 * 1024, max_bytes - MAX_MOOV_HEADROOM_BYTES)
        self._max_seconds = max(1.0, float(max_seconds))

        if (not width or not height) and config and dimensions_parser is not None:
            parsed = dimensions_parser(config)
            if parsed:
                width, height = parsed
        self._width = int(width or 0)
        self._height = int(height or 0)

        self._lock = threading.Lock()
        self._queue: queue.Queue[tuple[str, object] | None] = queue.Queue(maxsize=MAX_QUEUE_PACKETS)
        self._started_at = time.monotonic()
        self._stopped_at: float | None = None
        self._active = True
        self._aborted = False
        self._waiting_key = True
        self._mdat_bytes = 0
        self._sample_sizes: list[int] = []
        self._sample_ticks: list[int] = []
        self._sync_samples: list[int] = []
        self._auto_stop_reason: str | None = None
        self._error: str | None = None
        self._result: dict | None = None

        target_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(target_path.parent, 0o700)
        except OSError:
            pass
        fd = os.open(target_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        self._file = os.fdopen(fd, "wb", buffering=262144)

        brands = [b"mp42", b"isom", b"iso2", b"hvc1" if codec == "hevc" else b"avc1", b"mp41"]
        ftyp = _box(b"ftyp", b"mp42" + struct.pack(">I", 0) + b"".join(brands))
        self._ftyp_len = len(ftyp)
        self._mdat_data_offset = self._ftyp_len + 16
        self._file.write(ftyp)
        self._file.write(struct.pack(">I4sQ", 1, b"mdat", 0))

        for packet in initial_gop:
            if len(packet) <= 12:
                continue
            pkt_flags, pkt_len = struct.unpack(">QI", packet[:12])
            payload = packet[12 : 12 + pkt_len]
            try:
                self._queue.put_nowait(("seed", (pkt_flags, payload)))
            except queue.Full:
                break

        self._worker = threading.Thread(
            target=self._writer_loop,
            name="pmd-mirror-rec",
            daemon=True,
        )
        self._worker.start()

    @property
    def active(self) -> bool:
        with self._lock:
            return self._active

    def status(self) -> dict:
        with self._lock:
            now = self._stopped_at if self._stopped_at is not None else time.monotonic()
            duration_ms = max(0, int(round((now - self._started_at) * 1000.0)))
            return {
                "active": self._active,
                "recordingId": self.recording_id,
                "durationMs": duration_ms,
                "bytes": self._ftyp_len + 16 + self._mdat_bytes if self._mdat_bytes > 0 else 0,
            }

    def on_config(self, config: bytes, width: int | None, height: int | None) -> None:
        with self._lock:
            if not self._active:
                return
        try:
            self._queue.put_nowait(("config", (config, int(width or 0), int(height or 0))))
        except queue.Full:
            pass

    def offer(self, flags: int, data: bytes, now_monotonic: float | None = None) -> None:
        with self._lock:
            if not self._active:
                return
        stamp = time.monotonic() if now_monotonic is None else now_monotonic
        try:
            self._queue.put_nowait(("frame", (flags, data, stamp)))
        except queue.Full:
            # 磁盘极端繁忙导致队列满时，下次等关键帧恢复，避免 P 帧花屏或阻塞实时投屏。
            with self._lock:
                self._waiting_key = True

    def stop(self) -> dict:
        with self._lock:
            if self._aborted:
                raise MirrorError("录屏已取消。")
            if self._result is not None:
                return dict(self._result)
            if self._active:
                self._active = False
                self._stopped_at = time.monotonic()
        self._enqueue_stop()
        self._worker.join(timeout=5.0)
        with self._lock:
            if self._error:
                raise MirrorError(self._error)
            if self._result is None:
                raise MirrorError("录屏文件尚未完成收尾，请重试。")
            return dict(self._result)

    def abort(self) -> None:
        with self._lock:
            self._aborted = True
            self._active = False
            if self._stopped_at is None:
                self._stopped_at = time.monotonic()
        self._enqueue_stop()
        self._worker.join(timeout=2.0)
        try:
            self.target_path.unlink(missing_ok=True)
        except OSError:
            pass

    def _enqueue_stop(self) -> None:
        while True:
            try:
                self._queue.put_nowait(None)
                return
            except queue.Full:
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    return

    def _writer_loop(self) -> None:
        auto_result: dict | None = None
        try:
            while True:
                item = self._queue.get()
                if item is None:
                    break
                with self._lock:
                    if self._aborted:
                        break
                kind, payload = item
                if kind == "config":
                    cfg_bytes, new_w, new_h = payload  # type: ignore[misc]
                    if not self._sample_sizes:
                        self._config = cfg_bytes
                        if new_w > 0 and new_h > 0:
                            self._width, self._height = new_w, new_h
                    elif (
                        new_w > 0
                        and new_h > 0
                        and (self._width, self._height) != (new_w, new_h)
                    ):
                        # 手机横竖屏切换改变画面尺寸：立即按原画幅完整收尾，不生成拉伸变形的 MP4。
                        with self._lock:
                            self._auto_stop_reason = "rotation"
                            self._active = False
                            self._stopped_at = time.monotonic()
                        break
                    continue

                if kind == "seed":
                    flags, annexb = payload  # type: ignore[misc]
                    sample, is_key, inline_cfg = extract_mp4_sample(self.codec, flags, annexb)
                    if inline_cfg and not self._config:
                        self._config = inline_cfg
                    if not sample:
                        continue
                    if not self._sample_sizes and not is_key:
                        continue
                    tick = len(self._sample_ticks) * MIN_SAMPLE_TICKS
                    self._write_sample(sample, is_key, tick)
                    continue

                if kind == "frame":
                    flags, annexb, stamp = payload  # type: ignore[misc]
                    elapsed = max(0.0, float(stamp) - self._started_at)
                    if elapsed >= self._max_seconds and self._sample_sizes:
                        with self._lock:
                            self._auto_stop_reason = "duration_limit"
                            self._active = False
                            self._stopped_at = float(stamp)
                        break
                    sample, is_key, inline_cfg = extract_mp4_sample(self.codec, flags, annexb)
                    if inline_cfg and not self._config:
                        self._config = inline_cfg
                    if not sample:
                        continue
                    with self._lock:
                        waiting_key = self._waiting_key
                    if waiting_key or not self._sample_sizes:
                        if not is_key:
                            continue
                        with self._lock:
                            self._waiting_key = False
                    if self._mdat_bytes + len(sample) > self._max_payload_bytes and self._sample_sizes:
                        with self._lock:
                            self._auto_stop_reason = "size_limit"
                            self._active = False
                            self._stopped_at = float(stamp)
                        break
                    target_tick = int(round(elapsed * MP4_TIMESCALE))
                    prev_tick = self._sample_ticks[-1] if self._sample_ticks else -MIN_SAMPLE_TICKS
                    tick = max(prev_tick + MIN_SAMPLE_TICKS, target_tick)
                    self._write_sample(sample, is_key, tick)

            with self._lock:
                aborted = self._aborted
                stopped_at = self._stopped_at or time.monotonic()
                auto_reason = self._auto_stop_reason

            if aborted:
                self._close_and_unlink()
                return

            finalized = self._finalize_mp4(stopped_at, auto_reason)
            with self._lock:
                self._result = finalized
                if auto_reason is not None:
                    auto_result = dict(finalized)
        except Exception as exc:  # noqa: BLE001
            self._close_and_unlink()
            msg = str(exc).strip() if isinstance(exc, MirrorError) else "写入录屏文件失败。"
            with self._lock:
                self._active = False
                self._error = msg
        finally:
            try:
                self._file.close()
            except OSError:
                pass

        if auto_result is not None and self._on_auto_stop is not None:
            try:
                self._on_auto_stop(auto_result)
            except Exception:  # noqa: BLE001
                pass

    def _write_sample(self, sample: bytes, is_key: bool, tick: int) -> None:
        self._file.write(sample)
        with self._lock:
            self._mdat_bytes += len(sample)
            self._sample_sizes.append(len(sample))
            self._sample_ticks.append(tick)
            if is_key:
                self._sync_samples.append(len(self._sample_sizes))
            self._waiting_key = False

    def _finalize_mp4(self, stopped_at: float, auto_reason: str | None) -> dict:
        if not self._sample_sizes:
            self._close_and_unlink()
            raise MirrorError("录屏时间过短，尚未捕获到有效画面帧。")
        if (self._width <= 0 or self._height <= 0) and self._config and self._dimensions_parser is not None:
            parsed = self._dimensions_parser(self._config)
            if parsed:
                self._width, self._height = parsed
        if self._width <= 0 or self._height <= 0:
            self._close_and_unlink()
            raise MirrorError("无法识别投屏画面分辨率，录屏失败。")

        config_record = (
            build_hvcc(self._config) if self.codec == "hevc" else build_avcc(self._config)
        )
        end_tick = max(
            self._sample_ticks[-1] + FINAL_FRAME_MIN_TICKS,
            int(round(max(0.0, stopped_at - self._started_at) * MP4_TIMESCALE)),
        )
        deltas: list[int] = []
        for idx, tick in enumerate(self._sample_ticks):
            next_tick = self._sample_ticks[idx + 1] if idx + 1 < len(self._sample_ticks) else end_tick
            deltas.append(max(MIN_SAMPLE_TICKS, next_tick - tick))

        mdat_total_size = 16 + self._mdat_bytes
        moov = build_moov_box(
            codec=self.codec,
            config_record=config_record,
            width=self._width,
            height=self._height,
            mdat_data_offset=self._mdat_data_offset,
            sample_sizes=self._sample_sizes,
            sample_deltas=deltas,
            sync_samples=self._sync_samples or [1],
        )
        self._file.seek(self._ftyp_len + 8)
        self._file.write(struct.pack(">Q", mdat_total_size))
        self._file.seek(self._ftyp_len + mdat_total_size)
        self._file.write(moov)
        self._file.flush()
        self._file.close()

        total_size = int(self.target_path.stat().st_size)
        duration_ms = max(1, int(round(sum(deltas) * 1000.0 / MP4_TIMESCALE)))
        return {
            "token": self.recording_id,
            "path": str(self.target_path),
            "size": total_size,
            "durationMs": duration_ms,
            "width": self._width,
            "height": self._height,
            "frames": len(self._sample_sizes),
            "codec": self.codec,
            "autoStopReason": auto_reason,
        }

    def _close_and_unlink(self) -> None:
        try:
            self._file.close()
        except OSError:
            pass
        try:
            self.target_path.unlink(missing_ok=True)
        except OSError:
            pass


class MjpegFfmpegRecorder:
    """MJPEG 兼容通道的后备录屏器：通过内置 ffmpeg 封装为 H.264 .mp4。"""

    def __init__(
        self,
        *,
        recording_id: str,
        target_path: Path,
        ffmpeg_path: str | None,
        initial_jpeg: bytes | None,
        width: int | None,
        height: int | None,
    ) -> None:
        resolved_ffmpeg = ffmpeg_path or shutil.which("ffmpeg")
        if not resolved_ffmpeg:
            raise MirrorError("未找到 ffmpeg，当前兼容通道暂不支持录屏。")
        self.recording_id = recording_id
        self.target_path = target_path
        self.codec = "mjpeg-h264"
        self._width = int(width or 0)
        self._height = int(height or 0)
        self._lock = threading.Lock()
        self._started_at = time.monotonic()
        self._stopped_at: float | None = None
        self._active = True
        self._aborted = False
        self._frames = 0
        self._input_bytes = 0
        self._last_jpeg = initial_jpeg
        self._error: str | None = None
        self._result: dict | None = None
        self._queue: queue.Queue[bytes | None] = queue.Queue(maxsize=8)

        target_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(target_path.parent, 0o700)
        except OSError:
            pass
        fd = os.open(target_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)

        cmd = [
            resolved_ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-use_wallclock_as_timestamps",
            "1",
            "-f",
            "mjpeg",
            "-i",
            "pipe:0",
            "-vf",
            "pad=ceil(iw/2)*2:ceil(ih/2)*2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-crf",
            "21",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(target_path),
        ]
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                creationflags=_CREATION_FLAGS,
            )
        except OSError as exc:
            target_path.unlink(missing_ok=True)
            raise MirrorError("无法启动录屏编码进程。") from exc

        if initial_jpeg:
            self._queue.put_nowait(initial_jpeg)
        self._worker = threading.Thread(
            target=self._writer_loop,
            name="pmd-mjpeg-rec",
            daemon=True,
        )
        self._worker.start()

    @property
    def active(self) -> bool:
        with self._lock:
            return self._active

    def status(self) -> dict:
        with self._lock:
            now = self._stopped_at if self._stopped_at is not None else time.monotonic()
            size = 0
            try:
                if self.target_path.is_file():
                    size = int(self.target_path.stat().st_size)
            except OSError:
                size = 0
            return {
                "active": self._active,
                "recordingId": self.recording_id,
                "durationMs": max(0, int(round((now - self._started_at) * 1000.0))),
                "bytes": size,
            }

    def offer_jpeg(self, jpeg: bytes, width: int | None = None, height: int | None = None) -> None:
        with self._lock:
            if not self._active:
                return
            self._last_jpeg = jpeg
            if width and height:
                self._width, self._height = int(width), int(height)
        try:
            self._queue.put_nowait(jpeg)
        except queue.Full:
            pass

    def stop(self) -> dict:
        with self._lock:
            if self._aborted:
                raise MirrorError("录屏已取消。")
            if self._result is not None:
                return dict(self._result)
            if self._active:
                self._active = False
                self._stopped_at = time.monotonic()
        while True:
            try:
                self._queue.put_nowait(None)
                break
            except queue.Full:
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    break
        self._worker.join(timeout=8.0)
        with self._lock:
            if self._error:
                raise MirrorError(self._error)
            if self._result is None:
                raise MirrorError("录屏文件尚未完成收尾，请重试。")
            return dict(self._result)

    def abort(self) -> None:
        with self._lock:
            self._aborted = True
            self._active = False
        try:
            self._proc.kill()
        except OSError:
            pass
        while True:
            try:
                self._queue.put_nowait(None)
                break
            except queue.Full:
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    break
        self._worker.join(timeout=2.0)
        try:
            self.target_path.unlink(missing_ok=True)
        except OSError:
            pass

    def _writer_loop(self) -> None:
        stdin = self._proc.stdin
        try:
            while True:
                item = self._queue.get()
                if item is None:
                    break
                with self._lock:
                    if self._aborted:
                        break
                    if self._input_bytes + len(item) > MAX_RECORDING_BYTES:
                        self._active = False
                        self._stopped_at = time.monotonic()
                        break
                if stdin is not None:
                    stdin.write(item)
                    stdin.flush()
                with self._lock:
                    self._frames += 1
                    self._input_bytes += len(item)

            with self._lock:
                aborted = self._aborted
                frames = self._frames
                last_jpeg = self._last_jpeg
                stopped_at = self._stopped_at or time.monotonic()

            if aborted:
                try:
                    self._proc.kill()
                except OSError:
                    pass
                self.target_path.unlink(missing_ok=True)
                return

            if frames == 1 and last_jpeg and stdin is not None:
                stdin.write(last_jpeg)
                stdin.flush()
                frames += 1
            if stdin is not None:
                try:
                    stdin.close()
                except OSError:
                    pass
            try:
                self._proc.wait(timeout=8.0)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                self._proc.wait(timeout=1.0)
                raise MirrorError("录屏收尾超时。")
            if self._proc.returncode != 0 or frames == 0 or not self.target_path.is_file():
                raise MirrorError("录屏编码失败，请重试。")
            size = int(self.target_path.stat().st_size)
            if size <= 0 or size > MAX_RECORDING_BYTES:
                raise MirrorError("录屏文件大小异常。")
            duration_ms = max(1, int(round(max(0.1, stopped_at - self._started_at) * 1000.0)))
            with self._lock:
                self._result = {
                    "token": self.recording_id,
                    "path": str(self.target_path),
                    "size": size,
                    "durationMs": duration_ms,
                    "width": self._width or None,
                    "height": self._height or None,
                    "frames": frames,
                    "codec": "h264",
                    "autoStopReason": None,
                }
        except Exception as exc:  # noqa: BLE001
            try:
                self._proc.kill()
            except OSError:
                pass
            try:
                self.target_path.unlink(missing_ok=True)
            except OSError:
                pass
            msg = str(exc).strip() if isinstance(exc, MirrorError) else "写入录屏文件失败。"
            with self._lock:
                self._active = False
                self._error = msg
        finally:
            if self._proc.stderr is not None:
                try:
                    self._proc.stderr.close()
                except OSError:
                    pass

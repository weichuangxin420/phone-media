"""Android 免 adb push 的 screenrecord 原始 H.264 投屏通道（三级架构第 2 级）。

当 Windows 终端环境或安全策略导致 `adb push` 失败（如 WinError 590）而无法部署
scrcpy server 时，直接消费手机内置 `screenrecord --output-format h264 -` 输出的
Annex-B H.264 原始流，接入现有 `H264StreamSession` → Electron WebCodecs 硬件解码
与无损 MP4 录屏，避免旧 MJPEG 通道的 FFmpeg 软解与 JPEG 二次压缩。

设计约束：
- 零文件推送（不调用 `adb push` / `adb sync`），不安装手机 App；
- 控制通道走 ADB（`controlTransport="adb"`），不暴露 scrcpy 专属的剪贴板或音频；
- 支持 `native`、`1080p`、`720p` 短边对齐，支持旋转后重建采集进程；
- 启动失败或首帧超时时抛出 `MirrorError`，由 `MirrorManager` 回退至第 3 级 MJPEG。
"""
from __future__ import annotations

import os
import queue
import subprocess
import threading
import time
from typing import Callable

from h264_sps import rewrite_low_latency_config
from h264_transport import (
    CONFIG_FLAG,
    H264StreamSession,
    KEY_FLAG,
    MAX_PACKET_BYTES,
    PTS_MASK,
)
from mirror import (
    MirrorError,
    _CREATION_FLAGS,
    _log,
    _terminate_processes,
    normalize_quality,
)
from mirror_control import parse_android_size

# 首帧超时：现代 Android 实测约 0.25–0.4 s；设为 6 秒以便不支持原始 H.264 流或
# 静态画面不吐帧的老机型及时回退到带 screencap 兜底的第 3 级 MJPEG 通道。
SCREENRECORD_H264_FIRST_FRAME_TIMEOUT = 6.0
SCREENRECORD_BITRATES: dict[str, int] = {
    "native": 16_000_000,
    "1080p": 12_000_000,
    "720p": 8_000_000,
}
SCREENRECORD_SHORT_EDGES: dict[str, int] = {
    "1080p": 1080,
    "720p": 720,
}
READ_CHUNK_BYTES = 32 * 1024
# 静态画面（如锁屏/桌面静止）下 screenrecord 吐完当前帧后可能长达数秒不再写新字节；
# 管道持续静默超过该阈值说明当前缓冲里的最后一个 NAL 已完整到达，立即冲出以消除首帧/末帧卡顿。
IDLE_FLUSH_SECONDS = 0.08


def _find_start_code(buffer: bytes | bytearray, start: int = 0) -> tuple[int, int] | None:
    """查找下一个 Annex-B 起始码（00 00 01 或 00 00 00 01），返回 (起始位置, 长度)。"""
    pos = buffer.find(b"\x00\x00\x01", start)
    if pos < 0:
        return None
    if pos > start and buffer[pos - 1] == 0:
        return pos - 1, 4
    return pos, 3


def screenrecord_h264_size(
    quality: str,
    wm_size_output: str,
    rotation: int = 0,
) -> tuple[int, int] | None:
    """按短边规则计算 `screenrecord --size WxH`；native 不传 --size 保留原生分辨率。

    宽高均向下对齐到 8 的倍数且永不放大，与 `android_video.capture_max_size` 对齐；
    横屏（user_rotation 为 1 或 3）时交换宽高以匹配当前显示方向。
    """
    resolved = normalize_quality(quality)
    short_edge = SCREENRECORD_SHORT_EDGES.get(resolved)
    if short_edge is None:
        return None
    try:
        width, height = parse_android_size(wm_size_output)
    except Exception:
        return None
    if rotation % 2 == 1:
        width, height = height, width
    current_short = min(width, height)
    if current_short <= short_edge:
        target_w = max(8, (width // 8) * 8)
        target_h = max(8, (height // 8) * 8)
        return target_w, target_h
    scale = short_edge / current_short
    target_w = max(8, int(width * scale) // 8 * 8)
    target_h = max(8, int(height * scale) // 8 * 8)
    return target_w, target_h


def screenrecord_h264_command(
    adb: str,
    identifier: str,
    quality: str = "native",
    size: tuple[int, int] | None = None,
) -> list[str]:
    resolved = normalize_quality(quality)
    bitrate = SCREENRECORD_BITRATES.get(resolved, SCREENRECORD_BITRATES["native"])
    command = [
        adb,
        "-s",
        identifier,
        "exec-out",
        "screenrecord",
        "--time-limit",
        "0",
        "--bit-rate",
        str(bitrate),
    ]
    if size is not None:
        width, height = size
        if width > 0 and height > 0:
            command.extend(["--size", f"{int(width)}x{int(height)}"])
    command.extend(["--output-format", "h264", "-"])
    return command


class AnnexBAccessUnitAssembler:
    """增量解析 Annex-B H.264 字节流并组装成 (is_config, is_key, payload) 帧包。

    - 支持任意分片边界的 3/4 字节起始码；
    - 统一规范化为 4 字节起始码 `00 00 00 01`；
    - 识别 SPS(7)/PPS(8) 并经 `rewrite_low_latency_config` 输出配置包；
    - 按 ITU-T H.264 §7.3.3 的 `first_mb_in_slice == 0`（slice header 首比特为 1）
      区分新帧与多 slice 续帧，避免把单帧切碎。
    """

    def __init__(self, *, max_bytes: int = MAX_PACKET_BYTES) -> None:
        self._max_bytes = max_bytes
        self._buffer = bytearray()
        self._sps: bytes | None = None
        self._pps: bytes | None = None
        self._last_config: bytes | None = None
        self._config_dirty = False
        self._au_parts: list[bytes] = []
        self._au_bytes = 0
        self._au_has_vcl = False
        self._au_is_idr = False
        self.sps_low_latency_rewritten = False

    def feed(self, chunk: bytes) -> list[tuple[bool, bool, bytes]]:
        """喂入原始字节，返回本次完整解析出的 `(is_config, is_key, data)` 列表。"""
        if not chunk:
            return []
        self._buffer.extend(chunk)
        packets: list[tuple[bool, bool, bytes]] = []
        first = _find_start_code(self._buffer, 0)
        if first is None:
            if len(self._buffer) > self._max_bytes:
                raise MirrorError("Android H.264 视频流超出缓冲区上限。")
            # 保留尾部最多 3 个零字节，防止 00 00 00 01 被分片截断。
            if len(self._buffer) > 3:
                del self._buffer[:-3]
            return packets
        sc_pos, sc_len = first
        if sc_pos > 0:
            del self._buffer[:sc_pos]
        while True:
            nal_start = sc_len
            nxt = _find_start_code(self._buffer, nal_start)
            if nxt is None:
                if len(self._buffer) > self._max_bytes:
                    raise MirrorError("Android H.264 视频帧超出大小限制。")
                # 若缓冲头部已出现下一帧的 NAL 头（≥2 字节），立刻冲掉已完成的前一 AU，
                # 避免多等一整个帧周期（~33 ms）才输出上一帧。
                if self._au_has_vcl and len(self._buffer) >= nal_start + 2:
                    peek_type = self._buffer[nal_start] & 0x1F
                    peek_new_frame = peek_type in (6, 7, 8, 9) or (
                        peek_type in (1, 5) and bool(self._buffer[nal_start + 1] & 0x80)
                    )
                    if peek_new_frame:
                        self._flush_au(packets)
                break
            next_pos, next_len = nxt
            nal = bytes(self._buffer[nal_start:next_pos])
            del self._buffer[:next_pos]
            sc_len = next_len
            if nal:
                self._process_nal(nal, packets)
        return packets

    def has_pending_data(self) -> bool:
        return self._au_has_vcl or bool(self._buffer)

    def flush_idle(self) -> list[tuple[bool, bool, bytes]]:
        """管道短暂静默（静态画面）时冲出已完整到达的末尾帧，避免苦等下一帧起始码。"""
        packets: list[tuple[bool, bool, bytes]] = []
        first = _find_start_code(self._buffer, 0)
        if first is not None:
            sc_pos, sc_len = first
            nal = bytes(self._buffer[sc_pos + sc_len :])
            if nal:
                nal_type = nal[0] & 0x1F
                if nal_type in (1, 5, 6, 7, 8, 9):
                    self._buffer.clear()
                    self._process_nal(nal, packets)
        self._flush_au(packets)
        return packets

    def flush(self) -> list[tuple[bool, bool, bytes]]:
        """流结束时冲掉缓冲区里剩余的最后一个 NAL 与未发出的访问单元。"""
        packets: list[tuple[bool, bool, bytes]] = []
        first = _find_start_code(self._buffer, 0)
        if first is not None:
            sc_pos, sc_len = first
            nal = bytes(self._buffer[sc_pos + sc_len :])
            self._buffer.clear()
            if nal:
                self._process_nal(nal, packets)
        else:
            self._buffer.clear()
        self._flush_au(packets)
        return packets

    def _emit_config(self, packets: list[tuple[bool, bool, bytes]]) -> None:
        if not self._sps or not self._pps:
            return
        raw_config = self._sps + self._pps
        try:
            config, rewritten = rewrite_low_latency_config(raw_config)
            if rewritten:
                self.sps_low_latency_rewritten = True
        except Exception:
            config = raw_config
        self._config_dirty = False
        if config != self._last_config:
            self._last_config = config
            packets.append((True, False, config))

    def _flush_au(self, packets: list[tuple[bool, bool, bytes]]) -> None:
        if not self._au_has_vcl:
            return
        data = b"".join(self._au_parts)
        is_idr = self._au_is_idr
        self._au_parts.clear()
        self._au_bytes = 0
        self._au_has_vcl = False
        self._au_is_idr = False
        packets.append((False, is_idr, data))

    def _process_nal(self, nal: bytes, packets: list[tuple[bool, bool, bytes]]) -> None:
        nal_type = nal[0] & 0x1F
        framed = b"\x00\x00\x00\x01" + nal
        if nal_type == 7:  # SPS
            self._flush_au(packets)
            self._au_parts.clear()
            self._au_bytes = 0
            self._sps = framed
            self._config_dirty = True
            return
        if nal_type == 8:  # PPS
            self._flush_au(packets)
            self._au_parts.clear()
            self._au_bytes = 0
            self._pps = framed
            self._config_dirty = True
            self._emit_config(packets)
            return
        if nal_type == 9:  # AUD
            self._flush_au(packets)
            self._au_parts.clear()
            self._au_bytes = 0
            return
        if nal_type == 6:  # SEI
            self._flush_au(packets)
            if self._last_config is not None and self._au_bytes + len(framed) <= self._max_bytes:
                self._au_parts.append(framed)
                self._au_bytes += len(framed)
            return
        if nal_type in (1, 5):  # Non-IDR / IDR slice
            new_frame = len(nal) >= 2 and bool(nal[1] & 0x80)
            if self._au_has_vcl and new_frame:
                self._flush_au(packets)
            if self._config_dirty:
                self._emit_config(packets)
            if self._last_config is None:
                # 尚未收到 SPS+PPS，丢弃无法解码的残缺 VCL 切片。
                self._au_parts.clear()
                self._au_bytes = 0
                return
            if self._au_bytes + len(framed) > self._max_bytes:
                raise MirrorError("Android H.264 视频帧超出大小限制。")
            self._au_parts.append(framed)
            self._au_bytes += len(framed)
            self._au_has_vcl = True
            if nal_type == 5:
                self._au_is_idr = True


class AndroidScreenrecordH264Session(H264StreamSession):
    """Android 免推送 `screenrecord` 原始 H.264 会话（WebCodecs 硬件解码 + ADB 控制）。"""

    _stream_magic = H264StreamSession._stream_magic
    _codec_label = "screenrecord-h264"

    def __init__(
        self,
        *,
        first_frame_timeout: float = SCREENRECORD_H264_FIRST_FRAME_TIMEOUT,
        **kwargs,
    ) -> None:
        kwargs["audio"] = False
        super().__init__(**kwargs)
        self._first_frame_timeout = float(first_frame_timeout)
        self._adb: str | None = None
        self._capture_process: subprocess.Popen[bytes] | None = None
        self._capture_thread: threading.Thread | None = None
        self._capture_generation = 0
        self._capture_lock = threading.Lock()
        self._restart_requested = threading.Event()
        self._last_pts_us = 0
        self._stream_started_at = 0.0
        self._capture_spawned = False

    def start(self) -> dict:
        self._adb = self._resolve_tool("adb", self._adb_path)
        if not self._adb:
            raise MirrorError("没有找到 adb，无法启动 Android 投屏。")
        self._started = True
        self._stream_started_at = time.monotonic()
        self._start_http_server()
        self._capture_thread = threading.Thread(
            target=self._capture_loop,
            name="pmd-screenrecord-h264",
            daemon=True,
        )
        self._capture_thread.start()
        if not self._first_frame.wait(self._first_frame_timeout) or self._error or self._stop.is_set():
            error = self._error or "Android screenrecord H.264 首帧超时。"
            self.stop()
            raise MirrorError(error)
        result = self._session_payload(f"http://127.0.0.1:{self._port}/stream/{self.token}")
        result.update(transport="h264", controlTransport="adb", fps=30)
        self._log(
            "started kind=android backend=screenrecord-h264 transport=h264 control=adb quality=%s size=%sx%s"
            % (self.quality, self._width, self._height)
        )
        return result

    def status(self) -> dict:
        result = super().status()
        result["controlTransport"] = "adb"
        return result

    def restart_capture(self) -> bool:
        """旋转或画面重建时重启手机端 screenrecord，保持本机 HTTP 连接与客户端不断开。"""
        if not self.active:
            return False
        self._restart_requested.set()
        with self._capture_lock:
            self._capture_generation += 1
            proc = self._capture_process
        if proc is not None:
            _terminate_processes([proc], timeout=0.5)
        self._stop_remote_screenrecord()
        self._log("capture restart requested backend=screenrecord-h264 reason=rotate")
        return True

    def stop(self, reason: str = "") -> None:
        self._stop.set()
        self._restart_requested.clear()
        with self._capture_lock:
            proc = self._capture_process
            self._capture_process = None
            spawned = self._capture_spawned
            self._capture_spawned = False
        if proc is not None:
            _terminate_processes([proc], timeout=1.0)
        if spawned:
            self._stop_remote_screenrecord()
        thread = self._capture_thread
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=2.0)
        super().stop(reason)

    # ---------- 内部实现 ----------

    def _query_target_size(self) -> tuple[int, int] | None:
        if normalize_quality(self.quality) == "native" or not self._adb:
            return None
        try:
            size_proc = subprocess.run(
                [self._adb, "-s", self.identifier, "shell", "wm", "size"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=3.0,
                creationflags=_CREATION_FLAGS,
            )
            if size_proc.returncode != 0:
                return None
            rotation = 0
            rot_proc = subprocess.run(
                [self._adb, "-s", self.identifier, "shell", "settings", "get", "system", "user_rotation"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=2.0,
                creationflags=_CREATION_FLAGS,
            )
            if rot_proc.returncode == 0:
                try:
                    value = int(rot_proc.stdout.strip())
                    if value in (0, 1, 2, 3):
                        rotation = value
                except ValueError:
                    pass
            return screenrecord_h264_size(self.quality, size_proc.stdout, rotation=rotation)
        except (OSError, subprocess.SubprocessError):
            return None

    def _spawn_screenrecord(self, size: tuple[int, int] | None) -> subprocess.Popen[bytes]:
        assert self._adb is not None
        command = screenrecord_h264_command(self._adb, self.identifier, self.quality, size=size)
        return subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
            creationflags=_CREATION_FLAGS,
        )

    def _stop_remote_screenrecord(self) -> None:
        """向手机端 screenrecord 发送 SIGINT，避免管道关闭后短时间残留编码进程。"""
        if not self._adb:
            return
        try:
            subprocess.run(
                [
                    self._adb,
                    "-s",
                    self.identifier,
                    "shell",
                    "kill -2 $(pidof screenrecord) 2>/dev/null || pkill -2 -x screenrecord 2>/dev/null || true",
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=1.5,
                creationflags=_CREATION_FLAGS,
            )
        except (OSError, subprocess.SubprocessError):
            pass

    def _emit_assembler_packets(self, packets: list[tuple[bool, bool, bytes]]) -> None:
        for is_config, is_key, data in packets:
            if is_config:
                self._publish_packet(CONFIG_FLAG, data)
                continue
            now_us = int((time.monotonic() - self._stream_started_at) * 1_000_000)
            pts_us = max(self._last_pts_us + 1, now_us) & PTS_MASK
            self._last_pts_us = pts_us
            flags = (KEY_FLAG if is_key else 0) | pts_us
            self._publish_packet(flags, data)

    def _wake_display(self) -> None:
        """手机处于息屏/Dozing 状态时，screenrecord 会报 UNASSIGNED_LAYER_STACK；先唤醒屏幕一次。"""
        if not self._adb:
            return
        try:
            subprocess.run(
                [self._adb, "-s", self.identifier, "shell", "input", "keyevent", "KEYCODE_WAKEUP"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=3.0,
                creationflags=_CREATION_FLAGS,
            )
        except (OSError, subprocess.SubprocessError):
            pass

    def _capture_loop(self) -> None:
        size_fallback_tried = False
        wakeup_tried = False
        try:
            while not self._stop.is_set():
                self._restart_requested.clear()
                target_size = None if size_fallback_tried else self._query_target_size()
                try:
                    proc = self._spawn_screenrecord(target_size)
                except OSError as exc:
                    raise MirrorError("无法启动 ADB screenrecord 采集进程。") from exc
                with self._capture_lock:
                    if self._stop.is_set():
                        _terminate_processes([proc], timeout=0.5)
                        return
                    self._capture_process = proc
                    self._capture_spawned = True
                assembler = AnnexBAccessUnitAssembler()
                got_frame_in_run = False
                head_sample = bytearray()
                assert proc.stdout is not None
                chunk_queue: queue.Queue[bytes | None] = queue.Queue(maxsize=64)

                def _reader(stream=proc.stdout, out_q=chunk_queue) -> None:
                    try:
                        while not self._stop.is_set():
                            data = stream.read(READ_CHUNK_BYTES)
                            if not data:
                                break
                            out_q.put(data)
                    except (OSError, ValueError):
                        pass
                    finally:
                        try:
                            out_q.put(None)
                        except Exception:
                            pass

                reader_thread = threading.Thread(
                    target=_reader,
                    name="pmd-screenrecord-read",
                    daemon=True,
                )
                reader_thread.start()
                try:
                    while not self._stop.is_set():
                        try:
                            chunk = chunk_queue.get(timeout=IDLE_FLUSH_SECONDS)
                        except queue.Empty:
                            if assembler.has_pending_data():
                                idle_pkts = assembler.flush_idle()
                                if idle_pkts:
                                    if any(not cfg for cfg, _, _ in idle_pkts):
                                        got_frame_in_run = True
                                    self._emit_assembler_packets(idle_pkts)
                            continue
                        if chunk is None:
                            break
                        if not got_frame_in_run and len(head_sample) < 256:
                            head_sample.extend(chunk[: 256 - len(head_sample)])
                        packets = assembler.feed(chunk)
                        if packets:
                            if any(not cfg for cfg, _, _ in packets):
                                got_frame_in_run = True
                            self._emit_assembler_packets(packets)
                    if not self._stop.is_set():
                        tail = assembler.flush()
                        if tail:
                            if any(not cfg for cfg, _, _ in tail):
                                got_frame_in_run = True
                            self._emit_assembler_packets(tail)
                finally:
                    with self._capture_lock:
                        if self._capture_process is proc:
                            self._capture_process = None
                    _terminate_processes([proc], timeout=0.5)
                    reader_thread.join(timeout=0.5)

                if self._stop.is_set():
                    return
                if self._restart_requested.is_set():
                    # 旋转后稍微等待系统完成方向切换，再重启采集。
                    time.sleep(0.15)
                    continue
                if not got_frame_in_run and not self._first_frame.is_set():
                    if b"UNASSIGNED_LAYER_STACK" in head_sample:
                        if not wakeup_tried:
                            wakeup_tried = True
                            self._log("screenrecord-h264 display asleep (UNASSIGNED_LAYER_STACK), sending wakeup")
                            self._wake_display()
                            time.sleep(0.4)
                            continue
                        raise MirrorError("手机屏幕处于熄屏状态，请点亮手机后重试。")
                    if target_size is not None and not size_fallback_tried:
                        # 个别设备 AVC 编码器不接受自定义 --size：自动不带 --size 重试一次。
                        self._log(
                            "screenrecord-h264 size=%sx%s rejected, retrying native size"
                            % (target_size[0], target_size[1])
                        )
                        size_fallback_tried = True
                        continue
                if not got_frame_in_run:
                    raise MirrorError("手机 screenrecord 未输出有效 H.264 视频流。")
                # screenrecord 在画面旋转或 180 秒上限（不支持 --time-limit 0 的老机型）
                # 退出时自动续接；若连续 0 帧退出则上面已报错中止。
                self._log("screenrecord-h264 stream ended, restarting capture")
                time.sleep(0.1)
        except Exception as exc:  # noqa: BLE001
            if not self._stop.is_set():
                message = str(exc) if isinstance(exc, MirrorError) else "Android H.264 兼容投屏中断，请重新连接。"
                self._error = message
                self._log("failed phase=screenrecord-h264 class=%s msg=%s" % (type(exc).__name__, message))
                self._first_frame.set()
        finally:
            self._first_frame.set()

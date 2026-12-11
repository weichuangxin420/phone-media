"""AAC-ELD streaming helpers for the Windows CoreDevice iPhone mirror.

Two pieces live here so they can be unit-tested without an iPhone:

- :class:`AacEldMkvWriter` turns raw AAC-ELD access units into a live
  Matroska byte stream. The segment uses the unknown-size form and clusters
  are flushed every ``cluster_frames`` AUs, so ffmpeg can decode while data
  is still arriving.
- :class:`AacEldFfmpegDecoder` runs the bundled ffmpeg.exe as a subprocess
  (``-f matroska`` in, raw s16le out), with a bounded input queue and a
  bounded stderr tail. It never raises into the caller's video pump:
  failures are reported through ``failed``/``reason``.

The device advertises ``f8 e6 40 00`` (512 samples) but has been observed
sending 480-sample frames. The worker now infers the real frame length from
consecutive RTP timestamp deltas and sends it before the first AU; this module
maps 480/512 to ``f8 e6 50 00`` / ``f8 e6 40 00``. The default stays 480 for
compatibility, and ``PMD_AAC_ELD_ASC`` still overrides both.
"""
from __future__ import annotations

import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable

AAC_ELD_ASC_480 = bytes.fromhex("f8e65000")
AAC_ELD_ASC_512 = bytes.fromhex("f8e64000")
DEFAULT_AAC_ELD_ASC = AAC_ELD_ASC_480
AUDIO_SAMPLE_RATE = 48000
AUDIO_CHANNELS = 2
AUDIO_FRAME_BYTES = AUDIO_CHANNELS * 2
# 至少产出一帧 10 ms PCM 才对外声明 audioSupported；4 字节回调不算可播放。
AUDIO_READY_BYTES = (AUDIO_SAMPLE_RATE * AUDIO_FRAME_BYTES) // 100
MAX_AAC_AU_BYTES = 512 * 1024

_SAFE_TEXT = re.compile(r"[^A-Za-z0-9_.:=,/+ ()-]+")


def frame_samples_from_asc(asc: bytes) -> int:
    """Return the AAC-ELD frame length encoded by the ASC.

    FFmpeg (and pymobiledevice3's PyAV decoder) treat a set
    ``frameLengthFlag`` as 480 samples and a clear bit as 512. The iPhone
    mirror stream is 480 samples/frame but advertises the bit clear, which
    is why ``PMD_AAC_ELD_ASC`` exists.
    """
    if len(asc) < 3:
        raise ValueError("invalid_asc")
    return 480 if (asc[2] & 0x10) else 512


def asc_for_frame_samples(samples: int) -> bytes:
    """Return the AAC-ELD ASC for a 480- or 512-sample RTP frame."""
    if samples == 480:
        return AAC_ELD_ASC_480
    if samples == 512:
        return AAC_ELD_ASC_512
    raise ValueError("invalid_frame_samples")


def default_duration_ns(asc: bytes, sample_rate: int = AUDIO_SAMPLE_RATE) -> int:
    if sample_rate <= 0:
        raise ValueError("invalid_sample_rate")
    return int(round(frame_samples_from_asc(asc) * 1_000_000_000 / sample_rate))


def _vint(value: int) -> bytes:
    for length in range(1, 9):
        if value < (1 << (7 * length)) - 1:
            return (value | (1 << (7 * length))).to_bytes(length, "big")
    raise ValueError("vint_too_large")


def _elem(element_id: int, payload: bytes) -> bytes:
    return element_id.to_bytes((element_id.bit_length() + 7) // 8, "big") + _vint(len(payload)) + payload


def _uint(value: int) -> bytes:
    return int(value).to_bytes(max(1, (int(value).bit_length() + 7) // 8), "big")


def _float64(value: float) -> bytes:
    return struct.pack(">d", float(value))


def _text(value: str) -> bytes:
    return value.encode("utf-8")


class AacEldMkvWriter:
    """Incremental Matroska muxer for one AAC-ELD track."""

    def __init__(
        self,
        asc: bytes = DEFAULT_AAC_ELD_ASC,
        *,
        sample_rate: int = AUDIO_SAMPLE_RATE,
        channels: int = AUDIO_CHANNELS,
        cluster_frames: int = 5,
    ) -> None:
        if not isinstance(asc, (bytes, bytearray)) or not 2 <= len(asc) <= 32:
            raise ValueError("invalid_asc")
        if sample_rate <= 0 or channels not in (1, 2):
            raise ValueError("invalid_audio_config")
        if not 1 <= int(cluster_frames) <= 30:
            raise ValueError("invalid_cluster_frames")
        self.asc = bytes(asc)
        self.sample_rate = int(sample_rate)
        self.channels = int(channels)
        self.cluster_frames = int(cluster_frames)
        self.frame_samples = frame_samples_from_asc(self.asc)
        self._pending: list[tuple[int, bytes]] = []
        self._last_ms = 0
        self._header: bytes | None = None

    def header(self) -> bytes:
        """Return the EBML header + Segment/Info/Tracks, once."""
        if self._header is not None:
            return self._header
        ebml = _elem(
            0x1A45DFA3,
            _elem(0x4282, _text("matroska"))
            + _elem(0x4287, _uint(4))
            + _elem(0x4285, _uint(2)),
        )
        info = _elem(
            0x1549A966,
            _elem(0x2AD7B1, _uint(1_000_000))  # TimecodeScale: 1 ms
            + _elem(0x4D80, _text("phone-media"))
            + _elem(0x5741, _text("phone-media")),
        )
        track = _elem(
            0xAE,
            _elem(0xD7, _uint(1))
            + _elem(0x73C5, _uint(1))
            + _elem(0x83, _uint(2))  # audio
            + _elem(0x86, _text("A_AAC"))
            + _elem(0x63A2, self.asc)
            + _elem(0x23E383, _uint(default_duration_ns(self.asc, self.sample_rate)))
            + _elem(
                0xE1,
                _elem(0xB5, _float64(self.sample_rate))
                + _elem(0x9F, _uint(self.channels)),
            ),
        )
        tracks = _elem(0x1654AE6B, track)
        # Segment with unknown size: this is what makes live piping work.
        segment = b"\x18\x53\x80\x67" + b"\x01\xff\xff\xff\xff\xff\xff\xff"
        self._header = ebml + segment + info + tracks
        return self._header

    def add_au(self, au: bytes, pts_us: int) -> bytes:
        """Append one AU; return a complete Cluster when enough frames queued."""
        if not isinstance(au, (bytes, bytearray)) or not au:
            raise ValueError("invalid_au")
        if len(au) > MAX_AAC_AU_BYTES:
            raise ValueError("au_too_large")
        ms = max(0, int(pts_us) // 1000)
        if self._pending and ms < self._pending[-1][0]:
            ms = self._pending[-1][0]
        if self._pending and ms - self._pending[0][0] > 32767:
            chunk = self._emit()
            self._pending.append((ms, bytes(au)))
            return chunk
        self._pending.append((ms, bytes(au)))
        if len(self._pending) >= self.cluster_frames:
            return self._emit()
        return b""

    def flush(self) -> bytes:
        return self._emit() if self._pending else b""

    def _emit(self) -> bytes:
        blocks = self._pending
        self._pending = []
        if not blocks:
            return b""
        timecode = blocks[0][0]
        body = _elem(0xE7, _uint(timecode))
        for ms, au in blocks:
            relative = int(ms - timecode)
            relative = max(-32768, min(32767, relative))
            simple = b"\x81" + struct.pack(">h", relative) + b"\x80" + au
            body += _elem(0xA3, simple)
        return _elem(0x1F43B675, body)


class AacEldFfmpegDecoder:
    """Decode an AAC-ELD Matroska byte stream with a bundled ffmpeg.exe."""

    def __init__(
        self,
        ffmpeg_path: str,
        on_pcm: Callable[[bytes], None],
        *,
        log: Callable[[str], None] | None = None,
        asc: bytes = DEFAULT_AAC_ELD_ASC,
        sample_rate: int = AUDIO_SAMPLE_RATE,
        channels: int = AUDIO_CHANNELS,
        queue_size: int = 32,
    ) -> None:
        if not ffmpeg_path:
            raise ValueError("missing_ffmpeg")
        if not 4 <= int(queue_size) <= 4096:
            raise ValueError("invalid_queue_size")
        self.ffmpeg_path = str(ffmpeg_path)
        self.on_pcm = on_pcm
        self.log = log or (lambda _message: None)
        self._writer = AacEldMkvWriter(asc, sample_rate=sample_rate, channels=channels)
        self._queue: queue.Queue[bytes | None] = queue.Queue(maxsize=int(queue_size))
        self._writer_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._ready = threading.Event()
        self._closed = threading.Event()
        self._failed = False
        self._reason = ""
        self._started = False
        self._proc: subprocess.Popen[bytes] | None = None
        self._stdin_thread: threading.Thread | None = None
        self._stdout_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._stderr_tail: deque[str] = deque(maxlen=24)
        self._reap_lock = threading.Lock()
        self._dropped_chunks = 0
        self._fed_aus = 0
        self._pcm_packets = 0
        self._pcm_bytes = 0
        self._first_pcm_at = 0.0
        self._started_at = 0.0
        self._last_stats_at = 0.0

    @property
    def ready(self) -> bool:
        return self._ready.is_set() and not self._failed

    @property
    def failed(self) -> bool:
        return self._failed

    @property
    def reason(self) -> str:
        return self._reason

    @property
    def proc(self) -> subprocess.Popen[bytes] | None:
        return self._proc

    def stats(self) -> dict:
        with self._state_lock:
            return {
                "fedAus": self._fed_aus,
                "pcmPackets": self._pcm_packets,
                "pcmBytes": self._pcm_bytes,
                "droppedChunks": self._dropped_chunks,
                "ffmpegRunning": self._proc is not None and self._proc.poll() is None,
            }

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._started_at = time.monotonic()
        command = [
            self.ffmpeg_path,
            "-nostdin",
            "-hide_banner",
            "-loglevel", "error",
            "-probesize", "65536",
            "-analyzeduration", "0",
            "-f", "matroska",
            "-i", "pipe:0",
            "-f", "s16le",
            "-acodec", "pcm_s16le",
            "-ar", str(AUDIO_SAMPLE_RATE),
            "-ac", str(AUDIO_CHANNELS),
            "pipe:1",
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        try:
            self._proc = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
                creationflags=creationflags,
            )
            assert self._proc.stdin is not None
            self._proc.stdin.write(self._writer.header())
            self._proc.stdin.flush()
        except Exception as exc:
            self._fail("spawn", class_name=type(exc).__name__)
            proc = self._proc
            if proc is not None:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    try:
                        if stream is not None:
                            stream.close()
                    except OSError:
                        pass
                self._proc = None
            raise RuntimeError("ffmpeg_spawn_failed") from exc
        self.log("audio ffmpeg started")
        self._stdin_thread = threading.Thread(target=self._stdin_loop, name="pmd-audio-ffmpeg-in", daemon=True)
        self._stdout_thread = threading.Thread(target=self._stdout_loop, name="pmd-audio-ffmpeg-out", daemon=True)
        self._stderr_thread = threading.Thread(target=self._stderr_loop, name="pmd-audio-ffmpeg-err", daemon=True)
        self._stdin_thread.start()
        self._stdout_thread.start()
        self._stderr_thread.start()

    def feed(self, au: bytes, pts_us: int) -> bool:
        if self._closed.is_set() or self._failed:
            return False
        with self._writer_lock:
            try:
                chunk = self._writer.add_au(au, pts_us)
            except ValueError:
                return False
        with self._state_lock:
            self._fed_aus += 1
        if chunk:
            self._push(chunk)
        return True

    def _push(self, chunk: bytes) -> None:
        while True:
            try:
                self._queue.put_nowait(chunk)
                return
            except queue.Full:
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    continue
                with self._state_lock:
                    self._dropped_chunks += 1

    def _stdin_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            return
        try:
            while True:
                item = self._queue.get()
                if item is None:
                    break
                proc.stdin.write(item)
                proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError):
            self._fail("stdin")
        finally:
            try:
                proc.stdin.close()
            except (OSError, ValueError):
                pass

    def _stdout_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        pending = bytearray()
        try:
            while True:
                chunk = proc.stdout.read(4096)
                if not chunk:
                    break
                pending.extend(chunk)
                usable = len(pending) - (len(pending) % AUDIO_FRAME_BYTES)
                if usable <= 0:
                    continue
                pcm = bytes(pending[:usable])
                del pending[:usable]
                # Do not discard the final partially-buffered cluster when
                # stop() closes stdin: ffmpeg emits the last AU only at EOF.
                try:
                    self.on_pcm(pcm)
                except Exception as exc:
                    self._fail("pcm_callback", class_name=type(exc).__name__)
                    return
                first = False
                with self._state_lock:
                    if not self._pcm_bytes:
                        first = True
                        self._first_pcm_at = time.monotonic()
                    self._pcm_packets += 1
                    self._pcm_bytes += len(pcm)
                    packets = self._pcm_packets
                    total = self._pcm_bytes
                if first:
                    self.log(
                        "audio pcm first bytes=%d latencyMs=%.0f"
                        % (len(pcm), (self._first_pcm_at - self._started_at) * 1000.0),
                    )
                if not self._ready.is_set() and total >= AUDIO_READY_BYTES:
                    self._ready.set()
                    self.log("audio pcm ready bytes=%d packets=%d" % (total, packets))
                now = time.monotonic()
                if now - self._last_stats_at >= 5.0:
                    self._last_stats_at = now
                    self.log("audio pcm packets=%d bytes=%d" % (packets, total))
            if not self._closed.is_set():
                # A live stream must not end on its own: ffmpeg exiting (even 0)
                # while the session is open means decode stopped, not success.
                self._fail("stdout_eof")
        except (OSError, ValueError):
            if not self._closed.is_set():
                self._fail("stdout")

    def _stderr_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        try:
            while True:
                line = proc.stderr.readline(512)
                if not line:
                    break
                text = line.decode("utf-8", "replace").strip()
                if text:
                    safe = _SAFE_TEXT.sub("", text)[:240]
                    self._stderr_tail.append(safe)
                    # ffmpeg runs at -loglevel error, so any stderr line is a
                    # decode error. Treat it as a failure instead of silently
                    # playing a partially decoded / wrong-rate stream.
                    self._fail("stderr", detail=safe)
        except (OSError, ValueError):
            pass

    def wait_ready(self, timeout: float) -> bool:
        return self._ready.wait(timeout)

    def stop(self) -> None:
        if self._closed.is_set():
            return
        self._closed.set()
        with self._writer_lock:
            tail = self._writer.flush()
        if tail:
            self._push(tail)
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            try:
                self._queue.get_nowait()
                self._queue.put_nowait(None)
            except (queue.Empty, queue.Full):
                pass
        if self._stdin_thread is not None:
            self._stdin_thread.join(timeout=5.0)
        proc = self._proc
        if proc is not None:
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except (OSError, ValueError):
                pass
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2.0)
            for thread in (self._stdout_thread, self._stderr_thread):
                if thread is not None:
                    thread.join(timeout=2.0)
            for stream in (proc.stdout, proc.stderr):
                try:
                    if stream is not None:
                        stream.close()
                except OSError:
                    pass
            code = proc.poll()
            self.log("audio ffmpeg exited code=%s" % ("-" if code is None else code))
            if code not in (None, 0) and not self._failed:
                tail_text = " | ".join(list(self._stderr_tail)[-2:])
                self._fail("exit", detail=tail_text)
        else:
            for thread in (self._stdout_thread, self._stderr_thread):
                if thread is not None:
                    thread.join(timeout=1.0)

    def _fail(self, reason: str, *, class_name: str = "", detail: str = "") -> None:
        with self._state_lock:
            if self._failed:
                return
            self._failed = True
            parts = [reason]
            if class_name:
                parts.append(class_name)
            if detail:
                parts.append(detail[:240])
            self._reason = ":".join(parts)
        self.log("audio ffmpeg error reason=%s" % _SAFE_TEXT.sub("", self._reason)[:240])
        # Do not leave a failed decoder waiting on stdin or as a zombie until
        # session stop. Reap on a helper thread: _fail may run on the stdout
        # reader, and waiting for the child from that thread can deadlock.
        proc = self._proc
        if proc is not None:
            threading.Thread(
                target=self._reap, args=(proc,), name="pmd-audio-reap", daemon=True,
            ).start()

    def _reap(self, proc: subprocess.Popen[bytes]) -> None:
        with self._reap_lock:
            if proc.poll() is None:
                try:
                    proc.terminate()
                except OSError:
                    pass
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass


def resolve_ffmpeg_path() -> str | None:
    """Find ffmpeg: env override, PATH, then the packaged resources layout."""
    override = os.environ.get("PMD_FFMPEG", "").strip()
    if override and Path(override).is_file():
        return override
    found = shutil.which("ffmpeg")
    if found:
        return found
    app = Path(__file__).resolve().parents[1]
    candidate = app / "ffmpeg" / "bin" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    if candidate.is_file():
        return str(candidate)
    return None


def audio_asc_from_env(log: Callable[[str], None] | None = None) -> bytes:
    raw = os.environ.get("PMD_AAC_ELD_ASC", "").strip()
    if not raw:
        return DEFAULT_AAC_ELD_ASC
    try:
        asc = bytes.fromhex(raw)
    except ValueError:
        if log is not None:
            log("audio asc invalid; using default")
        return DEFAULT_AAC_ELD_ASC
    if not 2 <= len(asc) <= 32:
        if log is not None:
            log("audio asc invalid length; using default")
        return DEFAULT_AAC_ELD_ASC
    return asc

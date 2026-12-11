"""Tests for the Windows AAC-ELD Matroska writer / ffmpeg decoder."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import urllib.request

DESKTOP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DESKTOP / "python"))
import aac_eld_mkv  # noqa: E402

FATE_URL = "https://fate-suite.ffmpeg.org/aac/er_eld2000np_48_ep0.mp4"


def _parse_hexdump(text: str) -> bytes:
    out = bytearray()
    for line in text.splitlines():
        if ":" not in line:
            continue
        out.extend(bytes.fromhex(line.split(":", 1)[1].split("  ", 1)[0].replace(" ", "")))
    return bytes(out)


def _sample_path() -> Path | None:
    env = os.environ.get("PMD_ELD_SAMPLE", "").strip()
    candidates = [Path(env)] if env else []
    candidates.append(Path("/tmp/er_eld2000np_48_ep0.mp4"))
    for candidate in candidates:
        if candidate.is_file() and candidate.stat().st_size > 0:
            return candidate
    target = Path(tempfile.mkdtemp(prefix="pmd-eld-")) / "er_eld2000np_48_ep0.mp4"
    try:
        with urllib.request.urlopen(FATE_URL, timeout=20) as response:
            target.write_bytes(response.read(2 * 1024 * 1024))
        return target if target.stat().st_size > 0 else None
    except Exception:
        return None


class MkvWriterTests(unittest.TestCase):
    def test_default_asc_selects_480_samples(self):
        self.assertEqual(aac_eld_mkv.DEFAULT_AAC_ELD_ASC.hex(), "f8e65000")
        self.assertEqual(aac_eld_mkv.frame_samples_from_asc(aac_eld_mkv.DEFAULT_AAC_ELD_ASC), 480)
        self.assertEqual(aac_eld_mkv.default_duration_ns(aac_eld_mkv.DEFAULT_AAC_ELD_ASC), 10_000_000)
        self.assertEqual(aac_eld_mkv.frame_samples_from_asc(bytes.fromhex("f8e64000")), 512)

    def test_header_is_live_unknown_size_matroska_with_aac_eld_private_data(self):
        writer = aac_eld_mkv.AacEldMkvWriter(cluster_frames=5)
        header = writer.header()
        self.assertTrue(header.startswith(bytes.fromhex("1a45dfa3")))
        self.assertIn(bytes.fromhex("18538067") + b"\x01\xff\xff\xff\xff\xff\xff\xff", header)
        self.assertIn(b"A_AAC", header)
        self.assertIn(aac_eld_mkv.DEFAULT_AAC_ELD_ASC, header)
        self.assertIn(bytes.fromhex("989680"), header)  # 10,000,000 ns

    def test_five_aus_make_one_cluster_and_flush_emits_the_remainder(self):
        writer = aac_eld_mkv.AacEldMkvWriter(cluster_frames=5)
        chunks = [writer.add_au(b"AU" + bytes([index]), index * 10_000) for index in range(5)]
        self.assertEqual(chunks[:4], [b"", b"", b"", b""])
        self.assertTrue(chunks[4].startswith(bytes.fromhex("1f43b675")))
        self.assertEqual(writer.flush(), b"")
        self.assertEqual(writer.add_au(b"tail", 50_000), b"")
        self.assertTrue(writer.flush().startswith(bytes.fromhex("1f43b675")))

    def test_au_too_large_and_empty_are_rejected(self):
        writer = aac_eld_mkv.AacEldMkvWriter()
        with self.assertRaises(ValueError):
            writer.add_au(b"", 0)
        with self.assertRaises(ValueError):
            writer.add_au(b"x" * (aac_eld_mkv.MAX_AAC_AU_BYTES + 1), 0)


class FfmpegDecoderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ffmpeg = shutil.which("ffmpeg")
        cls.ffprobe = shutil.which("ffprobe")
        cls.sample = _sample_path()

    def require_tools(self):
        if not self.ffmpeg or not self.ffprobe:
            self.skipTest("ffmpeg/ffprobe not available")
        if self.sample is None:
            self.skipTest("FATE ELD sample not available")

    def _extract(self):
        probe = subprocess.run([
            self.ffprobe, "-v", "error", "-select_streams", "a:0", "-show_streams",
            "-show_data", "-show_packets",
            "-show_entries", "stream=extradata:packet=data,pts_time",
            "-of", "json", str(self.sample),
        ], capture_output=True, text=True, check=True, timeout=120)
        data = json.loads(probe.stdout)
        asc = _parse_hexdump(data["streams"][0]["extradata"])
        frames = [
            (int(round(float(packet.get("pts_time") or 0) * 1000)), _parse_hexdump(packet["data"]))
            for packet in data["packets"]
        ]
        return asc, frames

    def test_streamed_matroska_decodes_to_the_same_pcm_as_the_mp4(self):
        self.require_tools()
        asc, frames = self._extract()
        self.assertEqual(asc.hex(), "f8e64000")
        self.assertEqual(len(frames), 3336)
        reference = subprocess.run([
            self.ffmpeg, "-v", "error", "-i", str(self.sample),
            "-f", "s16le", "-acodec", "pcm_s16le", "-ar", "48000", "-ac", "2", "pipe:1",
        ], capture_output=True, check=True, timeout=120).stdout
        pcm = bytearray()
        decoder = aac_eld_mkv.AacEldFfmpegDecoder(
            self.ffmpeg, pcm.extend, asc=asc, queue_size=1024,
        )
        decoder.start()
        try:
            for pts_ms, au in frames:
                self.assertTrue(decoder.feed(au, pts_ms * 1000))
        finally:
            decoder.stop()
        self.assertFalse(decoder.failed, decoder.reason)
        self.assertEqual(len(pcm), len(reference))
        self.assertEqual(bytes(pcm), reference)
        self.assertEqual(decoder.stats()["droppedChunks"], 0)
        self.assertIsNotNone(decoder.proc)
        self.assertIsNotNone(decoder.proc.poll())

    def test_early_stdout_eof_marks_failed_and_reaps_child(self):
        self.require_tools()
        directory = Path(tempfile.mkdtemp(prefix="pmd-ffmpeg-fake-"))
        fake = directory / "ffmpeg"
        fake.write_text(
            "#!/usr/bin/env python3\n"
            "import sys\n"
            "sys.stdin.buffer.read(1)\n"
            "sys.stdout.buffer.write(b'\\x00\\x00\\x00\\x00')\n"
            "sys.stdout.buffer.flush()\n",
            encoding="utf-8",
        )
        fake.chmod(0o755)
        pcm = bytearray()
        decoder = aac_eld_mkv.AacEldFfmpegDecoder(str(fake), pcm.extend, queue_size=8)
        decoder.start()
        try:
            for index in range(5):
                self.assertTrue(decoder.feed(b"AU" + bytes([index]), index * 10_000))
            deadline = time.monotonic() + 5.0
            while not decoder.failed and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(decoder.failed)
            self.assertIn(decoder.reason.split(":", 1)[0], {"stdout_eof", "stdin"})
            self.assertFalse(decoder.ready)
            self.assertIsNotNone(decoder.proc.poll())
        finally:
            decoder.stop()

    def test_stderr_error_marks_failed_before_exposing_audio(self):
        self.require_tools()
        directory = Path(tempfile.mkdtemp(prefix="pmd-ffmpeg-stderr-"))
        fake = directory / "ffmpeg"
        fake.write_text(
            "#!/usr/bin/env python3\n"
            "import sys, time\n"
            "sys.stdout.buffer.write(b'\\x00' * 3840)\n"
            "sys.stdout.buffer.flush()\n"
            "sys.stderr.write('decoder error\\n')\n"
            "sys.stderr.flush()\n"
            "time.sleep(2)\n",
            encoding="utf-8",
        )
        fake.chmod(0o755)
        pcm = bytearray()
        decoder = aac_eld_mkv.AacEldFfmpegDecoder(str(fake), pcm.extend, queue_size=8)
        decoder.start()
        try:
            for index in range(5):
                self.assertTrue(decoder.feed(b"AU" + bytes([index]), index * 10_000))
            deadline = time.monotonic() + 5.0
            while not decoder.failed and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(decoder.failed)
            self.assertTrue(decoder.reason.startswith("stderr"))
            self.assertFalse(decoder.ready)
        finally:
            decoder.stop()

    def test_asc_for_frame_samples(self):
        self.assertEqual(
            aac_eld_mkv.asc_for_frame_samples(480), aac_eld_mkv.AAC_ELD_ASC_480
        )
        self.assertEqual(
            aac_eld_mkv.asc_for_frame_samples(512), aac_eld_mkv.AAC_ELD_ASC_512
        )
        with self.assertRaises(ValueError):
            aac_eld_mkv.asc_for_frame_samples(441)

    def test_resolve_ffmpeg_env_override_and_asc_env(self):
        self.require_tools()
        with mock.patch.dict(os.environ, {"PMD_FFMPEG": self.ffmpeg}):
            self.assertEqual(aac_eld_mkv.resolve_ffmpeg_path(), self.ffmpeg)
        with mock.patch.dict(os.environ, {"PMD_AAC_ELD_ASC": "f8e64000"}):
            self.assertEqual(aac_eld_mkv.audio_asc_from_env(), bytes.fromhex("f8e64000"))
        with mock.patch.dict(os.environ, {"PMD_AAC_ELD_ASC": "zz"}):
            self.assertEqual(aac_eld_mkv.audio_asc_from_env(), aac_eld_mkv.DEFAULT_AAC_ELD_ASC)


if __name__ == "__main__":
    unittest.main()
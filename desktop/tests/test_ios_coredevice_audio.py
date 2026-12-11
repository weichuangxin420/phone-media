"""Tests for Windows CoreDevice AAC-ELD audio routing and status fields."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import unittest
from unittest import mock

DESKTOP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DESKTOP / "python"))
import aac_eld_mkv  # noqa: E402
import ios_coredevice_video as coredevice_video  # noqa: E402
from h264_transport import KEY_FLAG  # noqa: E402


class FakeDecoder:
    instances: list["FakeDecoder"] = []
    feed_result = True

    def __init__(self, path, on_pcm, *, log=None, asc=None):
        self.path = path
        self.on_pcm = on_pcm
        self.log = log
        self.asc = asc
        self.started = False
        self.stopped = 0
        self.fed: list[tuple[int, bytes]] = []
        self.ready = False
        self.failed = False
        self.reason = ""
        FakeDecoder.instances.append(self)

    def start(self):
        self.started = True

    def feed(self, au, pts_us):
        self.fed.append((pts_us, au))
        if not FakeDecoder.feed_result:
            self.reason = "test_decode_failed"
        return FakeDecoder.feed_result

    def stop(self):
        self.stopped += 1


class SessionAudioTests(unittest.TestCase):
    def session(self, audio=True):
        return coredevice_video.WindowsCoreDeviceVideoSession(
            device_key="iphone:test", device_kind="iphone", device_name="测试手机",
            identifier="test", audio=audio,
        )

    def setUp(self):
        FakeDecoder.instances = []
        FakeDecoder.feed_result = True

    def test_audio_disabled_does_not_start_decoder_or_expose_audio(self):
        session = self.session(audio=False)
        session._on_audio_packet(0, b"AU")
        self.assertEqual(FakeDecoder.instances, [])
        fields = session._audio_fields()
        self.assertFalse(fields["audioSupported"])
        self.assertEqual(fields["audioReason"], "audio_disabled")

    def test_transport_dispatch_splits_audio_flag_from_video_flags(self):
        session = self.session()
        session._on_audio_packet = mock.Mock()
        session._publish_packet = mock.Mock()
        session._dispatch_transport_packet(coredevice_video.AUDIO_FLAG | 1234, b"au")
        session._on_audio_packet.assert_called_once_with(1234, b"au")
        session._publish_packet.assert_not_called()
        session._dispatch_transport_packet(KEY_FLAG | 77, b"frame")
        session._publish_packet.assert_called_once_with(KEY_FLAG | 77, b"frame")

    def test_worker_audio_error_frame_reports_reason_without_video_failure(self):
        session = self.session()
        session._dispatch_transport_packet(coredevice_video.AUDIO_ERROR_FLAG, b"usb_disconnected")
        fields = session._audio_fields()
        self.assertFalse(fields["audioSupported"])
        self.assertEqual(fields["audioReason"], "coredevice_windows_audio_usb_disconnected")
        self.assertIsNone(session._error)
        self.assertEqual(FakeDecoder.instances, [])

    def test_audio_not_ready_keeps_supported_false_with_reason(self):
        session = self.session()
        fields = session._audio_fields()
        self.assertFalse(fields["audioSupported"])
        self.assertEqual(fields["audioReason"], "coredevice_windows_aac_eld_pending")
        self.assertFalse(session.authorized_audio_path("/audio/" + session.token))

    @mock.patch.object(coredevice_video, "audio_asc_from_env", return_value=aac_eld_mkv.DEFAULT_AAC_ELD_ASC)
    @mock.patch.object(coredevice_video, "resolve_ffmpeg_path", return_value="/fake/ffmpeg")
    @mock.patch.object(coredevice_video, "AacEldFfmpegDecoder", FakeDecoder)
    def test_first_au_starts_one_decoder_then_first_pcm_exposes_audio(self, *_mocks):
        session = self.session()
        session._port = 12345
        session._on_audio_packet(10_000, b"AU1")
        session._on_audio_packet(20_000, b"AU2")
        self.assertEqual(len(FakeDecoder.instances), 1)
        decoder = FakeDecoder.instances[0]
        self.assertTrue(decoder.started)
        self.assertEqual(decoder.fed, [(10_000, b"AU1"), (20_000, b"AU2")])
        self.assertEqual(decoder.asc, aac_eld_mkv.DEFAULT_AAC_ELD_ASC)
        self.assertFalse(session._audio_fields()["audioSupported"])
        self.assertEqual(session._audio_fields()["audioReason"], coredevice_video.AUDIO_REASON_STARTING)

        decoder.on_pcm(b"\x00" * 1920)
        decoder.ready = True
        fields = session._audio_fields()
        self.assertTrue(fields["audioSupported"])
        self.assertEqual(fields["audio"]["codec"], "pcm_s16le")
        self.assertEqual(fields["audio"]["sampleRate"], 48000)
        self.assertEqual(fields["audio"]["channels"], 2)
        self.assertEqual(fields["audioUrl"], "http://127.0.0.1:12345/audio/" + session.token)
        self.assertTrue(session.authorized_audio_path("/audio/" + session.token))
        self.assertTrue(session.authorized_audio_path("/audio/" + session.token + "?x=1"))
        self.assertFalse(session.authorized_audio_path("/audio/other"))
        self.assertEqual(session._audio_broadcaster.stats()["bytes"], 1920)

    @mock.patch.object(coredevice_video, "resolve_ffmpeg_path", return_value=None)
    def test_missing_ffmpeg_degrades_audio_only(self, _resolve):
        session = self.session()
        session._on_audio_packet(0, b"AU")
        fields = session._audio_fields()
        self.assertFalse(fields["audioSupported"])
        self.assertEqual(fields["audioReason"], coredevice_video.AUDIO_REASON_FFMPEG_MISSING)
        self.assertIsNone(session._error)

    @mock.patch.object(coredevice_video, "audio_asc_from_env", return_value=aac_eld_mkv.DEFAULT_AAC_ELD_ASC)
    @mock.patch.object(coredevice_video, "resolve_ffmpeg_path", return_value="/fake/ffmpeg")
    @mock.patch.object(coredevice_video, "AacEldFfmpegDecoder", FakeDecoder)
    def test_decode_failure_reports_reason_without_failing_video(self, *_mocks):
        FakeDecoder.feed_result = False
        session = self.session()
        session._on_audio_packet(0, b"AU")
        fields = session._audio_fields()
        self.assertFalse(fields["audioSupported"])
        self.assertEqual(fields["audioReason"], "test_decode_failed")
        self.assertIsNone(session._error)

    @mock.patch.object(coredevice_video, "audio_asc_from_env", return_value=aac_eld_mkv.DEFAULT_AAC_ELD_ASC)
    @mock.patch.object(coredevice_video, "resolve_ffmpeg_path", return_value="/fake/ffmpeg")
    @mock.patch.object(coredevice_video, "AacEldFfmpegDecoder", FakeDecoder)
    def test_pipeline_failure_after_first_pcm_reports_reason(self, *_mocks):
        session = self.session()
        session._on_audio_packet(0, b"AU")
        decoder = FakeDecoder.instances[0]
        decoder.ready = True
        decoder.failed = True
        decoder.reason = "stdout_eof"
        fields = session._audio_fields()
        self.assertFalse(fields["audioSupported"])
        self.assertEqual(fields["audioReason"], "stdout_eof")

    @mock.patch.object(coredevice_video, "audio_asc_from_env", return_value=aac_eld_mkv.DEFAULT_AAC_ELD_ASC)
    @mock.patch.object(coredevice_video, "resolve_ffmpeg_path", return_value="/fake/ffmpeg")
    @mock.patch.object(coredevice_video, "AacEldFfmpegDecoder", FakeDecoder)
    def test_serve_audio_client_delegates_and_stop_releases_decoder(self, *_mocks):
        session = self.session()
        session._on_audio_packet(0, b"AU")
        decoder = FakeDecoder.instances[0]
        broadcaster = mock.Mock()
        session._audio_broadcaster = broadcaster
        handler = object()
        session.serve_audio_client(handler)
        broadcaster.serve_client.assert_called_once_with(handler)
        session.stop()
        self.assertEqual(decoder.stopped, 1)
        broadcaster.close.assert_called_once()

    @mock.patch.object(coredevice_video, "audio_asc_from_env", return_value=aac_eld_mkv.DEFAULT_AAC_ELD_ASC)
    @mock.patch.object(coredevice_video, "resolve_ffmpeg_path", return_value="/fake/ffmpeg")
    @mock.patch.object(coredevice_video, "AacEldFfmpegDecoder", FakeDecoder)
    def test_start_after_stop_does_not_create_decoder(self, *_mocks):
        session = self.session()
        session._closing.set()
        session._start_audio_pipeline()
        self.assertEqual(FakeDecoder.instances, [])
        self.assertFalse(session._audio_fields()["audioSupported"])

    @mock.patch.object(coredevice_video, "audio_asc_from_env", return_value=aac_eld_mkv.DEFAULT_AAC_ELD_ASC)
    @mock.patch.object(coredevice_video, "resolve_ffmpeg_path", return_value="/fake/ffmpeg")
    @mock.patch.object(coredevice_video, "AacEldFfmpegDecoder", FakeDecoder)
    def test_audio_config_packet_selects_512_asc(self, *_mocks):
        session = self.session()
        session._dispatch_transport_packet(coredevice_video.AUDIO_CONFIG_FLAG, b"samples=512")
        session._on_audio_packet(0, b"AU")
        self.assertEqual(FakeDecoder.instances[0].asc, aac_eld_mkv.AAC_ELD_ASC_512)

    @mock.patch.object(coredevice_video, "resolve_ffmpeg_path", return_value="/fake/ffmpeg")
    @mock.patch.object(coredevice_video, "AacEldFfmpegDecoder", FakeDecoder)
    def test_audio_config_does_not_override_explicit_env(self, *_mocks):
        session = self.session()
        with mock.patch.dict(os.environ, {"PMD_AAC_ELD_ASC": "f8e65000"}):
            session._dispatch_transport_packet(coredevice_video.AUDIO_CONFIG_FLAG, b"samples=512")
            session._on_audio_packet(0, b"AU")
        self.assertEqual(FakeDecoder.instances[0].asc, bytes.fromhex("f8e65000"))

    def test_asc_env_override(self):
        with mock.patch.dict(os.environ, {"PMD_AAC_ELD_ASC": "f8e64000"}):
            self.assertEqual(coredevice_video.audio_asc_from_env(), bytes.fromhex("f8e64000"))
        with mock.patch.dict(os.environ, {"PMD_AAC_ELD_ASC": ""}):
            self.assertEqual(coredevice_video.audio_asc_from_env(), aac_eld_mkv.DEFAULT_AAC_ELD_ASC)


if __name__ == "__main__":
    unittest.main()
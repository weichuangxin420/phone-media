"""H.264 SPS 低延迟 VUI 重写；使用真实码流的参数集片段，不连接设备。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
from h264_sps import (
    _add_emulation, _bits_to_bytes, _bytes_to_bits, _parse_sps, _remove_emulation,
    rewrite_low_latency_config,
)
from h264_transport import CONFIG_FLAG, H264StreamSession
from ios_video import IOSVideoSession
from unittest.mock import patch

# 来自 iPhone VideoToolbox 编码的 1206x2622 High profile 码流：SPS 无 VUI。
SPS_NO_VUI = bytes.fromhex("27640032ac56804c0149e6a4")
PPS = bytes.fromhex("28ee3cb0")
# 来自 Android/scrcpy 1200x2670 样本：SPS 已有 reorder=0 / buffering=1。
SPS_ANDROID_LL = bytes.fromhex("67640034acb402580a7fd4d41418141b4284d4")


def _config(sps: bytes, pps: bytes = PPS) -> bytes:
    return b"\x00\x00\x00\x01" + sps + b"\x00\x00\x00\x01" + pps


def _sps_with_refs(two: bool = True) -> bytes:
    bits = _bytes_to_bits(_remove_emulation(SPS_NO_VUI[1:]))
    info = _parse_sps(bits)
    pos = int(info["refs_pos"])
    if two:
        assert bits[pos:pos + 3] == [0, 1, 0]  # ue(1)
        bits[pos:pos + 3] = [0, 1, 1]  # ue(2)
    return bytes([SPS_NO_VUI[0]]) + _add_emulation(_bits_to_bytes(bits))


def _sps_with_vui_no_restriction() -> bytes:
    bits = _bytes_to_bits(_remove_emulation(SPS_NO_VUI[1:]))
    info = _parse_sps(bits)
    flag_pos = int(info["vui_flag_pos"])
    # vui_parameters_present=1，八个 VUI 子字段全 0，bitstream_restriction=0。
    new_bits = bits[:flag_pos] + [1] + [0] * 8 + [0]
    new_bits.append(1)
    while len(new_bits) % 8:
        new_bits.append(0)
    return bytes([SPS_NO_VUI[0]]) + _add_emulation(_bits_to_bytes(new_bits))


def _parse_config_sps(config: bytes) -> dict:
    marker = b"\x00\x00\x00\x01"
    start = config.find(b"\x00\x00\x00\x01\x27")
    if start < 0:
        start = config.find(b"\x00\x00\x00\x01\x67")
    assert start >= 0
    payload_start = start + len(marker)
    end = config.find(marker, payload_start)
    nal = config[payload_start:end if end >= 0 else len(config)]
    return _parse_sps(_bytes_to_bits(_remove_emulation(nal[1:])))


class H264SpsTests(unittest.TestCase):
    def test_adds_low_latency_vui_and_keeps_pps(self):
        config = _config(SPS_NO_VUI)
        rewritten, changed = rewrite_low_latency_config(config)
        self.assertTrue(changed)
        self.assertTrue(rewritten.endswith(b"\x00\x00\x00\x01" + PPS))
        parsed = _parse_config_sps(rewritten)
        self.assertTrue(parsed["vui"])
        self.assertTrue(parsed["restriction"])
        self.assertEqual(parsed["reorder"], 0)
        self.assertEqual(parsed["buffering"], 1)

    def test_refs_two_gets_buffering_two(self):
        config = _config(_sps_with_refs(two=True))
        self.assertEqual(_parse_config_sps(config)["refs"], 2)
        rewritten, changed = rewrite_low_latency_config(config)
        self.assertTrue(changed)
        parsed = _parse_config_sps(rewritten)
        self.assertEqual(parsed["refs"], 2)
        self.assertEqual(parsed["reorder"], 0)
        self.assertEqual(parsed["buffering"], 2)

    def test_vui_without_restriction_gets_restriction(self):
        config = _config(_sps_with_vui_no_restriction())
        self.assertTrue(_parse_config_sps(config)["vui"])
        self.assertFalse(_parse_config_sps(config)["restriction"])
        rewritten, changed = rewrite_low_latency_config(config)
        self.assertTrue(changed)
        parsed = _parse_config_sps(rewritten)
        self.assertTrue(parsed["restriction"])
        self.assertEqual(parsed["buffering"], 1)

    def test_three_byte_start_codes_are_preserved(self):
        sei = bytes.fromhex("06052d4756")
        config = (b"\x00\x00\x01" + sei + b"\x00\x00\x01" + SPS_NO_VUI
                  + b"\x00\x00\x01" + PPS)
        rewritten, changed = rewrite_low_latency_config(config)
        self.assertTrue(changed)
        self.assertTrue(rewritten.startswith(b"\x00\x00\x01" + sei))
        self.assertIn(b"\x00\x00\x01" + PPS, rewritten)

    def test_rewrite_exception_falls_back_to_original(self):
        config = _config(SPS_NO_VUI)
        with patch("h264_sps._rewrite_sps_nal", side_effect=RuntimeError("boom")):
            rewritten, changed = rewrite_low_latency_config(config)
        self.assertFalse(changed)
        self.assertEqual(rewritten, config)

    def test_rewrite_is_idempotent(self):
        rewritten, changed = rewrite_low_latency_config(_config(SPS_NO_VUI))
        self.assertTrue(changed)
        again, changed_again = rewrite_low_latency_config(rewritten)
        self.assertFalse(changed_again)
        self.assertEqual(again, rewritten)

    def test_existing_android_restriction_is_untouched(self):
        config = _config(SPS_ANDROID_LL)
        rewritten, changed = rewrite_low_latency_config(config)
        self.assertFalse(changed)
        self.assertEqual(rewritten, config)

    def test_invalid_or_truncated_input_is_returned_unchanged(self):
        for data in (b"", b"\x00\x00\x01", b"\x00\x00\x00\x01\x27\x00", b"not annex b"):
            rewritten, changed = rewrite_low_latency_config(data)
            self.assertFalse(changed)
            self.assertEqual(rewritten, data)

    def test_ios_session_rewrites_only_the_config_packet(self):
        session = IOSVideoSession(device_key="iphone:test", device_kind="iphone", device_name="测试手机", identifier="test")
        config = _config(SPS_NO_VUI)
        with patch.object(H264StreamSession, "_publish_packet") as publish:
            session._publish_packet(CONFIG_FLAG, config)
        flags, data = publish.call_args.args
        self.assertEqual(flags, CONFIG_FLAG)
        parsed = _parse_config_sps(data)
        self.assertTrue(parsed["restriction"])
        self.assertEqual(parsed["reorder"], 0)
        self.assertEqual(parsed["buffering"], 1)

    def test_ios_session_logs_rewrite_once(self):
        session = IOSVideoSession(device_key="iphone:test", device_kind="iphone", device_name="测试手机", identifier="test")
        config = _config(SPS_NO_VUI)
        with patch.object(H264StreamSession, "_publish_packet"), patch.object(session, "_log") as log:
            session._publish_packet(CONFIG_FLAG, config)
            session._publish_packet(CONFIG_FLAG, config)
        self.assertEqual(log.call_count, 1)

    def test_non_sps_nal_is_preserved(self):
        sei = bytes.fromhex("06052d4756")
        config = b"\x00\x00\x00\x01" + sei + _config(SPS_NO_VUI)
        rewritten, changed = rewrite_low_latency_config(config)
        self.assertTrue(changed)
        self.assertTrue(rewritten.startswith(b"\x00\x00\x00\x01" + sei))


if __name__ == "__main__":
    unittest.main()

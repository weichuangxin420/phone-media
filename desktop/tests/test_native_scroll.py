"""Offline tests for the pure iPhone native trackpad scroll reports."""
from pathlib import Path
import struct
import sys
import unittest
from unittest import mock

HELPER = Path(__file__).resolve().parents[1] / "coredevice_helper"
sys.path.insert(0, str(HELPER))

import native_scroll


class ReportTests(unittest.TestCase):
    def test_absolute_pointer_is_19_bytes_and_uses_16_16(self):
        report = native_scroll.build_absolute_pointer_report(
            .5, 1.0, timestamp=0x0102030405060708
        )
        self.assertEqual(len(report), 19)
        self.assertEqual(report[0], 19)
        self.assertEqual(struct.unpack_from("<i", report, 1)[0], round(.5 * 65536))
        self.assertEqual(struct.unpack_from("<i", report, 5)[0], round(.98 * 65536))
        self.assertEqual(report[9:11], b"\x00\x00")
        self.assertEqual(report[11:19], bytes.fromhex("0807060504030201"))

    def test_absolute_pointer_clamps_edges_and_rejects_non_finite(self):
        report = native_scroll.build_absolute_pointer_report(-1, 2, timestamp=0)
        self.assertEqual(struct.unpack_from("<i", report, 1)[0], round(.02 * 65536))
        self.assertEqual(struct.unpack_from("<i", report, 5)[0], round(.98 * 65536))
        for value in (float("nan"), float("inf"), True, "0.5", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                native_scroll.build_absolute_pointer_report(value, .5, timestamp=0)

    def test_scroll_report_is_21_bytes_and_uses_confirmed_wire_layout(self):
        report = native_scroll.build_scroll_report(
            native_scroll.PHASE_CHANGE,
            delta_x=-5,
            delta_y=-12,
            timestamp=0x0102030405060708,
        )
        self.assertEqual(len(report), 21)
        self.assertEqual(report[0], 7)
        self.assertEqual(report[1], native_scroll.PHASE_CHANGE)
        self.assertEqual(report[2], 0)
        self.assertEqual(struct.unpack_from("<b", report, 3)[0], -5)
        self.assertEqual(struct.unpack_from("<b", report, 4)[0], -12)
        self.assertEqual(struct.unpack_from("<i", report, 5)[0], round(-5 / 40 * 65536))
        self.assertEqual(struct.unpack_from("<i", report, 9)[0], round(-12 / 40 * 65536))
        self.assertEqual(report[13:21], bytes.fromhex("0807060504030201"))

    def test_scroll_deltas_clamp_to_int8_and_accel_matches_emitted_value(self):
        report = native_scroll.build_scroll_report(
            native_scroll.PHASE_CHANGE, delta_x=1000, delta_y=-1000, timestamp=0
        )
        self.assertEqual(struct.unpack_from("<b", report, 3)[0], 127)
        self.assertEqual(struct.unpack_from("<b", report, 4)[0], -128)
        self.assertEqual(struct.unpack_from("<i", report, 5)[0], round(127 / 40 * 65536))
        self.assertEqual(struct.unpack_from("<i", report, 9)[0], round(-128 / 40 * 65536))
        rounded = native_scroll.build_scroll_report(
            native_scroll.PHASE_CHANGE, delta_x=1.4, delta_y=-1.6, timestamp=0
        )
        self.assertEqual(struct.unpack_from("<b", rounded, 3)[0], 1)
        self.assertEqual(struct.unpack_from("<b", rounded, 4)[0], -2)

    def test_phase_constants_and_momentum_values(self):
        self.assertEqual(native_scroll.PHASE_MAY_BEGIN, 0x80)
        self.assertEqual(native_scroll.PHASE_BEGIN, 0x01)
        self.assertEqual(native_scroll.PHASE_CHANGE, 0x02)
        self.assertEqual(native_scroll.PHASE_END, 0x04)
        self.assertEqual(native_scroll.PHASE_MOMENTUM, 0x00)
        first = native_scroll.build_scroll_report(
            native_scroll.PHASE_MOMENTUM,
            momentum=native_scroll.MOMENTUM_START,
            delta_x=40,
            timestamp=0,
        )
        later = native_scroll.build_scroll_report(
            native_scroll.PHASE_MOMENTUM,
            momentum=native_scroll.MOMENTUM_CONTINUE,
            delta_x=40,
            timestamp=0,
        )
        self.assertEqual(first[2], 2)
        self.assertEqual(later[2], 1)
        self.assertEqual(struct.unpack_from("<i", first, 5)[0], 65536)

    def test_invalid_phase_momentum_and_timestamp_are_rejected(self):
        for phase in (-1, 0x08, 0x100, True, "change"):
            with self.subTest(phase=phase), self.assertRaises(ValueError):
                native_scroll.build_scroll_report(phase, timestamp=0)
        for momentum in (-1, 3, True, 1.5):
            with self.subTest(momentum=momentum), self.assertRaises(ValueError):
                native_scroll.build_scroll_report(
                    native_scroll.PHASE_MOMENTUM, momentum=momentum, timestamp=0
                )
        with self.assertRaises(ValueError):
            native_scroll.build_scroll_report(
                native_scroll.PHASE_CHANGE, momentum=1, timestamp=0
            )
        for timestamp in (-1, 1 << 64, True, 1.2, "0"):
            with self.subTest(timestamp=timestamp), self.assertRaises(ValueError):
                native_scroll.build_scroll_report(
                    native_scroll.PHASE_END, timestamp=timestamp
                )

    def test_absolute_time_prefers_mach_absolute_time(self):
        with mock.patch.object(native_scroll, "_mach_absolute_time", return_value=42):
            self.assertEqual(native_scroll.mach_absolute_time(), 42)
        value = native_scroll.mach_absolute_time()
        self.assertIsInstance(value, int)
        self.assertGreaterEqual(value, 0)
        self.assertLess(value, 1 << 64)


class ServiceTests(unittest.TestCase):
    def test_trackpad_surface_requires_service_id_and_hint(self):
        self.assertEqual(native_scroll.native_scroll_service_id(
            {"connectedServices": [
                {"_ServiceID": 257, "PrimaryUsagePage": 13, "PrimaryUsage": 4},
                {"_ServiceID": 1281, "DeviceTypeHint": "Trackpad"},
            ]}
        ), 1281)
        self.assertTrue(native_scroll.native_scroll_supported(
            [{"_ServiceID": 1281, "DeviceTypeHint": "trackpad"}]
        ))

    def test_missing_0x501_or_wrong_hint_stays_unsupported(self):
        cases = [
            {},
            {"connectedServices": []},
            {"connectedServices": [{"_ServiceID": 1281}]},
            {"connectedServices": [{"_ServiceID": 1281, "DeviceTypeHint": "Keyboard"}]},
            {"connectedServices": [{"_ServiceID": 1282, "DeviceTypeHint": "Trackpad"}]},
            {"connectedServices": [
                {"_ServiceID": 1281, "DeviceTypeHint": "Trackpad"},
                {"_ServiceID": 1281, "DeviceTypeHint": "Trackpad"},
            ]},
            {"connectedServices": "not-a-list"},
            None,
        ]
        for reply in cases:
            with self.subTest(reply=reply):
                self.assertIsNone(native_scroll.native_scroll_service_id(reply))
                self.assertFalse(native_scroll.native_scroll_supported(reply))


if __name__ == "__main__":
    unittest.main()

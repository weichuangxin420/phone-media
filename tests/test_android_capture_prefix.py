from __future__ import annotations

import unittest

from app import _strip_screencap_warning_prefix


PNG = b"\x89PNG\r\n\x1a\n" + b"rest-of-png"


class ScreencapWarningPrefixTests(unittest.TestCase):
    def test_keeps_clean_png(self) -> None:
        self.assertEqual(_strip_screencap_warning_prefix(PNG), PNG)

    def test_strips_vendor_warning_before_png(self) -> None:
        warning = b"[Warning] Multiple displays were found, but no display id was specified!\n"
        self.assertEqual(_strip_screencap_warning_prefix(warning + PNG), PNG)

    def test_does_not_search_arbitrary_far_prefix(self) -> None:
        data = b"x" * 5000 + PNG
        self.assertEqual(_strip_screencap_warning_prefix(data), data)

    def test_invalid_data_unchanged(self) -> None:
        data = b"not a png"
        self.assertEqual(_strip_screencap_warning_prefix(data), data)


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import unittest
from contextlib import nullcontext
from unittest.mock import Mock

import app


class AfcMediaSortingTests(unittest.TestCase):
    def _provider(
        self, listings: dict[str, list[str]]
    ) -> tuple[app.AfcMediaProvider, Mock]:
        client = Mock(spec=app.AfcClient)
        client.list_directory.side_effect = lambda path: listings[path]
        client.file_info.return_value = {
            "st_birthtime": "1700000000000000000",
            "st_size": "123",
        }
        # Avoid opening an AFC connection or pruning the user's real cache.
        provider = app.AfcMediaProvider.__new__(app.AfcMediaProvider)
        provider.target_device_id = None
        provider.thumbnail_attempted_ids = set()
        provider.media_cache = {}
        provider.device_name_loaded = True
        provider._afc_session = lambda: nullcontext(client)
        provider._attach_recent_thumbnails = Mock(
            side_effect=lambda _client, items: items
        )
        return provider, client

    def test_new_mp4_and_m4v_videos_keep_the_recent_video_reserve(self) -> None:
        images = [f"IMG_{number:04}.JPG" for number in range(2000, 2090)]
        old_videos = [f"IMG_{number:04}.MOV" for number in range(1000, 1024)]
        new_videos = [
            "IMG_1100.mp4",
            "IMG_1101.MP4",
            "IMG_1102.m4v",
            "IMG_1103.M4V",
        ]
        provider, client = self._provider(
            {"DCIM": ["101APPLE"], "DCIM/101APPLE": images + old_videos + new_videos}
        )

        items = provider.list_media()

        self.assertEqual(len(items), 100)
        self.assertEqual(sum(item.kind == "image" for item in items), 80)
        selected_videos = {item.filename for item in items if item.kind == "video"}
        self.assertEqual(len(selected_videos), 20)
        self.assertEqual(
            selected_videos,
            set(new_videos) | {f"IMG_{number:04}.MOV" for number in range(1008, 1024)},
        )
        self.assertEqual(client.file_info.call_count, 100)

    def test_directory_numbers_still_determine_scan_and_candidate_priority(self) -> None:
        older_images = [f"IMG_{number:04}.JPG" for number in range(1000, 1099)]
        provider, client = self._provider(
            {
                "DCIM": ["99APPLE", "100APPLE", "101APPLE"],
                "DCIM/101APPLE": ["IMG_0001.JPG", "IMG_0002.MOV"],
                "DCIM/100APPLE": older_images,
                "DCIM/99APPLE": [f"IMG_{number:04}.JPG" for number in range(9000, 9100)],
            }
        )

        items = provider.list_media()

        self.assertEqual(len(items), 100)
        self.assertEqual(
            [call.args[0] for call in client.list_directory.call_args_list],
            ["DCIM", "DCIM/101APPLE", "DCIM/100APPLE"],
        )
        selected_paths = {item.id for item in items}
        self.assertIn("DCIM/101APPLE/IMG_0001.JPG", selected_paths)
        self.assertIn("DCIM/101APPLE/IMG_0002.MOV", selected_paths)
        self.assertNotIn("DCIM/100APPLE/IMG_1000.JPG", selected_paths)

    def test_numberless_video_names_do_not_borrow_extension_digits(self) -> None:
        images = [f"IMG_{number:04}.JPG" for number in range(100, 180)]
        numbered_videos = [f"IMG_{number:04}.MOV" for number in range(1, 21)]
        provider, _client = self._provider(
            {
                "DCIM": ["101APPLE"],
                "DCIM/101APPLE": images + numbered_videos + ["clip.MP4", "clip.M4V"],
            }
        )

        items = provider.list_media()

        self.assertEqual(len(items), 100)
        self.assertEqual(
            {item.filename for item in items if item.kind == "video"},
            set(numbered_videos),
        )


if __name__ == "__main__":
    unittest.main()

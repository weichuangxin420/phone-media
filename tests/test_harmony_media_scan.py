from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import app


DEVICE_ID = "68Q0000000000000"
MEDIA_ROOT = "/mnt/data/100/media_fuse/Photo"


def _completed(stdout: str = "", returncode: int = 0, stderr: str = ""):
    return subprocess.CompletedProcess(
        args=["hdc"],
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )


def _ok(rows: str = "", returncode: int = 0):
    """模拟一次成功的 hdc 扫描输出（必须带成功标记）。"""
    if rows and not rows.endswith("\n"):
        rows += "\n"
    return _completed(rows + app.HarmonyMediaProvider.MEDIA_SCAN_OK + "\n", returncode)


class HarmonyMediaScanTests(unittest.TestCase):
    """鸿蒙整库扫描：find -printf 快路径 + stat 管道回退。

    真机实测（ALT-AL10、3109 个文件）：
    - `find -print0 | xargs -0 stat -c '%Y|%s|%n'`：约 6.6 秒；
    - `find -printf '%T@|%s|%p\n'`：约 4.5 秒（省掉每个文件一个 stat 进程）。
    -printf 是 GNU/busybox 扩展，不是所有机型的 find 都支持，因此快路径拿不到
    任何条目时必须回退到 stat 管道。快路径保留小数秒，用于排序和缩略图失效。
    """

    def setUp(self) -> None:
        self.provider = app.HarmonyMediaProvider(DEVICE_ID, "测试鸿蒙设备")
        self.addCleanup(self.provider.close)
        self.provider.media_root = MEDIA_ROOT
        self.calls: list[dict] = []

    def _install_hdc(self, handler):
        def fake_run_hdc(arguments, *, identifier=None, timeout=30):
            script = arguments[1] if len(arguments) > 1 else ""
            self.calls.append(
                {
                    "arguments": list(arguments),
                    "identifier": identifier,
                    "timeout": timeout,
                    "script": script,
                }
            )
            if script.startswith("stat -c '%F' "):
                return _completed("directory\n")
            return handler(script)

        self.provider._run_hdc = fake_run_hdc  # type: ignore[method-assign]

    @staticmethod
    def _device() -> app.HarmonyDevice:
        return app.HarmonyDevice(DEVICE_ID, "connected", "测试鸿蒙设备")

    def _scan_scripts(self) -> list[str]:
        return [
            call["script"]
            for call in self.calls
            if "pmd_scan_$$" in call["script"]
        ]

    def _list(self) -> tuple[list[object], bool]:
        return self.provider._list_direct_media(self._device())

    def test_media_scan_command_shapes(self) -> None:
        fast = self.provider._media_scan_command(MEDIA_ROOT, fast=True)
        self.assertIn(f"find {MEDIA_ROOT} -type f", fast)
        self.assertIn("-printf '%T@|%s|%p\\n'", fast)
        self.assertIn("LC_ALL=C sort -t '|' -k1,1nr -k2,2nr -k3", fast)
        self.assertIn(
            f"head -n {app.HarmonyMediaProvider.MEDIA_SCAN_LIMIT}",
            fast,
        )
        # 关键：不能再让管道末端的 head 决定退出码；find/sort 的状态必须显式
        # 检查并 exit。静态复核发现旧命令在权限错误时会返回 rc=0。
        self.assertIn('d=/data/local/tmp; [ -w "$d" ] || d=/tmp', fast)
        self.assertIn("find_rc=$?", fast)
        self.assertIn("sort_rc=$?", fast)
        self.assertIn("then echo PMD_SCAN_FAIL:find; exit 1; fi", fast)
        self.assertIn("then echo PMD_SCAN_FAIL:sort; exit 1; fi", fast)
        self.assertIn("then echo PMD_SCAN_FAIL:head; exit 1; fi", fast)
        self.assertIn("echo PMD_SCAN_OK", fast)
        # hdc 不传播远端退出码，必须用 stdout 成功标记判定。
        self.assertNotIn("-print0", fast)

        legacy = self.provider._media_scan_command(MEDIA_ROOT, fast=False)
        self.assertIn("-print0", legacy)
        self.assertIn("xargs -0 stat -c '%Y|%s|%n'", legacy)
        self.assertIn("sort -t '|' -k1,1nr", legacy)
        self.assertIn('d=/data/local/tmp; [ -w "$d" ] || d=/tmp', legacy)
        self.assertIn("find_rc=$?", legacy)
        self.assertIn("xargs_rc=$?", legacy)
        # 空相册不能让 xargs 以“无参数 stat”失败，也不能让 sort 读不存在的文件。
        self.assertIn('printf \'\' > "$rows"', legacy)
        self.assertIn('[ -s "$tmp" ]', legacy)
        self.assertIn("then echo PMD_SCAN_FAIL:find; exit 1; fi", legacy)
        self.assertIn("then echo PMD_SCAN_FAIL:xargs; exit 1; fi", legacy)
        self.assertIn("then echo PMD_SCAN_FAIL:sort; exit 1; fi", legacy)
        self.assertIn("echo PMD_SCAN_OK", legacy)
        self.assertNotIn("-printf", legacy)

        spaced = self.provider._media_scan_command("/mnt/a b/Photo", fast=True)
        self.assertIn("'/mnt/a b/Photo'", spaced)

    def test_fast_path_parses_printf_rows(self) -> None:
        fast_output = (
            f"1792997132.666789055|951251|{MEDIA_ROOT}/截图/screenshot_20261026_144532_com.x.jpg\n"
            f"1792982624.000000000|18403011|{MEDIA_ROOT}/屏幕录制/SVID_20261026_144337_1.mp4\n"
        )
        self._install_hdc(lambda script: _ok(fast_output))

        items, direct_supported = self._list()

        self.assertTrue(direct_supported)
        self.assertEqual(len(items), 2)
        self.assertEqual(self._scan_scripts(), [
            self.provider._media_scan_command(MEDIA_ROOT, fast=True)
        ])
        # 文件版本保留小数秒，与从文件名提取的拍摄时间无关。
        self.assertEqual(items[0].filename, "screenshot_20261026_144532_com.x.jpg")
        self.assertEqual(items[0].modified_at, 1792997132.666789055)
        self.assertEqual(items[0].size, 951251)
        self.assertEqual(items[1].kind, "video")
        # 记录写回后，指纹/缩略图/复制都依赖 remote_path。
        self.assertEqual(
            self.provider.records[items[0].id].remote_path,
            f"{MEDIA_ROOT}/截图/screenshot_20261026_144532_com.x.jpg",
        )

    def test_changed_screenshot_album_merges_with_other_media_and_caps_at_100(self) -> None:
        shots = f"{MEDIA_ROOT}/截图"
        camera = f"{MEDIA_ROOT}/相机"
        device = self._device()
        self.provider._authorized_device = self._device
        self.provider._album_revisions = {"old": {camera: 1, shots: 2}, "new": {camera: 1, shots: 3}}
        previous = self.provider._direct_media_items(device, [
            (1792997000, 20, f"{shots}/a.png"),
            *((1792996000 - i, 5, f"{camera}/{i}.jpg") for i in range(99)),
        ])
        self._install_hdc(lambda _: _ok(f"1792997001|35|{shots}/b.png\n1792997000|20|{shots}/a.png"))
        result = self.provider.list_media_delta("old", "new", previous)
        self.assertEqual(len(self._scan_scripts()), 1)
        self.assertIn(f"find '{shots}' -type f", self._scan_scripts()[0])
        self.assertEqual(len(result), 100)
        self.assertEqual(result[0].filename, "b.png")
        self.assertEqual([item.id for item in result[1:]], [item.id for item in previous[:-1]])
        self.assertEqual(self.provider.records[result[0].id].remote_path, f"{shots}/b.png")
        self.assertNotIn(previous[-1].id, self.provider.records)

    def test_album_deletion_multiple_changes_and_scan_errors_force_full_scan(self) -> None:
        shots = f"{MEDIA_ROOT}/截图"
        camera = f"{MEDIA_ROOT}/相机"
        self.provider._authorized_device = self._device
        self.provider._album_revisions = {
            "old": {camera: 1, shots: 2}, "new": {camera: 1, shots: 3},
            "deleted": {camera: 1}, "both": {camera: 2, shots: 3},
        }
        previous = self.provider._direct_media_items(self._device(), [(1792997000, 20, f"{shots}/a.png")])
        self._install_hdc(lambda _: _ok(f"1792997001|35|{shots}/b.png"))
        for key in ("deleted", "both", "missing"):
            self.assertIsNone(self.provider.list_media_delta("old", key, previous))
        self.assertEqual(self._scan_scripts(), [])
        self.assertIsNone(self.provider.list_media_delta("old", "new", previous))
        self._install_hdc(lambda _: _completed("[Fail]"))
        self.assertIsNone(self.provider.list_media_delta("old", "new", previous))
        self.assertEqual(list(self.provider.records), [previous[0].id])

    def test_delta_matches_full_scan_for_subseconds_ties_and_candidate_cutoff(self) -> None:
        shots, camera = f"{MEDIA_ROOT}/截图", f"{MEDIA_ROOT}/相机"
        p = self.provider
        p._authorized_device = self._device
        p._album_revisions = {"old": {camera: "1", shots: "2"}, "new": {camera: "1", shots: "3"}}
        now = 1792997000
        cases = [
            [(now - 1.1, 10, f"{camera}/c.png"), (now - 1.9, 10, f"{shots}/a.png")],
            [(now - 1, 20, f"{camera}/c.png"), (now - 1, 10, f"{shots}/a.png")],
            # 第 400 行的文件名时间靠前，加入新图后仍应被挤出全局候选集合。
            [(now - 1 - i, 12, f"{camera}/c{i}.jpg") for i in range(399)]
            + [(now - 405, 10, f"{camera}/IMG_20261230_210759.jpg")],
        ]
        for rows in cases:
            previous = p._direct_media_items(self._device(), rows)
            added = (now, 11, f"{shots}/new.png")
            fresh = [added] + rows
            output = "\n".join(f"{ts}|{size}|{path}" for ts, size, path in fresh if path.startswith(shots))
            self._install_hdc(lambda _: _ok(output))
            delta = p.list_media_delta("old", "new", previous)
            self.assertIsNotNone(delta)
            self.assertLessEqual(len(p._direct_rows), 400)
            full = p._direct_media_items(self._device(), fresh[:400])
            self.assertEqual(delta, full)
            self.assertEqual(full[0].filename, "new.png")
            self.assertEqual(full[1].filename, "c.png" if len(rows) == 2 else "c0.jpg")
        p.reset_device_state()
        self.assertEqual(p._direct_rows, [])

    def test_delta_reloads_overwritten_file_even_if_name_and_size_are_unchanged(self) -> None:
        shots = f"{MEDIA_ROOT}/截图"
        name = f"{shots}/screenshot_20261230_210800.png"
        p = self.provider
        p._authorized_device = self._device
        p._album_revisions = {"old": {shots: "1"}, "new": {shots: "2"}}
        temp = self.enterContext(tempfile.TemporaryDirectory())
        p.thumbnail_directory = Path(temp) / "thumb"
        p.preview_directory = Path(temp) / "preview"
        data = (Path(__file__).resolve().parents[1] / "assets/app-icon.png").read_bytes()
        original = p._direct_media_items(self._device(), [(1792997000.1, len(data), name)])
        pulls = []
        def pull(item, destination, **kwargs):
            pulls.append(item.modified_at)
            destination.write_bytes(data)
            return destination
        p._pull_to = pull
        self.assertTrue(p.ensure_thumbnails(original))
        self._install_hdc(lambda _: _ok(f"1792997000.1005|{len(data)}|{name}"))
        updated = p.list_media_delta("old", "new", original)
        self.assertEqual(original[0].id, updated[0].id)
        self.assertEqual(original[0].created_at, updated[0].created_at)
        self.assertNotIn(original[0].id, p.thumbnail_attempted_ids)
        self.assertTrue(p.ensure_thumbnails(updated))
        self.assertTrue(p.ensure_thumbnails(updated))
        self.assertEqual(pulls, [1792997000.1, 1792997000.1005])

    def test_delta_falls_back_when_candidate_cutoff_moves_backward(self) -> None:
        shots, camera = f"{MEDIA_ROOT}/截图", f"{MEDIA_ROOT}/相机"
        p = self.provider
        p._authorized_device = self._device
        p._album_revisions = {"old": {camera: "1", shots: "2"}, "new": {camera: "1", shots: "3"}}
        rows = [(1792997000 - i, 10, f"{camera}/{i}.jpg") for i in range(399)]
        rows.append((1792996601, 10, f"{shots}/last.png"))
        previous = p._direct_media_items(self._device(), rows)
        self._install_hdc(lambda _: _ok(f"1792996000|10|{shots}/last.png"))
        self.assertIsNone(p.list_media_delta("old", "new", previous))
        self.assertEqual(p._direct_rows, rows)

    def test_falls_back_to_stat_pipeline_when_printf_fails(self) -> None:
        def handler(script: str):
            if "-printf" in script:
                return _completed("find: unknown predicate '-printf'\n", returncode=1)
            return _ok(
                f"1792997132|951251|screenshot_20261026_144532_com.x.jpg\n"
            )

        self._install_hdc(handler)

        items, direct_supported = self._list()

        self.assertTrue(direct_supported)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].modified_at, 1792997132.0)
        scripts = self._scan_scripts()
        self.assertEqual(len(scripts), 2)
        self.assertIn("-printf", scripts[0])
        self.assertIn("-print0", scripts[1])

    def test_fast_error_with_partial_rows_still_falls_back(self) -> None:
        """快路径返回部分行但退出码非零：不能用部分列表，必须走慢路径。"""
        def handler(script: str):
            if "-printf" in script:
                return _completed(
                    f"1792997132|951251|{MEDIA_ROOT}/截图/fast-only.jpg\n",
                    returncode=1,
                )
            return _ok(
                f"1792997100|12|{MEDIA_ROOT}/截图/slow-only.jpg\n"
            )

        self._install_hdc(handler)

        items, direct_supported = self._list()

        self.assertTrue(direct_supported)
        self.assertEqual([item.filename for item in items], ["slow-only.jpg"])
        self.assertEqual(len(self._scan_scripts()), 2)

    def test_nonzero_scan_is_not_treated_as_empty_album(self) -> None:
        """显式退出码非零时即使没有输出，也不能当成真正空相册。"""
        self._install_hdc(lambda script: _completed("", returncode=1))

        with self.assertRaises(app.HarmonyMediaUnavailable):
            self._list()

        self.assertEqual(self.provider.last_scan_error, "HDC 扫描命令返回非零退出码")
        self.assertEqual(len(self._scan_scripts()), 2)

    def test_falls_back_when_printf_returns_no_rows(self) -> None:
        """有些机型的 find 不认 -printf 但只打印到 stderr：输出为空也要回退。"""
        def handler(script: str):
            if "-printf" in script:
                return _ok("")
            return _ok(
                f"1792997132|951251|{MEDIA_ROOT}/截图/screenshot_20261026_144532.jpg\n"
            )

        self._install_hdc(handler)

        items, _ = self._list()

        self.assertEqual(len(items), 1)
        self.assertEqual(len(self._scan_scripts()), 2)

    def test_invalid_rows_are_skipped(self) -> None:
        fast_output = (
            "not-a-line\n"
            f"abc|def|{MEDIA_ROOT}/截图/坏行.jpg\n"
            "1792997132|951251|\n"
            f"1792997132|951251|{MEDIA_ROOT}/截图/screenshot_20261026_144532.jpg\n"
        )
        self._install_hdc(lambda script: _ok(fast_output))

        items, _ = self._list()

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].filename, "screenshot_20261026_144532.jpg")

    def test_ignores_files_without_media_extension(self) -> None:
        fast_output = (
            f"1792997132|12|{MEDIA_ROOT}/截图/notes.txt\n"
            f"1792997131|12|{MEDIA_ROOT}/截图/screenshot_20261026_144531.jpg\n"
        )
        self._install_hdc(lambda script: _ok(fast_output))

        items, _ = self._list()

        self.assertEqual([item.filename for item in items], [
            "screenshot_20261026_144531.jpg"
        ])

    def test_hdc_failure_raises_instead_of_returning_empty_list(self) -> None:
        self._install_hdc(lambda script: _completed("[Fail]ExecuteCommand failed\n"))

        with self.assertRaises(app.HarmonyMediaUnavailable) as context:
            self._list()

        self.assertEqual(
            str(context.exception),
            "鸿蒙媒体库扫描失败，请保持设备解锁并重新连接。",
        )
        self.assertNotIn(DEVICE_ID, str(context.exception))
        self.assertIsNotNone(self.provider.last_scan_error)
        self.assertEqual(len(self._scan_scripts()), 2)

    def test_true_empty_album_is_success(self) -> None:
        """两条路径都成功但没有文件：这是真正空相册，不是扫描失败。"""
        self._install_hdc(lambda script: _ok(""))

        items, direct_supported = self._list()

        self.assertEqual(items, [])
        self.assertTrue(direct_supported)
        self.assertIsNone(self.provider.last_scan_error)
        self.assertEqual(len(self._scan_scripts()), 2)

    def test_unparseable_output_on_both_paths_raises(self) -> None:
        self._install_hdc(lambda script: _ok("not a media row\n"))

        with self.assertRaises(app.HarmonyMediaUnavailable):
            self._list()

        self.assertEqual(self.provider.last_scan_error, "HDC 扫描输出无法解析")
        self.assertEqual(len(self._scan_scripts()), 2)

    def test_previous_success_then_double_failure_still_raises(self) -> None:
        """已有旧列表也不能吞掉失败；渲染层靠 media.list 失败保留旧 items。"""
        self._install_hdc(
            lambda script: _ok(
                f"1792997132|951251|{MEDIA_ROOT}/截图/screenshot_20261026_144532.jpg\n"
            )
        )
        items, _ = self._list()
        self.assertEqual(len(items), 1)

        self._install_hdc(lambda script: _completed("[Fail]ExecuteCommand failed\n"))
        with self.assertRaises(app.HarmonyMediaUnavailable):
            self._list()
        self.assertIsNotNone(self.provider.last_scan_error)

    def test_success_clears_previous_scan_error(self) -> None:
        self._install_hdc(lambda script: _completed("[Fail]ExecuteCommand failed\n"))
        with self.assertRaises(app.HarmonyMediaUnavailable):
            self._list()
        self.assertIsNotNone(self.provider.last_scan_error)

        self._install_hdc(
            lambda script: _ok(
                f"1792997132|951251|{MEDIA_ROOT}/截图/screenshot_20261026_144532.jpg\n"
            )
        )
        items, direct_supported = self._list()

        self.assertTrue(direct_supported)
        self.assertEqual(len(items), 1)
        self.assertIsNone(self.provider.last_scan_error)

    def test_root_probe_failure_skips_scan(self) -> None:
        def fake_run_hdc(arguments, *, identifier=None, timeout=30):
            self.calls.append({"arguments": list(arguments), "script": arguments[1]})
            return _completed("", returncode=1)

        self.provider._run_hdc = fake_run_hdc  # type: ignore[method-assign]

        items, direct_supported = self._list()

        self.assertEqual(items, [])
        self.assertFalse(direct_supported)
        self.assertEqual(self._scan_scripts(), [])

    def test_scan_uses_single_hdc_call_for_success_path(self) -> None:
        fast_output = (
            f"1792997132|951251|{MEDIA_ROOT}/截图/screenshot_20261026_144532.jpg\n"
        )
        self._install_hdc(lambda script: _ok(fast_output))

        self._list()

        self.assertEqual(len(self.calls), 2)  # root 类型探测 + 一次整库扫描
        self.assertEqual(self.calls[1]["identifier"], DEVICE_ID)
        self.assertEqual(self.calls[1]["timeout"], 30)

    def test_missing_success_marker_is_treated_as_failure(self) -> None:
        """hdc 可能把远端失败吞成 rc=0；没有 PMD_SCAN_OK 就不能当成功。"""
        self._install_hdc(
            lambda script: _completed(
                f"1792997132|951251|{MEDIA_ROOT}/截图/partial.jpg\n"
            )
        )

        with self.assertRaises(app.HarmonyMediaUnavailable):
            self._list()

        self.assertEqual(
            self.provider.last_scan_error, "HDC 扫描命令未返回成功标记"
        )
        self.assertEqual(len(self._scan_scripts()), 2)

    def test_failure_marker_wins_over_zero_exit_code(self) -> None:
        self._install_hdc(lambda script: _completed("PMD_SCAN_FAIL:sort\n"))

        with self.assertRaises(app.HarmonyMediaUnavailable):
            self._list()

        self.assertIn("PMD_SCAN_FAIL:sort", self.provider.last_scan_error or "")
        self.assertEqual(len(self._scan_scripts()), 2)

    @unittest.skipIf(os.name == "nt", "需要 POSIX /bin/sh")
    def test_slow_command_succeeds_on_real_empty_directory(self) -> None:
        """用真实 /bin/sh 跑生成的慢路径命令：空目录必须 ok，而不是 sort 读空文件失败。"""
        with tempfile.TemporaryDirectory(prefix="pmd-empty-scan-") as root:
            command = self.provider._media_scan_command(root, fast=False)
            result = subprocess.run(
                ["/bin/sh", "-c", command],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "PMD_SCAN_OK")

    @unittest.skipIf(os.name == "nt", "需要 POSIX /bin/sh")
    def test_fake_hdc_zero_rc_empty_album_is_success(self) -> None:
        """模拟 hdc 固定 rc=0：空目录仍必须靠成功标记判定为真正空相册。"""
        with tempfile.TemporaryDirectory(prefix="pmd-empty-hdc-") as root:
            self.provider.media_root = root

            def fake_run_hdc(arguments, *, identifier=None, timeout=30):
                script = arguments[1] if len(arguments) > 1 else ""
                self.calls.append(
                    {
                        "arguments": list(arguments),
                        "identifier": identifier,
                        "timeout": timeout,
                        "script": script,
                    }
                )
                if script.startswith("stat -c '%F' "):
                    return _completed("directory\n")
                proc = subprocess.run(
                    ["/bin/sh", "-c", script],
                    capture_output=True,
                    text=True,
                    timeout=20,
                    check=False,
                )
                # 故意丢弃真实退出码，模拟 hdc 客户端失败也返回 0。
                return _completed(proc.stdout, returncode=0)

            self.provider._run_hdc = fake_run_hdc  # type: ignore[method-assign]

            items, direct_supported = self._list()

            self.assertEqual(items, [])
            self.assertTrue(direct_supported)
            self.assertIsNone(self.provider.last_scan_error)
            self.assertEqual(len(self._scan_scripts()), 2)


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import hashlib
import subprocess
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


class HarmonyMediaRevisionTests(unittest.TestCase):
    """鸿蒙变更指纹：只为省流量，任何异常都必须退化为完整刷新。

    背景（2026-10-26 真机排查）：鸿蒙媒体列表每次都要在手机上 find 整个媒体库
    （真机约 4.5–7 秒）；桌面端每 3 秒轮询，于是应用几乎一直在扫描，缩略图/预览
    也被同一条 HDC 通道挡住。这里提供「相册目录 mtime 指纹」，让 sidecar 的
    15 秒列表缓存对鸿蒙生效。

    真机补充结论（ALT-AL10 / HarmonyOS media_fuse 视图）：
    - 媒体库根目录的 mtime 每次 stat 都等于「当前时间」（9 次采样每秒 +1 秒），
      纳入指纹会让它每次都变、缓存永不命中，因此根目录必须排除；glob 写法的
      `<root>/*/` 只匹配子目录，结构上就不会带上根目录。
    - 相册子目录的 mtime 空闲时稳定，但精度可能只有整秒。近期变化的目录还需复核。
    - 一级 glob（7 个目录）一次 stat 约 0.09–0.15 秒，与只 stat 一个目录相当；
      二级 glob `<root>/*/*/` 会让手机端 shell 反查每个子目录项，实测 3.1–5.1
      秒（慢约 30 倍），因此只做一级，二级相册变化交给 15 秒兜底。
    """

    def setUp(self) -> None:
        self.provider = app.HarmonyMediaProvider(DEVICE_ID, "测试鸿蒙设备")
        self.addCleanup(self.provider.close)
        self.provider.media_root = MEDIA_ROOT
        self.calls: list[dict] = []

    def _install_hdc(self, stdout: str, returncode: int = 0):
        def fake_run_hdc(arguments, *, identifier=None, timeout=30):
            self.calls.append(
                {
                    "arguments": list(arguments),
                    "identifier": identifier,
                    "timeout": timeout,
                }
            )
            return _completed(stdout, returncode=returncode)

        self.provider._run_hdc = fake_run_hdc  # type: ignore[method-assign]

    def _add_record(self, remote_path: str) -> None:
        item_id = "harmony:" + DEVICE_ID + ":" + hashlib.sha256(
            remote_path.encode("utf-8")
        ).hexdigest()[:24]
        self.provider.records[item_id] = app.HarmonyMediaRecord(
            identifier=DEVICE_ID,
            remote_path=remote_path,
            uri=None,
            transfer_mode="direct",
        )

    def _device(self) -> app.HarmonyDevice:
        return app.HarmonyDevice(DEVICE_ID, "connected", "测试鸿蒙设备")

    def _script(self) -> str:
        return self.calls[0]["arguments"][1]

    @staticmethod
    def _stat_targets(script: str) -> list[str]:
        quoted = script.split("stat -c '", 1)[1].split("' ", 1)[1].rsplit(" 2>/dev/null", 1)[0]
        # 含中文等非 ASCII 字符的路径会被 shlex.quote 包上单引号。
        return [
            token[1:-1] if token.startswith("'") and token.endswith("'") else token
            for token in quoted.split()
        ]

    def test_fingerprint_stats_all_albums_with_a_single_glob(self) -> None:
        """有媒体库根目录时：一次 hdc 里 stat 全部一级子目录并排序限流。"""
        stat_output = (
            "1792982624 /mnt/data/100/media_fuse/Photo/屏幕录制/\n"
            "1792997132 /mnt/data/100/media_fuse/Photo/截图/\n"
        )
        self._install_hdc(stat_output)
        self.provider._authorized_device = self._device  # type: ignore[method-assign]

        revision = self.provider.media_revision()

        expected = hashlib.sha256(stat_output.strip().encode("utf-8")).hexdigest()
        self.assertEqual(revision, expected)
        self.assertEqual(len(self.calls), 1)
        call = self.calls[0]
        self.assertEqual(call["identifier"], DEVICE_ID)
        self.assertEqual(
            call["timeout"], app.HarmonyMediaProvider.MEDIA_REVISION_TIMEOUT_SECONDS
        )
        self.assertEqual(call["arguments"][0], "shell")
        script = call["arguments"][1]
        self.assertIn("date +PMD_NOW=%s", script)
        self.assertIn(f"stat -c '%Y:%s %n' {MEDIA_ROOT}/*/", script)
        self.assertIn("2>/dev/null", script)
        self.assertIn("| sort -rn | head", script, "目录较多时要保留最新相册")
        self.assertIn(
            f"| head -n {app.HarmonyMediaProvider.MEDIA_REVISION_MAX_DIRECTORIES}",
            script,
        )
        # 只出现一次根目录，且后面一定是 /*/（结构上排除了根目录自身）。
        self.assertEqual(script.count(f"{MEDIA_ROOT}"), 1)

    def test_glob_never_stats_the_media_root_itself(self) -> None:
        """根目录 mtime 恒为「当前时间」，绝不能作为 stat 的参数出现。"""
        self._install_hdc("1792982624 /mnt/data/100/media_fuse/Photo/截图/\n")
        self.provider._authorized_device = self._device  # type: ignore[method-assign]

        self.provider.media_revision()

        script = self._script()
        self.assertEqual(self._stat_targets(script), [f"{MEDIA_ROOT}/*/"])
        self.assertNotEqual(self._stat_targets(script), [MEDIA_ROOT])

    def test_fingerprint_changes_when_an_album_mtime_changes(self) -> None:
        self._install_hdc(f"1792982612 {MEDIA_ROOT}/截图/\n")
        self.provider._authorized_device = self._device  # type: ignore[method-assign]
        first = self.provider.media_revision()

        self._install_hdc(f"1792982700 {MEDIA_ROOT}/截图/\n")
        second = self.provider.media_revision()

        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertNotEqual(first, second)

    def test_fingerprint_is_stable_for_unchanged_albums(self) -> None:
        """根目录 mtime 在真机上一直变，但只要子目录没变，指纹必须保持一致。"""
        stat_output = (
            "1792669573 /mnt/data/100/media_fuse/Photo/其它/\n"
            "1792997132 /mnt/data/100/media_fuse/Photo/截图/\n"
        )
        self._install_hdc(stat_output)
        self.provider._authorized_device = self._device  # type: ignore[method-assign]
        first = self.provider.media_revision()
        second = self.provider.media_revision()

        self.assertIsNotNone(first)
        self.assertEqual(first, second)

    def test_poll_skips_unready_devices_and_bounds_revision_history(self) -> None:
        self._install_hdc(f"1792982612 {MEDIA_ROOT}/截图/\n")
        self.assertIsNone(self.provider.poll_media_revision())
        self.assertEqual(self.calls, [])
        self.provider.connection_state = "connected"
        for second in range(10):
            self._install_hdc(f"{1792982612 + second} {MEDIA_ROOT}/截图/\n")
            self.assertIsNotNone(self.provider.poll_media_revision())
        self.assertTrue(all(call["timeout"] == 1 for call in self.calls))
        self.assertLessEqual(len(self.provider._album_revisions), 4)
        self.provider.reset_device_state()
        self.assertFalse(self.provider._album_revisions)

    def test_same_second_burst_rechecked_once_then_stable(self) -> None:
        provider = self.provider
        provider.connection_state = "connected"
        provider._authorized_device = self._device
        def read(now, size=42):
            self._install_hdc(f"PMD_NOW={now}\n1000:{size} {MEDIA_ROOT}/截图/\n800:10 {MEDIA_ROOT}/相机/\n")
            return provider.poll_media_revision()

        first = read(1000)
        self.assertIsNotNone(first)
        self.assertEqual(first, read(1001))
        self.assertNotEqual(first, read(1001, 43), "目录大小改变时不必等到下一秒")
        settled = read(1002)
        self.assertNotEqual(first, settled, "同一秒写入两张图、目录大小不变时仍要复核")
        before = provider._album_revisions[first]
        after = provider._album_revisions[settled]
        self.assertEqual([k for k in after if before[k] != after[k]], [f"{MEDIA_ROOT}/截图"])
        self.assertEqual(settled, read(1100), "时间本身不能让空闲设备反复扫描")
        self._install_hdc("PMD_NOW=1101\n")
        self.assertIsNone(provider.poll_media_revision())

    def test_incomplete_or_invalid_directories_never_trigger_delta(self) -> None:
        self.provider._authorized_device = self._device
        for output in (
            "123 /outside/\n", f"123 {MEDIA_ROOT}/相机/子目录/\n",
            "".join(f"{2000 - n} {MEDIA_ROOT}/{n}/\n" for n in range(32)),
        ):
            self._install_hdc(output)
            self.assertNotIn(self.provider.media_revision(), self.provider._album_revisions)

    def test_returns_none_on_empty_or_failed_output(self) -> None:
        self._install_hdc("")
        self.assertIsNone(self.provider.media_revision())
        self._install_hdc("stat: not found", returncode=1)
        self.assertIsNone(self.provider.media_revision())
        self._install_hdc("\n\n")
        self.assertIsNone(self.provider.media_revision())

    def test_returns_none_when_hdc_raises(self) -> None:
        self.provider._authorized_device = self._device  # type: ignore[method-assign]

        def boom(*_args, **_kwargs):
            raise RuntimeError("HDC 操作超时，请保持鸿蒙设备解锁并重新连接。")

        self.provider._run_hdc = boom  # type: ignore[method-assign]
        self.assertIsNone(self.provider.media_revision())

    def test_returns_none_when_device_is_unavailable(self) -> None:
        self._install_hdc("1792982624 /x\n")

        def offline():
            raise RuntimeError("鸿蒙设备当前不可用：HDC offline")

        self.provider._authorized_device = offline  # type: ignore[method-assign]
        self.assertIsNone(self.provider.media_revision())
        self.assertEqual(self.calls, [])

    def test_fallback_uses_cached_album_directories_without_media_root(self) -> None:
        """媒体库根目录未知（mediatool 回退路径）：退回只用已缓存目录。"""
        self.provider.media_root = None
        self._add_record(f"{MEDIA_ROOT}/截图/screenshot_20261026_104332.jpg")
        self._add_record(f"{MEDIA_ROOT}/屏幕录制/SVID_20261026_104337_1.mp4")
        self._add_record(f"{MEDIA_ROOT}/截图/screenshot_20261026_104340.jpg")
        stat_output = (
            "1792982624 /mnt/data/100/media_fuse/Photo/屏幕录制\n"
            "1792982612 /mnt/data/100/media_fuse/Photo/截图\n"
        )
        self._install_hdc(stat_output)
        self.provider._authorized_device = self._device  # type: ignore[method-assign]

        revision = self.provider.media_revision()

        expected = hashlib.sha256(stat_output.strip().encode("utf-8")).hexdigest()
        self.assertEqual(revision, expected)
        self.assertEqual(
            self._stat_targets(self._script()),
            [f"{MEDIA_ROOT}/屏幕录制", f"{MEDIA_ROOT}/截图"],
        )

    def test_fallback_directories_are_sorted_deduplicated_and_capped(self) -> None:
        self.provider.media_root = None
        for index in range(40):
            self._add_record(f"{MEDIA_ROOT}/album-{index:02d}/file.jpg")
        self._add_record(f"{MEDIA_ROOT}/album-00/file-2.jpg")
        self._install_hdc("0 /x\n")
        self.provider._authorized_device = self._device  # type: ignore[method-assign]

        self.provider.media_revision()

        directories = self._stat_targets(self._script())
        cap = app.HarmonyMediaProvider.MEDIA_REVISION_MAX_DIRECTORIES
        self.assertEqual(len(directories), cap)
        self.assertEqual(directories, sorted(directories))
        self.assertEqual(len(directories), len(set(directories)))
        self.assertEqual(directories[0], f"{MEDIA_ROOT}/album-00")
        self.assertNotIn(MEDIA_ROOT, directories)

    def test_returns_none_without_any_known_directory(self) -> None:
        """首次扫描前既没有根目录也没有已缓存目录：不探测、不发 hdc 调用。"""
        provider = app.HarmonyMediaProvider(DEVICE_ID, "测试鸿蒙设备")
        self.addCleanup(provider.close)
        self.provider = provider
        self._install_hdc("1792982624 /x\n")

        def boom(*_args, **_kwargs):
            raise AssertionError("不应在没有目录时发起 hdc 调用")

        provider._run_hdc = boom  # type: ignore[method-assign]
        provider._authorized_device = boom  # type: ignore[method-assign]
        self.assertIsNone(provider.media_revision())

    def test_cold_probe_only_once_without_direct_media_library(self) -> None:
        self.provider.media_root = None
        self.provider.connection_state = "connected"
        self.provider._authorized_device = self._device
        self._install_hdc("")
        self.assertIsNone(self.provider.media_revision())
        self.assertIsNone(self.provider.media_revision())
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0]["timeout"], 1)

    def test_auto_provider_delegates_to_active_harmony_provider(self) -> None:
        auto = app.AutoMediaProvider()
        self.addCleanup(auto.close)
        harmony = app.HarmonyMediaProvider(DEVICE_ID, "测试鸿蒙设备")
        self.addCleanup(harmony.close)
        key = f"harmony:{DEVICE_ID}"
        auto.providers[key] = harmony
        auto._active_key = key
        auto.active = harmony
        harmony.media_revision = lambda: "fingerprint-1"  # type: ignore[method-assign]
        self.assertEqual(auto.media_revision(), "fingerprint-1")


if __name__ == "__main__":
    unittest.main()

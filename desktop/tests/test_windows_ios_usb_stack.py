"""Windows iPhone USB 替代驱动栈的打包/脚本静态与辅助函数测试。"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "desktop" / "scripts"))
sys.path.insert(0, str(REPO_ROOT / "desktop" / "scripts" / "windows"))

import prepare_windows_ios_usb_stack as stack  # noqa: E402
import package_windows_stage as stage  # noqa: E402

STACK_SRC = REPO_ROOT / "packaging" / "windows" / "ios-usb-stack"


class WindowsIosUsbStackTests(unittest.TestCase):
    def _fake_tree(self, root: Path) -> tuple[Path, Path, Path]:
        packaging = root / "packaging"
        packaging.mkdir()
        source = root / "source"
        source.mkdir()
        (packaging / "bootstrap.ps1").write_text("@{ # PAYLOAD_HASHES\n}", encoding="utf-8")
        entries = []
        for name, data in (("wdi-simple.exe", b"MZfake-wdi"), ("netmuxd.exe", b"MZfake-netmuxd")):
            (source / name).write_bytes(data)
            entries.append(
                {"file": name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            )
        (packaging / "binaries.json").write_text(json.dumps({"files": entries}), encoding="utf-8")
        for name in stack.COPY_FILES:
            (packaging / name).write_text("fake-" + name, encoding="utf-8")
        return packaging, source, root / "dest"

    def test_stage_and_verify_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            packaging, source, dest = self._fake_tree(Path(tmp))
            entries = stack.stage(source, dest, packaging_dir=packaging)
            self.assertEqual(len(entries), 2)
            stack.verify_destination(dest, stack.load_manifest(packaging / "binaries.json"), packaging)
            for name in stack.COPY_FILES:
                self.assertEqual((dest / name).read_text(encoding="utf-8"), "fake-" + name)

    def test_stage_rejects_tampered_binary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            packaging, source, dest = self._fake_tree(Path(tmp))
            (source / "netmuxd.exe").write_bytes(b"tampered")
            with self.assertRaises(SystemExit):
                stack.stage(source, dest, packaging_dir=packaging)

    def test_stage_and_verify_rejects_changed_copy_script(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            packaging, source, dest = self._fake_tree(Path(tmp))
            entries = stack.stage(source, dest, packaging_dir=packaging)
            (dest / "install-ios-usb-stack.ps1").write_text("tampered", encoding="utf-8")
            with self.assertRaises(SystemExit):
                stack.verify_destination(dest, entries, packaging)
            (packaging / "install-ios-usb-stack.ps1").write_text("changed-source", encoding="utf-8")
            (dest / "install-ios-usb-stack.ps1").write_text("changed-source", encoding="utf-8")
            stack.stage(source, dest, packaging_dir=packaging)
            stack.verify_destination(dest, entries, packaging)

    def test_verify_rejects_missing_script(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            packaging, source, dest = self._fake_tree(Path(tmp))
            entries = stack.stage(source, dest, packaging_dir=packaging)
            (dest / "install-ios-usb-stack.ps1").unlink()
            with self.assertRaises(SystemExit):
                stack.verify_destination(dest, entries, packaging)

    def test_manifest_matches_pinned_windows_x64_release(self) -> None:
        tools = {e["file"]: e for e in stack.load_manifest()}
        self.assertEqual(set(tools), {"wdi-simple.exe", "netmuxd.exe", "libusb0.dll", "libusbK.dll"})
        for name, entry in tools.items():
            self.assertRegex(entry["sha256"], "^[0-9a-f]{64}$")
            if name != "wdi-simple.exe":
                self.assertIn("/v0.4.4/netmuxd-x86_64-pc-windows-msvc.zip", entry["source"])
        for path in STACK_SRC.glob("*.ps1"):
            data = path.read_bytes()
            self.assertTrue(data.startswith(b"\xef\xbb\xbf"), path)
            self.assertNotIn(b"\n", data.replace(b"\r\n", b""), path)

    def test_bootstrap_pins_binaries_and_scripts_before_uac(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            packaging, source, dest = self._fake_tree(Path(tmp))
            entries = stack.stage(source, dest, packaging)
            raw = (dest / "setup.ps1").read_bytes()
            self.assertIn(hashlib.sha256(raw).hexdigest(), (dest / "usb.nsh").read_text())
            for name in ("install-ios-usb-stack.ps1", "uninstall-ios-usb-stack.ps1", "netmuxd.exe"):
                self.assertIn(stack.sha256_file(dest / name).encode(), raw)
            for name in ("setup.ps1", "usb.nsh"):
                file = dest / name
                saved = file.read_bytes()
                file.write_bytes(saved + b"x")
                with self.assertRaises(SystemExit):
                    stack.verify_destination(dest, entries, packaging)
                file.write_bytes(saved)

    def test_staging_requires_stack_and_passes_option_in_both_builders(self) -> None:
        for rel in (
            "wdi-simple.exe",
            "netmuxd.exe",
            "install-ios-usb-stack.ps1",
            "uninstall-ios-usb-stack.ps1",
            "README.txt",
            "THIRD-PARTY-NOTICES.txt",
        ):
            self.assertIn("resources/app/native/ios-usb-stack/" + rel, stage.REQUIRED_STAGING_FILES)
        self.assertIn("--ios-usb-stack-dir", (REPO_ROOT / "desktop/scripts/windows/package_windows_stage.py").read_text(encoding="utf-8"))
        ps1 = (REPO_ROOT / "desktop/scripts/package_windows_app.ps1").read_text(encoding="utf-8")
        self.assertIn("--ios-usb-stack-dir", ps1)
        self.assertIn("$IosUsbStackDir", ps1)
        sh = (REPO_ROOT / "desktop/scripts/package_windows_app.sh").read_text(encoding="utf-8")
        self.assertIn("--ios-usb-stack-dir", sh)
        self.assertIn("prepare_windows_ios_usb_stack.py", sh)


    def test_installer_defaults_and_silent_upgrade(self) -> None:
        nsi = (REPO_ROOT / "desktop/scripts/windows/installer.nsi").read_text()
        init = nsi.split("Function .onInit")[1].split("FunctionEnd")[0]
        self.assertIn("StrCpy $IosUsbStackState ${BST_CHECKED}", init)
        self.assertIn("StrCpy $UsbLoginState ${BST_CHECKED}", init)
        self.assertRegex(init, r"\$\{If\} \$\{Silent\}\s+StrCpy \$IosUsbStackState \$\{BST_UNCHECKED\}")
        self.assertIn("/EnableIosUsbStack", init)
        self.assertIn("/NoIosUsbLogin", init)
        self.assertIn("RunUsbSetup Install", nsi)
        self.assertLess(nsi.index("RunUsbSetup Remove"), nsi.index('Delete "$DESKTOP', nsi.index("uninstall_owned:")))
        self.assertIn("${USB_SHA}", nsi)
        self.assertIn("Sysnative", nsi)
        self.assertIn('SetErrorLevel $0', nsi)
        self.assertNotIn("-File \"$INSTDIR", nsi.split("!macro RunUsbSetup")[1].split("!macroend")[0])

    def test_bootstrap_does_not_elevate_a_mutable_script(self) -> None:
        script = (STACK_SRC / "bootstrap.ps1").read_text()
        self.assertIn("-Verb RunAs", script)
        self.assertIn("if ($Silent) { exit 12 }", script)
        self.assertNotIn("-File $PSCommandPath", script)
        self.assertIn("ReparsePoint", script)
        self.assertIn("GetOwner(", script)
        self.assertLess(script.index("if ($hash -ne $expected"), script.index("WriteAllBytes"))
        self.assertNotIn("idevice_id.exe", script)
        self.assertIn("setup.lock", script)

    def test_offline_upgrade_retains_previous_phone_without_rebinding(self) -> None:
        script = (STACK_SRC / "install-ios-usb-stack.ps1").read_text()
        self.assertIn("$offlineUpgrade = !$phones.Count -and $state -and $state.phase -eq 'ready'", script)
        self.assertIn("if ($State.phase -eq 'waiting')", script)
        self.assertLess(script.index("exit 14"), script.index("wdi-simple.exe"))
        self.assertIn('$0 == "14"', (REPO_ROOT / "desktop/scripts/windows/installer.nsi").read_text())

    def test_wait_and_bind_require_one_matching_device(self) -> None:
        script = (STACK_SRC / "install-ios-usb-stack.ps1").read_text()
        self.assertIn("if ($phones.Count -gt 1) { exit 2 }", script)
        self.assertIn("if ($Deferred -and (!$state -or $state.phase -ne 'waiting'))", script)
        self.assertIn("New-ScheduledTaskTrigger -Once", script)
        self.assertIn("exit 10", script)
        self.assertLess(script.index("Save-Record $state"), script.index("Stop-Service"))
        self.assertLess(script.index("Remove-StackTask $PendingTask"), script.index("wdi-simple.exe"))
        self.assertIn("$now[0].DeviceID -ne $state.instance", script)
        self.assertIn("$same[0].Service -eq 'libusb0'", script)
        self.assertLess(script.index("if (Test-MuxDevice $state.instance)"), script.index("$state.phase = 'ready'"))
        self.assertIn("ListDevices", script)
        self.assertIn("New-ScheduledTaskTrigger -AtLogOn", script)
        self.assertIn("-LogonType Interactive -RunLevel Limited", script)
        self.assertIn("-ErrorAction Stop", script)
        self.assertIn("Stop-OwnedMux", script)

    def test_mux_is_loopback_only_and_never_adds_portproxy(self) -> None:
        start = (STACK_SRC / "start-netmuxd.ps1").read_text()
        self.assertIn("--libusbk --disable-mdns --host 127.0.0.1 --port 27015", start)
        self.assertIn("if ($owner.Name -notin $apple) { exit 3 }", start)
        for path in STACK_SRC.glob("*.ps1"):
            if path.name != "remove-legacy-stack.ps1":
                self.assertNotIn("portproxy", path.read_text())
        legacy = (STACK_SRC / "remove-legacy-stack.ps1").read_text()
        self.assertIn("'portproxy', 'delete'", legacy)
        self.assertNotIn("/delete-driver", legacy)

    def test_restore_fails_closed_and_never_guesses_the_phone(self) -> None:
        common = (STACK_SRC / "common.ps1").read_text()
        uninstall = (STACK_SRC / "uninstall-ios-usb-stack.ps1").read_text()
        self.assertIn("Restore-Binding $state.instance", uninstall)
        self.assertIn("if ($state.phase -ne 'waiting')", uninstall)
        self.assertIn("exit 7", uninstall)
        self.assertIn("Where-Object DeviceID -eq $Instance", common)
        self.assertIn("if ($phone.Count -ne 1)", common)
        self.assertIn("if ($phone[0].Service -eq 'libusb0')", common)
        self.assertIn("Service -eq 'usbccgp'", common)
        self.assertIn("WaitForExit(5000)", common)
        self.assertNotIn("/delete-driver", common)

    def test_driver_check_is_read_only_and_redacts_identifiers(self) -> None:
        script = (STACK_SRC / "check-driver.ps1").read_text()
        self.assertNotRegex(script, r"(?i)(Stop-Process|Start-Process|pnputil|Set-Content|Register-ScheduledTask|wdi-simple)")
        self.assertIn("idevice_id.exe", script)
        self.assertIn("-eq $serial", script)
        statuses = set(re.findall(r"return '([a-zA-Z]+)'", script))
        self.assertIn("netmuxd", statuses)
        self.assertIn("apple", statuses)
        ui = (REPO_ROOT / "desktop/src/shared/iphone-driver.ts").read_text()
        for status in statuses - {"failed"}:
            self.assertIn(f'["{status}",', ui)

if __name__ == "__main__":
    unittest.main()

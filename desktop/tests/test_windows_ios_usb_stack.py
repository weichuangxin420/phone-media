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
        entries = []
        for name, data in (("wdi-simple.exe", b"MZfake-wdi"), ("usbmuxd.exe", b"MZfake-usbmuxd")):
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
            stack.verify_destination(dest, stack.load_manifest(packaging / "binaries.json"))
            for name in stack.COPY_FILES:
                self.assertEqual((dest / name).read_text(encoding="utf-8"), "fake-" + name)

    def test_stage_rejects_tampered_binary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            packaging, source, dest = self._fake_tree(Path(tmp))
            (source / "usbmuxd.exe").write_bytes(b"tampered")
            with self.assertRaises(SystemExit):
                stack.stage(source, dest, packaging_dir=packaging)

    def test_verify_rejects_missing_script(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            packaging, source, dest = self._fake_tree(Path(tmp))
            entries = stack.stage(source, dest, packaging_dir=packaging)
            (dest / "install-ios-usb-stack.ps1").unlink()
            with self.assertRaises(SystemExit):
                stack.verify_destination(dest, entries)

    def test_manifest_and_scripts_hash_constants_agree(self) -> None:
        entries = json.loads((STACK_SRC / "binaries.json").read_text(encoding="utf-8"))["files"]
        by_name = {entry["file"]: entry for entry in entries}
        self.assertEqual(set(by_name), {"wdi-simple.exe", "usbmuxd.exe"})
        install = (STACK_SRC / "install-ios-usb-stack.ps1").read_text(encoding="utf-8")
        self.assertIn(by_name["wdi-simple.exe"]["sha256"], install)
        self.assertIn(by_name["usbmuxd.exe"]["sha256"], install)
        self.assertRegex(install, r"VID_05AC&PID_12A8")
        self.assertIn("PMD_Usbmuxd_Qvh", install)
        self.assertIn("EnableIosUsbStack", (REPO_ROOT / "desktop" / "scripts" / "windows" / "installer.nsi").read_text(encoding="utf-8"))

    def test_installer_exposes_checkbox_silent_switch_and_cleanup(self) -> None:
        nsi = (REPO_ROOT / "desktop" / "scripts" / "windows" / "installer.nsi").read_text(encoding="utf-8")
        self.assertIn("Var IosUsbStackCheckbox", nsi)
        self.assertIn("Var IosUsbStackState", nsi)
        self.assertIn("安装 iPhone USB 替代驱动栈", nsi)
        self.assertRegex(nsi, r'GetOptions\}\s+\$CMDLINE\s+"/EnableIosUsbStack"\s+\$0')
        self.assertIn("resources\\app\\native\\ios-usb-stack\\install-ios-usb-stack.ps1", nsi)
        self.assertIn("resources\\app\\native\\ios-usb-stack\\uninstall-ios-usb-stack.ps1", nsi)
        self.assertIn("uninstall_ios_stack_done", nsi)
        self.assertIn("remove-stack.ps1", nsi)

    def test_staging_requires_stack_and_passes_option_in_both_builders(self) -> None:
        for rel in (
            "wdi-simple.exe",
            "usbmuxd.exe",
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

    def test_install_records_state_before_system_changes(self) -> None:
        install = (STACK_SRC / "install-ios-usb-stack.ps1").read_text(encoding="utf-8")
        early_state = install.index("$state | ConvertTo-Json | Set-Content")
        first_apple_stop = install.index("foreach ($name in @('AppleDevices'")
        wdi_bind = install.index("$wdiArgs = @(")
        self.assertLess(early_state, first_apple_stop)
        self.assertLess(early_state, wdi_bind)
        self.assertEqual(install.count("$state | ConvertTo-Json | Set-Content"), 2)
        self.assertIn("complete = $false", install)
        self.assertIn("$state['complete'] = $true", install)
        # 任何 svchost 监听者都必须已有 27015 portproxy 规则，不能无条件放行。
        self.assertEqual(install.count("$owner.ProcessName -ieq 'svchost') -and $hasProxyRule"), 2)
        self.assertNotIn("$owner.ProcessName -ieq 'svchost')) { continue }", install)
        self.assertIn("$earlyOwners = @(Get-NetTCPConnection -LocalPort $ProxyPort", install)
        self.assertIn("exit 3", install)

    def test_installer_uses_64bit_powershell_and_boot_trigger(self) -> None:
        nsi = (REPO_ROOT / "desktop" / "scripts" / "windows" / "installer.nsi").read_text(encoding="utf-8")
        self.assertEqual(nsi.count("!insertmacro InitPowerShellExe"), 2)
        self.assertIn("WINDIR\\Sysnative\\WindowsPowerShell\\v1.0\\powershell.exe", nsi)
        self.assertIn("$SYSDIR\\WindowsPowerShell\\v1.0\\powershell.exe", nsi)
        self.assertNotIn("\"$SYSDIR\\WindowsPowerShell\\v1.0\\powershell.exe\" -NoProfile", nsi)
        install = (STACK_SRC / "install-ios-usb-stack.ps1").read_text(encoding="utf-8")
        self.assertIn("New-ScheduledTaskTrigger -AtStartup", install)
        self.assertIn("-Trigger $trigger", install)
        self.assertIn("-AllowStartIfOnBatteries -DontStopIfGoingOnBatteries", install)
        self.assertIn("ps64=' + [Environment]::Is64BitProcess", install)

    def test_installer_hardens_stack_dir_and_ports(self) -> None:
        install = (STACK_SRC / "install-ios-usb-stack.ps1").read_text(encoding="utf-8")
        self.assertIn("function Assert-AdminOwnedDirectory", install)
        self.assertIn("GetOwner([System.Security.Principal.SecurityIdentifier]).Value", install)
        self.assertIn("[System.IO.FileAttributes]::ReparsePoint", install)
        self.assertIn("icacls $StackRoot /inheritance:r", install)
        self.assertIn("S-1-5-32-544:(OI)(CI)F", install)
        self.assertIn("S-1-5-18:(OI)(CI)F", install)
        self.assertEqual(install.count("127\\.0\\.0\\.1\\s+27015\\s+127\\.0\\.0\\.1\\s+37015"), 2)
        self.assertIn("PORT_CONFLICT: 127.0.0.1:37015", install)
        self.assertIn("$listenerExe -ieq $targetExe", install)
        self.assertIn("$script:LastNetshExit", install)
        self.assertIn("PORTPROXY_ADD_FAILED", install)
        self.assertIn("PORTPROXY_VERIFY_FAILED", install)
        self.assertIn("$udidLines.Count -eq 0", install)

    def test_install_task_avoids_usb_verbose_logging_and_retries_udid(self) -> None:
        install = (STACK_SRC / "install-ios-usb-stack.ps1").read_text(encoding="utf-8")
        self.assertIn("$taskArgs = '-f -t -p -l \"' + $taskLog + '\"'", install)
        self.assertNotIn("-v -v -w", install)
        self.assertIn("for ($attempt = 0; $attempt -lt 40; $attempt++)", install)
        self.assertIn("Start-Sleep -Milliseconds 500", install)
        self.assertIn("after 20s", install)
        self.assertIn("$wdiArgs = @('-d', $wdiWork, '-n', $DriverLabel", install)
        self.assertIn("Join-Path $stateDir 'wdi-work'", install)
        self.assertIn("Remove-Item -LiteralPath $wdiWork -Recurse -Force -ErrorAction Stop", install)

    def test_uninstall_script_supports_pending_driver_restore(self) -> None:
        uninstall = (STACK_SRC / "uninstall-ios-usb-stack.ps1").read_text(encoding="utf-8")
        self.assertIn("pnputil /remove-device", uninstall)
        self.assertIn("pnputil /scan-devices", uninstall)
        self.assertIn("driver-restore-pending.txt", uninstall)
        self.assertIn("exit 7", uninstall)
        self.assertIn("remove-stack.ps1", uninstall)
        self.assertIn("recordedInstance", uninstall)
        self.assertIn("$svcAfter -eq 'usbccgp'", uninstall)
        self.assertIn("device restore not confirmed", uninstall)
        self.assertNotIn("if ($before -match '27015')", uninstall)
        self.assertEqual(uninstall.count("127\\.0\\.0\\.1\\s+27015\\s+127\\.0\\.0\\.1\\s+37015"), 2)

    def test_cmd_launchers_use_crlf(self) -> None:
        for name in ("install-ios-usb-stack.cmd", "uninstall-ios-usb-stack.cmd"):
            raw = (STACK_SRC / name).read_bytes()
            self.assertIn(b"\r\n", raw)
            self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))


if __name__ == "__main__":
    unittest.main()

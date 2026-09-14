"""Apple support and USB repair flows stub all OS actions; they never modify Windows."""
import os
from pathlib import Path
import shutil
import subprocess
import unittest

REPO = Path(__file__).resolve().parents[1]
SETUP = REPO / 'packaging/windows/setup_windows.ps1'
WINDOWS_BUILD = REPO / 'scripts/build_windows_portable.ps1'
SHELL_BUILD = REPO / 'scripts/build_windows_portable.sh'
BUILD_HELPERS = REPO / 'scripts/windows_build_helpers.py'
POWERSHELL = os.environ.get('PHONE_MEDIA_TEST_POWERSHELL') or shutil.which('powershell.exe') or shutil.which('pwsh')


class WindowsSetupTests(unittest.TestCase):
    def test_unicode_encoding_and_menu_wiring(self):
        raw = SETUP.read_bytes()
        self.assertTrue(raw.startswith(b'\xef\xbb\xbf'))
        source = raw.decode('utf-8-sig')
        self.assertIn("'2' { Check-BundledAppleDevices }", source)
        self.assertIn("'3' { Install-BundledAppleDevices }", source)
        self.assertIn("'4' { Check-BundledAppleUsbDriver }", source)
        self.assertIn("'5' { Install-AppleUsbDriver }", source)
        self.assertIn("'AppleDevicesOfflineCheck' { Check-BundledAppleDevices; exit 0 }", source)
        self.assertIn("'InstallAppleDevicesOffline' { Install-BundledAppleDevices; exit 0 }", source)
        self.assertIn("'AppleUsbDriverCheck' { Check-BundledAppleUsbDriver; exit 0 }", source)
        self.assertIn("'InstallAppleUsbDriver' { Install-AppleUsbDriver; exit 0 }", source)
        self.assertIn("'6' { Show-AppleConnectionDiagnostics }", source)
        self.assertIn("'AppleConnectionCheck' { Show-AppleConnectionDiagnostics; exit 0 }", source)
        self.assertIn('iPhone 连接诊断（只读，不会安装、卸载或修改驱动）', source)
        self.assertIn('不会安装 iTunes', source)
        self.assertIn("'apple-devices-offline\\install.ps1'", source)
        self.assertIn("'apple-usb-driver\\install.ps1'", source)
        self.assertNotIn('iTunes64Setup.exe', source)

    def test_connection_guide_is_packaged_by_both_windows_builders(self):
        self.assertIn('iPhone连接排查.md', WINDOWS_BUILD.read_text(encoding='utf-8-sig'))
        self.assertIn('iPhone连接排查.md', SHELL_BUILD.read_text(encoding='utf-8'))
        for builder in (WINDOWS_BUILD, SHELL_BUILD):
            source = builder.read_text(encoding='utf-8-sig' if builder.suffix == '.ps1' else 'utf-8')
            self.assertIn('stage-apple-offline', source)
        helpers = BUILD_HELPERS.read_text(encoding='utf-8')
        self.assertIn('安装AppleDevices.cmd', helpers)
        self.assertIn('检查USB驱动包.cmd', helpers)

    @unittest.skipUnless(POWERSHELL, 'PowerShell required; set PHONE_MEDIA_TEST_POWERSHELL')
    def test_installer_flow_with_os_actions_stubbed(self):
        result = subprocess.run(
            [POWERSHELL, '-NoLogo', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
             '-File', str(REPO / 'tests/windows_setup_cases.ps1'), '-SetupScript', str(SETUP)],
            capture_output=True, timeout=30, encoding='utf-8', errors='replace',
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('WINDOWS_SETUP_FLOW_OK apple_cases=6 diagnostic_cases=3', result.stdout)


if __name__ == '__main__':
    unittest.main()

"""Volantis/iPA 解析、下载与校验的离线测试；不连接真实手机。"""
import asyncio
import hashlib
import io
import json
import os
import plistlib
import sys
import tempfile
import threading
import types
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
import ios_app_install as mod
import ios_install_runtime as runtime_mod


def make_ipa(bundle_id: str = "com.example.demo", version: str | None = "1.2.3") -> bytes:
    output = io.BytesIO()
    plist: dict[str, str] = {
        "CFBundleIdentifier": bundle_id,
        "CFBundleVersion": "42",
        "CFBundleDisplayName": "演示应用",
    }
    if version is not None:
        plist["CFBundleShortVersionString"] = version
    info = plistlib.dumps(plist)
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("Payload/Demo.app/Info.plist", info)
        archive.writestr("Payload/Demo.app/Demo", b"binary")
    return output.getvalue()


class ManifestTests(unittest.TestCase):
    def test_volantis_page_resolves_manifest_and_api_size(self):
        api = {
            "success": True,
            "errorCode": 0,
            "result": {
                "platform": "iOS",
                "downloadUrl": "itms-services://?action=download-manifest&url=https%3A%2F%2Fofs-pub.pdd.net%2Fvolantis-common%2Fios%2Ftest.plist",
                "size": 12345,
                "md5": "0123456789abcdef0123456789abcdef",
                "moduleName": "iOS用户端",
            },
        }
        with (
            patch.object(mod, "_fetch_json", return_value=api),
            patch.object(mod, "_resolve_manifest", return_value=mod.PackageInfo(
                "https://ofs-pub.pdd.net/test.ipa",
                bundle_id="com.example.demo",
                version="1.0",
                app_name="演示",
            )) as manifest,
        ):
            package = mod.resolve_source("https://volantis.pdd.net/downloadApp.html?id=3643144")
        self.assertEqual(package.size, 12345)
        self.assertEqual(package.md5, "0123456789abcdef0123456789abcdef")
        self.assertEqual(package.source, "volantis")
        self.assertEqual(package.bundle_id, "com.example.demo")
        manifest.assert_called_once_with("https://ofs-pub.pdd.net/volantis-common/ios/test.plist")

    def test_itms_services_extracts_manifest_url(self):
        with patch.object(mod, "_resolve_manifest", return_value=mod.PackageInfo("https://ofs-pub.pdd.net/test.ipa")) as manifest:
            package = mod.resolve_source(
                "itms-services://?action=download-manifest&url=https%3A%2F%2Fofs-pub.pdd.net%2Fvolantis-common%2Fios%2Ftest.plist"
            )
        self.assertEqual(package.ipa_url, "https://ofs-pub.pdd.net/test.ipa")
        manifest.assert_called_once_with("https://ofs-pub.pdd.net/volantis-common/ios/test.plist")

    def test_direct_ipa_and_invalid_links(self):
        package = mod.resolve_source("https://example.com/app.ipa")
        self.assertEqual(package.ipa_url, "https://example.com/app.ipa")
        self.assertEqual(package.source, "direct")
        for bad in (
            "https://volantis.pdd.net/downloadApp.html",
            "https://volantis.pdd.net/downloadApp.html?id=abc",
            "https://example.com/app.txt",
            "ftp://example.com/app.ipa",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(mod.IosAppInstallError):
                    mod.resolve_source(bad)

    def test_manifest_parses_software_package_and_bundle(self):
        manifest = plistlib.dumps({
            "items": [{
                "assets": [
                    {"kind": "software-package", "url": "https://ofs-pub.pdd.net/app.ipa"},
                    {"kind": "display-image", "url": "https://ofs-pub.pdd.net/icon.png"},
                ],
                "metadata": {
                    "bundle-identifier": "com.example.demo",
                    "bundle-version": "2.0.1",
                    "title": "演示应用",
                },
            }],
        })
        with patch.object(mod, "_fetch_bytes", return_value=manifest):
            package = mod._resolve_manifest("https://ofs-pub.pdd.net/test.plist")
        self.assertEqual(package.ipa_url, "https://ofs-pub.pdd.net/app.ipa")
        self.assertEqual(package.bundle_id, "com.example.demo")
        self.assertEqual(package.version, "2.0.1")
        self.assertEqual(package.app_name, "演示应用")

    def test_manifest_without_software_package_is_rejected(self):
        manifest = plistlib.dumps({"items": [{"assets": [{"kind": "display-image", "url": "https://ofs-pub.pdd.net/icon.png"}]}]})
        with patch.object(mod, "_fetch_bytes", return_value=manifest):
            with self.assertRaises(mod.IosAppInstallError):
                mod._resolve_manifest("https://ofs-pub.pdd.net/test.plist")


class IpaTests(unittest.TestCase):
    def test_verify_ipa_reads_bundle_and_rejects_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "app.ipa"
            path.write_bytes(make_ipa())
            expected = mod.PackageInfo("https://example.com/app.ipa", bundle_id="com.example.demo", version="1.2.3")
            info = mod.verify_ipa(path, expected)
            self.assertEqual(info.bundle_id, "com.example.demo")
            self.assertEqual(info.version, "1.2.3")
            self.assertEqual(info.app_name, "演示应用")
            with self.assertRaises(mod.IosAppInstallError):
                mod.verify_ipa(path, mod.PackageInfo("https://example.com/app.ipa", bundle_id="com.other.app"))
            with self.assertRaises(mod.IosAppInstallError):
                mod.verify_ipa(path, mod.PackageInfo("https://example.com/app.ipa", version="9.9.9"))
            # itms 清单可能填构建号而不是展示版本。
            self.assertEqual(
                mod.verify_ipa(path, mod.PackageInfo("https://example.com/app.ipa", version="42")).build,
                "42",
            )
            path.write_bytes(make_ipa(version=None))
            with self.assertRaises(mod.IosAppInstallError):
                mod.verify_ipa(path, mod.PackageInfo("https://example.com/app.ipa", version="1.2.3"))

    def test_invalid_or_missing_payload_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.ipa"
            path.write_bytes(b"not a zip")
            with self.assertRaises(mod.IosAppInstallError):
                mod.verify_ipa(path, mod.PackageInfo("https://example.com/app.ipa"))
            path.write_bytes(b"PK\x03\x04broken")
            with self.assertRaises(mod.IosAppInstallError):
                mod.verify_ipa(path, mod.PackageInfo("https://example.com/app.ipa"))
            output = io.BytesIO()
            with zipfile.ZipFile(output, "w") as archive:
                archive.writestr("Other/Info.plist", plistlib.dumps({"CFBundleIdentifier": "x"}))
            path.write_bytes(output.getvalue())
            with self.assertRaises(mod.IosAppInstallError):
                mod.verify_ipa(path, mod.PackageInfo("https://example.com/app.ipa"))


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.payload = make_ipa()
        self.requests = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                outer.requests += 1
                self.send_response(200)
                self.send_header("Content-Length", str(len(outer.payload)))
                self.end_headers()
                self.wfile.write(outer.payload)

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, name="ipa-http", daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def test_download_checks_size_and_md5(self):
        url = "http://127.0.0.1:%d/app.ipa" % self.server.server_address[1]
        package = mod.PackageInfo(
            url,
            size=len(self.payload),
            md5=hashlib.md5(self.payload).hexdigest(),
            bundle_id="com.example.demo",
            version="1.2.3",
        )
        with tempfile.TemporaryDirectory() as directory:
            progress = []
            path, info = mod.download_ipa(package, Path(directory) / "app.ipa", lambda pct, _pkg: progress.append(pct))
            self.assertTrue(path.is_file())
            self.assertEqual(path.read_bytes(), self.payload)
            self.assertEqual(info.bundle_id, "com.example.demo")
            self.assertEqual(progress, [0, 100])

    def test_download_rejects_size_and_md5_mismatch(self):
        url = "http://127.0.0.1:%d/app.ipa" % self.server.server_address[1]
        for package in (
            mod.PackageInfo(url, size=len(self.payload) + 1),
            mod.PackageInfo(url, md5="0" * 32),
        ):
            with self.subTest(package=package):
                with tempfile.TemporaryDirectory() as directory:
                    with self.assertRaises(mod.IosAppInstallError):
                        mod.download_ipa(package, Path(directory) / "app.ipa")
                    self.assertFalse((Path(directory) / "app.ipa.part").exists())


class InstallCommandTests(unittest.TestCase):
    def test_install_waits_for_notification(self):
        class FakeProcess:
            stdout = iter([])
            stderr = io.StringIO("")

            def poll(self):
                return 0

            def wait(self, timeout=None):
                return 0

            def kill(self):
                pass

            def terminate(self):
                pass

        with (
            patch.object(mod, "_find_ideviceinstaller", return_value="/opt/homebrew/bin/ideviceinstaller"),
            patch.object(mod, "_app_already_installed", return_value=False),
            patch.object(mod.subprocess, "Popen", return_value=FakeProcess()) as popen,
        ):
            mod.install_package(
                "00008150-test",
                Path("/tmp/app.ipa"),
                mod.IpaInfo("com.example.demo", "1.2.3", "42", "演示应用"),
            )
        command = popen.call_args.args[0]
        self.assertEqual(command[:5], ["/opt/homebrew/bin/ideviceinstaller", "-u", "00008150-test", "-w", "install"])
        self.assertEqual(command[-1], "/tmp/app.ipa")

    def test_https_redirect_to_http_is_rejected(self):
        class FakeResponse:
            def geturl(self):
                return "http://example.com/app.ipa"

        with self.assertRaisesRegex(mod.IosAppInstallError, "不安全"):
            mod._final_url(FakeResponse(), "https://example.com/app.ipa")

    def test_source_file_is_read_without_argv(self):
        with tempfile.TemporaryDirectory() as directory:
            source_file = Path(directory) / "source.txt"
            source_file.write_text("not-a-url", encoding="utf-8")
            self.assertEqual(mod.main(["--source-file", str(source_file), "--verify-only"]), 1)


class ErrorMappingTests(unittest.TestCase):
    def test_coordinator_and_signature_errors_become_actionable(self):
        self.assertIn("重启 iPhone", mod._map_install_error("Coordinator found for [x] was process-scoped"))
        self.assertIn("签名", mod._map_install_error("ApplicationVerificationFailed"))
        self.assertIn("存储空间", mod._map_install_error("NoSpace"))
        self.assertEqual(mod._map_install_error(""), "iPhone 安装失败，请重试。")


class _FakeInstallProcess:
    """替代 Popen：只提供安装进度/等待/终止所需的最小接口。"""

    def __init__(self, stdout_lines=None, stderr_text="", return_code=0):
        self.stdout = iter(stdout_lines or [])
        self.stderr = io.StringIO(stderr_text)
        self.returncode = return_code
        self.killed = False
        self.terminated = False

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.killed = True

    def terminate(self):
        self.terminated = True


def make_runtime(
    root: Path,
    *,
    streaming: bool = True,
    python: bool = True,
    platform: str = "win32",
    cli_deps: bool = True,
) -> Path:
    runtime = root / "coredevice-runtime"
    apps = runtime / "site-packages" / "pymobiledevice3" / "cli" / "apps.py"
    apps.parent.mkdir(parents=True, exist_ok=True)
    apps.write_text(
        "def install(streaming):\n    return --streaming\n" if streaming else "def install():\n    return 0\n",
        encoding="utf-8",
    )
    (runtime / "manifest.json").write_text(
        json.dumps({"platform": platform, "pymobiledevice3": "11.52.1"}),
        encoding="utf-8",
    )
    if python:
        (runtime / "python.exe").write_bytes(b"fake-python")
    if cli_deps:
        for name in mod._CLI_REQUIRED_PACKAGES:
            package = runtime / "site-packages" / name
            package.mkdir(parents=True, exist_ok=True)
            (package / "__init__.py").write_text("", encoding="utf-8")
    return runtime


class WindowsBackendTests(unittest.TestCase):
    """Windows 后端选择、命令构造与失败清理；不执行真实安装。"""

    def test_prefers_runtime_python_and_streaming(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = make_runtime(Path(directory)).resolve()
            with patch.dict(os.environ, {"PMD_COREDEVICE_RUNTIME": str(runtime)}):
                backend = mod.select_install_backend("UDID-1", platform_name="win32")
            self.assertEqual(backend.kind, "pymobiledevice3")
            self.assertEqual(backend.executable, str(runtime / "python.exe"))
            self.assertTrue(backend.streaming)

            process = _FakeInstallProcess()
            with (
                patch.object(mod.subprocess, "Popen", return_value=process) as popen,
                patch.object(mod.sys, "platform", "win32"),
            ):
                mod.install_package(
                    "UDID-1",
                    Path("/tmp/app.ipa"),
                    mod.IpaInfo("com.example.demo", "1.0", "1", "演示"),
                    backend=backend,
                )
            command = popen.call_args.args[0]
            self.assertEqual(
                command[:7],
                [str(runtime / "python.exe"), "-B", "-m", "pymobiledevice3", "apps", "install", "--udid"],
            )
            self.assertEqual(command[7], "UDID-1")
            self.assertEqual(command[8], "--streaming")
            self.assertEqual(command[9], "/tmp/app.ipa")
            env = popen.call_args.kwargs["env"]
            self.assertEqual(env["PYTHONPATH"], str(runtime / "site-packages"))
            self.assertNotIn("PYTHONHOME", env)
            self.assertTrue(popen.call_args.kwargs["creationflags"] & 0x08000000)

    def test_old_runtime_falls_back_to_plain_install(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = make_runtime(Path(directory), streaming=False).resolve()
            with patch.dict(os.environ, {"PMD_COREDEVICE_RUNTIME": str(runtime)}):
                backend = mod.select_install_backend("UDID-1", platform_name="win32")
            self.assertFalse(backend.streaming)
            process = _FakeInstallProcess()
            with patch.object(mod.subprocess, "Popen", return_value=process) as popen:
                mod.install_package(
                    "UDID-1",
                    Path("/tmp/app.ipa"),
                    mod.IpaInfo("com.example.demo", "1.0", "1", "演示"),
                    backend=backend,
                )
            self.assertNotIn("--streaming", popen.call_args.args[0])

    def test_missing_runtime_falls_back_to_ideviceinstaller_exe(self):
        with tempfile.TemporaryDirectory() as directory:
            tool = Path(directory) / "ideviceinstaller.exe"
            tool.write_bytes(b"fake")
            tool.chmod(0o755)
            with (
                patch.dict(os.environ, {"PATH": directory, "PMD_IDEVICEINSTALLER": ""}),
                patch.object(mod, "_find_coredevice_runtime", return_value=None),
            ):
                backend = mod.select_install_backend("UDID-1", platform_name="win32")
            self.assertEqual(backend.kind, "ideviceinstaller")
            self.assertEqual(backend.executable, str(tool))

    def test_invalid_runtime_without_cli_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory) / "coredevice-runtime"
            (runtime / "site-packages").mkdir(parents=True)
            (runtime / "manifest.json").write_text(
                json.dumps({"platform": "win32"}), encoding="utf-8"
            )
            with (
                patch.object(
                    mod, "_coredevice_runtime_candidates", return_value=[runtime]
                ),
                patch.object(mod, "_find_ideviceinstaller", return_value=None),
            ):
                with self.assertRaises(mod.IosAppInstallError):
                    mod.select_install_backend("UDID-1", platform_name="win32")

    def test_missing_runtime_and_installer_reports_chinese_error(self):
        with (
            patch.object(mod, "_find_coredevice_runtime", return_value=None),
            patch.object(mod, "_find_ideviceinstaller", return_value=None),
        ):
            with self.assertRaises(mod.IosAppInstallError) as raised:
                mod.select_install_backend("UDID-1", platform_name="win32")
        self.assertIn("ideviceinstaller.exe", str(raised.exception))
        self.assertIn("内置", str(raised.exception))

    def test_cli_dependencies_present_still_use_cli_backend(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = make_runtime(Path(directory), cli_deps=True).resolve()
            with patch.dict(os.environ, {"PMD_COREDEVICE_RUNTIME": str(runtime)}):
                backend = mod.select_install_backend("UDID-1", platform_name="win32")
        self.assertEqual(backend.kind, "pymobiledevice3")

    def test_missing_cli_dependencies_use_library_backend(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = make_runtime(Path(directory), cli_deps=False).resolve()
            with patch.dict(os.environ, {"PMD_COREDEVICE_RUNTIME": str(runtime)}):
                backend = mod.select_install_backend("UDID-1", platform_name="win32")
        self.assertEqual(backend.kind, "pymobiledevice3-library")
        self.assertEqual(backend.executable, str(runtime / "python.exe"))
        self.assertEqual(backend.runtime, runtime)
        self.assertTrue(backend.streaming)

    def test_library_backend_command_uses_runtime_script(self):
        runtime = Path("/tmp/coredevice-runtime")
        backend = mod.InstallBackend(
            "pymobiledevice3-library", str(runtime / "python.exe"), runtime, True
        )
        command = mod._install_command(
            backend, "UDID-1", Path("/tmp/app.ipa"), upgrade=False
        )
        self.assertEqual(command[:3], [str(runtime / "python.exe"), "-B", str(mod._library_install_script())])
        self.assertEqual(command[3:], ["--udid", "UDID-1", "--ipa", "/tmp/app.ipa"])
        self.assertNotIn("-m", command)
        backend_no_stream = mod.InstallBackend(
            "pymobiledevice3-library", str(runtime / "python.exe"), runtime, False
        )
        self.assertIn(
            "--no-streaming",
            mod._install_command(backend_no_stream, "UDID-1", Path("/tmp/app.ipa"), upgrade=False),
        )
        command_with_bundle = mod._install_command(
            backend, "UDID-1", Path("/tmp/app.ipa"), upgrade=False, bundle_id="com.example.app"
        )
        self.assertEqual(
            command_with_bundle[3:],
            ["--udid", "UDID-1", "--ipa", "/tmp/app.ipa", "--bundle-id", "com.example.app"],
        )

    def test_runtime_selects_install_or_upgrade_by_bundle(self):
        self.assertEqual(runtime_mod._install_command_name({}, "com.example.demo"), "Install")
        self.assertEqual(
            runtime_mod._install_command_name({"com.example.demo": {}}, "com.example.demo"),
            "Upgrade",
        )
        self.assertEqual(runtime_mod._install_command_name({"com.example.demo": {}}, ""), "Install")

    def test_runtime_chunked_fallback_uses_upgrade_and_cleans_remote(self):
        pushed: dict = {}
        sent: dict = {}

        class FakeAfc:
            def __init__(self, lockdown):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def makedirs(self, path):
                pushed["dir"] = path

            async def push(self, local, remote, progress_bar=True):
                pushed.update(local=local, remote=remote, progress_bar=progress_bar)

            async def rm_single(self, path, force=False):
                pushed["removed"] = (path, force)

        class FakeInstallation:
            def __init__(self, lockdown):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get_apps(self, **kwargs):
                return {"com.example.demo": {}}

            async def send_package(self, cmd, options, handler, remote):
                sent.update(cmd=cmd, options=options, remote=remote)

        afc_module = types.ModuleType("pymobiledevice3.services.afc")
        afc_module.AfcService = FakeAfc
        proxy_module = types.ModuleType("pymobiledevice3.services.installation_proxy")
        proxy_module.TEMP_REMOTE_BASEDIR = "/PublicStaging/pymobiledevice3"
        proxy_module.InstallationProxyService = FakeInstallation
        package = types.ModuleType("pymobiledevice3")
        package.__path__ = []
        services = types.ModuleType("pymobiledevice3.services")
        services.__path__ = []
        with patch.dict(
            sys.modules,
            {
                "pymobiledevice3": package,
                "pymobiledevice3.services": services,
                "pymobiledevice3.services.afc": afc_module,
                "pymobiledevice3.services.installation_proxy": proxy_module,
            },
        ):
            asyncio.run(
                runtime_mod._install_via_afc(
                    object(), Path("/tmp/app.ipa"), "com.example.demo", None
                )
            )
        self.assertEqual(sent["cmd"], "Upgrade")
        self.assertFalse(pushed["progress_bar"])
        self.assertTrue(pushed["remote"].startswith("/PublicStaging/pymobiledevice3/"))
        self.assertTrue(pushed["remote"].endswith(".ipa"))
        self.assertEqual(pushed["removed"], (pushed["remote"], True))

    def test_library_script_static_uses_api_and_redacts(self):
        source = mod._library_install_script().read_text(encoding="utf-8")
        for marker in (
            "argparse",
            "create_using_usbmux",
            "StreamingZipConduitService",
            "InstallationProxyService",
            "AfcService",
            "send_package",
            "get_apps",
            "--bundle-id",
            "--no-streaming",
            "<设备>",
            "<路径>",
            "_ensure_pygnuutils_importable",
        ):
            self.assertIn(marker, source)
        self.assertNotIn("print(udid", source)
        self.assertNotIn("print(args.udid", source)

    def test_library_error_redacts_device_and_paths(self):
        text = runtime_mod._redact(
            ValueError("UDID-1 failed at C:\\Users\\bob\\AppData\\Local\\Temp\\app.ipa"),
            "UDID-1",
            Path("/tmp/app.ipa"),
        )
        self.assertIn("<设备>", text)
        self.assertIn("<路径>", text)
        self.assertNotIn("UDID-1", text)
        self.assertNotIn("bob", text)

    def test_library_backend_failure_redacts_last_stderr(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = make_runtime(Path(directory), cli_deps=False)
            with patch.dict(os.environ, {"PMD_COREDEVICE_RUNTIME": str(runtime)}):
                backend = mod.select_install_backend("UDID-1", platform_name="win32")
        process = _FakeInstallProcess(
            stderr_text=(
                "debug line should be dropped\n"
                "usbmuxd: connection refused for UDID-1 at C:\\Users\\bob\\AppData\\Local\\Temp\\x.ipa\n"
            ),
            return_code=1,
        )
        output = io.StringIO()
        with (
            patch.object(mod.subprocess, "Popen", return_value=process),
            patch.object(mod.sys, "stderr", output),
        ):
            with self.assertRaises(mod.IosAppInstallError) as raised:
                mod.install_package(
                    "UDID-1",
                    Path("/tmp/app.ipa"),
                    mod.IpaInfo("com.example.demo", "1.0", "1", "演示"),
                    backend=backend,
                )
        self.assertIn("Apple Mobile Device", str(raised.exception))
        text = output.getvalue()
        self.assertEqual(len(text.strip().splitlines()), 1)
        self.assertNotIn("UDID-1", text)
        self.assertNotIn("bob", text)
        self.assertNotIn("debug line", text)

    def test_pymobiledevice3_failure_prints_only_last_redacted_stderr(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = make_runtime(Path(directory))
            with patch.dict(os.environ, {"PMD_COREDEVICE_RUNTIME": str(runtime)}):
                backend = mod.select_install_backend("UDID-1", platform_name="win32")
        process = _FakeInstallProcess(
            stderr_text=(
                "debug line should be dropped\n"
                "usbmuxd: connection refused for UDID-1 at C:\\Users\\bob\\AppData\\Local\\Temp\\x.ipa\n"
            ),
            return_code=1,
        )
        output = io.StringIO()
        with (
            patch.object(mod.subprocess, "Popen", return_value=process),
            patch.object(mod.sys, "stderr", output),
        ):
            with self.assertRaises(mod.IosAppInstallError) as raised:
                mod.install_package(
                    "UDID-1",
                    Path("/tmp/app.ipa"),
                    mod.IpaInfo("com.example.demo", "1.0", "1", "演示"),
                    backend=backend,
                )
        self.assertIn("Apple Mobile Device", str(raised.exception))
        text = output.getvalue()
        self.assertEqual(len(text.strip().splitlines()), 1)
        self.assertIn("usbmuxd", text)
        self.assertNotIn("UDID-1", text)
        self.assertNotIn("bob", text)
        self.assertNotIn("debug line", text)

    def test_main_removes_work_dir_when_install_fails(self):
        with tempfile.TemporaryDirectory() as parent:
            work_dir = Path(parent) / "work"
            work_dir.mkdir()

            def fake_download(_package, destination, _progress):
                destination.write_bytes(b"ipa")
                return destination, mod.IpaInfo("com.example.demo", "1.0", "1", "演示")

            backend = mod.InstallBackend("pymobiledevice3", "python.exe")
            with (
                patch.object(mod.tempfile, "mkdtemp", return_value=str(work_dir)),
                patch.object(mod, "select_install_backend", return_value=backend),
                patch.object(mod, "resolve_source", return_value=mod.PackageInfo("https://example.com/app.ipa")),
                patch.object(mod, "download_ipa", side_effect=fake_download),
                patch.object(mod, "install_package", side_effect=mod.IosAppInstallError("安装失败")),
                patch.object(mod, "_emit_json"),
            ):
                code = mod.main(["--device", "UDID-1", "https://example.com/app.ipa"])
        self.assertEqual(code, 1)
        self.assertFalse(work_dir.exists())


if __name__ == "__main__":
    unittest.main()
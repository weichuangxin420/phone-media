"""Windows USB prototype: public wire vectors and isolated lifecycle unit tests.

No tests enumerate USB, alter drivers, start the app, or operate a phone.
Test doubles below are private to this file, never runtime device providers.
"""
from __future__ import annotations

import io
import base64
import importlib.util
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

PYTHON = Path(__file__).resolve().parents[1] / "python"
sys.path.insert(0, str(PYTHON))
import ios_quicktime as sessions
import ios_quicktime_worker as worker
from ios_quicktime_protocol import (
    CONFIG_FLAG, KEY_FLAG, MAX_USB_PACKET, USB_READ_SIZE, PacketFramer,
    ProtocolError, QuickTimeProtocol, VideoParser, async_packet, atom, atoms,
    avc_config, dictionary, format_description, fourcc, time_us,
)
from ios_quicktime_runtime import CaptureError, ERRORS, usb_identifier, verify_runtime
from mirror import MirrorError, MirrorManager

VECTORS = json.loads((Path(__file__).parent / "fixtures" / "quicktime-usb.json").read_text(encoding="utf-8"))
SERIAL = "000000010000000000000001"  # Deliberately synthetic unit-test identity.


def vector(name):
    return bytes.fromhex(VECTORS[name])


def sync(name, clock=1, correlation=7, payload=b""):
    return atom("sync", struct.pack("<QIQ", clock, fourcc(name), correlation) + payload)


def sample(nal=b"\x65test", *, description=True, timestamp=True, samples=1):
    data = len(nal).to_bytes(4, "big") + nal if nal else b""
    body = atom("opts", struct.pack("<qiIq", 95911997690984, 1_000_000_000, 1, 0)) if timestamp else b""
    body += vector("feed-fdsc") if description else b""
    body += atom("nsmp", struct.pack("<I", samples))
    body += atom("ssiz", struct.pack("<I", len(data))) + atom("sdat", data)
    return atom("sbuf", body)


class ProtocolTests(unittest.TestCase):
    def test_framer_accepts_every_header_split_and_coalesced_packets(self):
        packet = vector("cwpa-request1")
        for split in range(1, len(packet)):
            parser = PacketFramer()
            self.assertEqual(list(parser.feed(packet[:split])), [])
            self.assertEqual(list(parser.feed(packet[split:] + packet)), [packet, packet])
            self.assertEqual(parser.buffer, b"")

    def test_framer_limits_before_waiting_for_large_payload(self):
        for size in (0, 4, 7, MAX_USB_PACKET + 1, 0xFFFFFFFF):
            with self.assertRaises(ProtocolError):
                list(PacketFramer().feed(struct.pack("<I", size)))
        with self.assertRaises(ProtocolError):
            list(PacketFramer().feed(b"x" * (USB_READ_SIZE + 1)))

    def test_zero_length_atoms_cannot_loop_and_depth_is_bounded(self):
        for data in (b"", b"short", struct.pack("<II", 0, 1), atom("sbuf")[:-1]):
            with self.assertRaises(ProtocolError):
                VideoParser().parse(data)
        with self.assertRaises(ProtocolError):
            list(atoms(b"", depth=9))

    def test_public_afmt_response_matches_upstream_byte_for_byte(self):
        replies, frame = QuickTimeProtocol().receive(vector("afmt-request"))
        self.assertIsNone(frame)
        self.assertEqual(replies, [vector("afmt-reply")])

    def test_public_cwpa_requests_native_h264_without_audio(self):
        replies, _ = QuickTimeProtocol().receive(vector("cwpa-request1"))
        self.assertEqual(len(replies), 3)
        self.assertEqual(replies[0], replies[1])
        values = dictionary(list(atoms(replies[0][20:]))[0][1])
        self.assertEqual(values["Valeria"], b"\x01")
        self.assertEqual(values["HEVCDecoderSupports444"], b"\x00")
        self.assertNotIn("DisplaySize", values)
        self.assertFalse(any(struct.unpack_from("<I", p, 16)[0] == fourcc("hpa1") for p in replies))
        clock = struct.unpack_from("<Q", vector("cwpa-request1"), 28)[0]
        self.assertEqual(struct.unpack_from("<Q", replies[-1], 20)[0], clock + 1000)

    def test_cvrp_need_uses_device_clock_not_host_pointer(self):
        replies, _ = QuickTimeProtocol().receive(sync("cvrp", payload=struct.pack("<Q", 123)))
        self.assertEqual(replies[0], async_packet("need", 123))
        self.assertEqual(struct.unpack_from("<Q", replies[1], 20)[0], 123 + 0x1000AF)

    def test_ping_reply_clock_stop_and_optional_packets(self):
        p = QuickTimeProtocol()
        packet = atom("ping", struct.pack("<Q", 1 << 32))
        self.assertEqual(p.receive(packet), ([packet], None))
        for name in ("clok-request", "time-request1", "skew-request", "og-request", "stop-request"):
            replies, _ = p.receive(vector(name))
            self.assertEqual(len(replies), 1)
            self.assertEqual(struct.unpack_from("<Q", replies[0], 8)[0], struct.unpack_from("<Q", vector(name), 20)[0])
        self.assertTrue(p.stopping)
        self.assertEqual(p.stop_packet(), bytes.fromhex("140000006e797361010000000000000030647068"))
        for name in ("rels", "eat!", "sprp", "tbas", "tjmp"):
            self.assertEqual(p.receive(async_packet(name)), ([], None))

    def test_invalid_packets_fail_without_echoing_input(self):
        for packet in (b"", b"short", atom("oops"), atom("sync"), atom("ping"), sync("oops"), sync("cwpa"), sync("cvrp")):
            with self.assertRaises(ProtocolError) as exc:
                QuickTimeProtocol().receive(packet)
            if packet:
                self.assertNotIn(packet.hex(), str(exc.exception))

    def test_public_fdsc_parses_real_avcc_not_guessed_magic_search(self):
        width, height, config, length_size = format_description(vector("feed-fdsc")[8:])
        self.assertEqual((width, height, length_size), (1126, 2436, 4))
        self.assertEqual(config.hex(), "0000000127640033ac5680470133e69e6e040404040000000128ee3cb0")

    def test_sample_preserves_pts_and_idr_and_avoids_config_duplication(self):
        p = VideoParser()
        frame = p.parse(sample())
        self.assertEqual((frame.width, frame.height, frame.pts), (1126, 2436, 95911997690))
        self.assertTrue(frame.key)
        self.assertEqual(frame.data, b"\x00\x00\x00\x01\x65test")
        self.assertIsNotNone(frame.config)
        next_frame = p.parse(sample(b"\x41next", description=False))
        self.assertFalse(next_frame.key)
        self.assertIsNone(next_frame.config)

    def test_bad_timestamp_and_nal_or_multisample_fail_closed(self):
        for payload in (sample(timestamp=False), sample(samples=2), sample(b"\x00bad"), sample(b"\xE5bad")):
            with self.assertRaises(ProtocolError):
                VideoParser().parse(payload)
        for value, scale, flags in ((-1, 1, 1), (1, 0, 1), (1, 1, 16)):
            with self.assertRaises(ProtocolError):
                time_us(struct.pack("<qiIq", value, scale, flags, 0))
        self.assertEqual(time_us(struct.pack("<qiIq", 1, 60, 1, 0)), 16666)

    def test_avcc_uses_full_16_bit_lengths(self):
        sps, pps = b"\x67" + b"x" * 299, b"\x68pps"
        record = b"\x01\x64\x00\x33\xff\xe1" + len(sps).to_bytes(2, "big") + sps + b"\x01" + len(pps).to_bytes(2, "big") + pps
        self.assertEqual(avc_config(record), (b"\x00\x00\x00\x01" + sps + b"\x00\x00\x00\x01" + pps, 4))
        for data in (b"", record[:6], record[:-2], b"\x02" + record[1:]):
            with self.assertRaises(ProtocolError):
                avc_config(data)

    def test_feed_requires_negotiated_clock_and_sends_need_per_sample(self):
        p = QuickTimeProtocol()
        feed = async_packet("feed", payload=sample())
        with self.assertRaises(ProtocolError):
            p.receive(feed)
        p.receive(sync("cvrp", payload=struct.pack("<Q", 32)))
        replies, frame = p.receive(feed)
        self.assertEqual(replies, [async_packet("need", 32)])
        self.assertTrue(frame.key)


class IdentityAndRuntimeTests(unittest.TestCase):
    def staged_runtime(self):
        root = PYTHON.parent / "artifacts" / "toolchains" / "ios-quicktime"
        if not root.is_dir():
            self.skipTest("先运行 prepare_ios_quicktime.py")
        return root

    def isolated(self, script, root):
        result = subprocess.run([sys.executable, "-I", "-B", "-c",
                                 "import sys;sys.path.insert(0, sys.argv[1]);\n" + script,
                                 str(PYTHON), str(root)], capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace"))
        return result

    def test_verified_source_loader_ignores_valid_malicious_pyc_and_freezes_sources(self):
        from importlib._bootstrap_external import _code_to_timestamp_pyc
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "runtime"
            shutil.copytree(self.staged_runtime(), root)
            module = root / "usb" / "__init__.py"
            code = compile("raise RuntimeError('UNVERIFIED_BYTECODE_EXECUTED')", str(module), "exec")
            bytecode = _code_to_timestamp_pyc(code, int(module.stat().st_mtime), module.stat().st_size)
            cache = Path(importlib.util.cache_from_source(str(module)))
            cache.parent.mkdir(exist_ok=True)
            cache.write_bytes(bytecode)
            module.with_suffix(".pyc").write_bytes(bytecode)
            (root / "usb" / "unverified.pyc").write_bytes(bytecode)
            self.isolated("""
from pathlib import Path
from ios_quicktime_runtime import install_verified_importer
root = Path(sys.argv[2])
install_verified_importer(root)
# No unverified bytes may execute, even if disk files change after validation.
(root / 'usb' / 'core.py').write_text("raise RuntimeError('CHANGED_SOURCE_EXECUTED')", encoding='utf-8')
import usb, usb.core, usb.util, usb.backend.libusb0
assert usb.__version__ == '1.3.1'
assert usb.__path__ == []
assert callable(usb.core.find)
try:
    import usb.unverified
except ModuleNotFoundError:
    pass
else:
    raise AssertionError('unverified module imported')
""", root)

    def test_native_extensions_and_unlisted_sources_are_rejected_before_loading(self):
        for name in ("core.pyd", "core.cp312-win_amd64.pyd", "core.so", "unexpected.py"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / "runtime"
                shutil.copytree(self.staged_runtime(), root)
                (root / "usb" / name).write_bytes(b"unverified")
                with self.assertRaises(CaptureError) as exc:
                    verify_runtime(root)
                self.assertEqual(exc.exception.code, 11)

    def test_pinned_pyusb_windows_errno_mapping_is_an_ordinary_timeout_error(self):
        self.isolated("""
from pathlib import Path
from types import SimpleNamespace
import threading
from ios_quicktime_runtime import install_verified_importer
from ios_quicktime_worker import USBTransport
install_verified_importer(Path(sys.argv[2]))
import usb.core, usb.util, usb.backend.libusb0 as backend
backend.errno = SimpleNamespace(ETIMEDOUT=10060)
backend._lib = SimpleNamespace(usb_strerror=lambda: 'fixed test error')
try:
    backend._check(-116)
except usb.core.USBError as exc:
    assert type(exc) is usb.core.USBError  # Windows does NOT raise USBTimeoutError.
    assert exc.backend_error_code == -116
else:
    raise AssertionError('expected backend timeout')
transport = USBTransport(usb.core, usb.util, None, 'unit-only', threading.Event())
transport.endpoints = (5, 3, 0, 0x86, 5)
transport.device = SimpleNamespace(read=lambda *_args, **_kwargs: backend._check(-116))
assert transport.read() == b''
transport.device.read = lambda *_args, **_kwargs: backend._check(-5)
try:
    transport.read()
except usb.core.USBError as exc:
    assert exc.backend_error_code == -5
else:
    raise AssertionError('real USB errors must remain fatal')
""", self.staged_runtime())

    def test_identity_accepts_udid_and_exact_apple_wpd_usb_serial(self):
        self.assertEqual(usb_identifier("00000001-0000000000000001"), SERIAL)
        self.assertEqual(usb_identifier("a" * 40), "a" * 40)
        for prefix in ("USB\\VID_05AC&PID_12A8\\", "\\\\?\\usb#vid_05ac&pid_12a8&mi_00#"):
            self.assertEqual(usb_identifier(prefix + SERIAL + "#{guid}"), SERIAL)

    def test_identity_never_guesses_from_name_container_or_non_apple_device(self):
        for value in ("iPhone", "", "6&123456&0&0000", "USB\\VID_0001&PID_12A8\\" + SERIAL,
                      "USB\\VID_05AC&PID_12A8\\" + SERIAL + "suffix", "x" * 4097):
            with self.assertRaises(CaptureError) as exc:
                usb_identifier(value)
            self.assertEqual(exc.exception.code, 18)
            self.assertNotIn(SERIAL, str(exc.exception))

    def test_missing_or_traversal_runtime_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(CaptureError):
                verify_runtime(Path(directory))
            (Path(directory) / "runtime.json").write_text('{"files":{"../bad.py":"x"}}', encoding="utf-8")
            with self.assertRaises(CaptureError):
                verify_runtime(Path(directory))

    def test_staged_dependency_hashes_license_and_extra_code_gate(self):
        source = PYTHON.parent / "artifacts" / "toolchains" / "ios-quicktime"
        if not source.is_dir():
            self.skipTest("先运行 prepare_ios_quicktime.py")
        self.assertEqual(verify_runtime(source), source)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "runtime"
            shutil.copytree(source, root)
            module = root / "usb" / "core.py"
            module.write_bytes(module.read_bytes() + b"# corrupted")
            with self.assertRaises(CaptureError):
                verify_runtime(root)
            shutil.copy2(source / "usb" / "core.py", module)
            (root / "usb" / "unexpected.py").write_text("", encoding="utf-8")
            with self.assertRaises(CaptureError):
                verify_runtime(root)

    def test_read_only_probe_never_repairs_installs_or_requires_traditional_amds(self):
        script = worker.DRIVER_PROBE.lower()
        for forbidden in ("pnputil", "set-itemproperty", "reg.exe", "start-service", "stop-service", "add-appxpackage", "apple mobile device service"):
            self.assertNotIn(forbidden, script)
        self.assertIn("get-authenticodesignature", script)
        self.assertIn("usbccgp", script)
        self.assertIn("upperfilters", script)
        self.assertIn("-presentonly", script)

    def test_worker_check_wrong_host_is_safe_json_and_no_usb_import(self):
        if sys.platform == "win32":
            self.skipTest("非 Windows 的平台门禁")
        result = subprocess.run([sys.executable, "-I", "-B", str(PYTHON / "ios_quicktime_worker.py"), "--check"],
                                capture_output=True, timeout=3, env=dict(os.environ, PMD_QT_DEVICE_ID=SERIAL))
        self.assertEqual(result.returncode, 10)
        self.assertEqual(json.loads(result.stdout), {"ok": False, "code": 10})
        self.assertEqual(result.stderr, b"")
        self.assertNotIn(SERIAL.encode(), result.stdout)

    def test_parent_eof_requests_cleanup_and_does_not_force_a_finished_worker(self):
        stop, finished = threading.Event(), threading.Event()
        finished.set()
        with patch.object(worker.os, "_exit") as force:
            worker.watch_parent(io.BytesIO(), stop, finished)
        self.assertTrue(stop.is_set())
        force.assert_not_called()

    def test_parent_death_watchdog_bounds_a_stuck_native_worker(self):
        stop = threading.Event()
        finished = Mock()
        finished.wait.return_value = False
        with patch.object(worker.os, "_exit") as force, patch("sys.stderr", io.StringIO()) as stderr:
            worker.watch_parent(io.BytesIO(), stop, finished)
        self.assertTrue(stop.is_set())
        finished.wait.assert_called_once_with(3.5)
        force.assert_called_once_with(40)
        self.assertEqual(stderr.getvalue(), "restore_failed\n")


class FakeUSBError(Exception):
    pass


class FakeTimeout(FakeUSBError):
    pass


class USBLifecycleTests(unittest.TestCase):
    def transport(self, devices=()):
        core = SimpleNamespace(USBError=FakeUSBError, USBTimeoutError=FakeTimeout,
                               find=Mock(return_value=iter(devices)))
        util = Mock()
        util.get_string.side_effect = lambda device, _index: device.serial
        return worker.USBTransport(core, util, "backend", SERIAL, threading.Event())

    def device(self, serial=SERIAL):
        return SimpleNamespace(serial=serial, iSerialNumber=1)

    def test_usb_identity_never_selects_first_or_ambiguous_device(self):
        wrong, selected = self.device("b" * 24), self.device()
        t = self.transport([wrong, selected])
        self.assertIs(t.find(), selected)
        t.util.dispose_resources.assert_called_once_with(wrong)
        for devices in ([], [wrong], [selected, self.device()]):
            with self.assertRaises(CaptureError):
                self.transport(devices).find()

    def test_existing_quicktime_configuration_is_not_borrowed_or_disabled(self):
        t = self.transport()
        device = Mock()
        with patch.object(t, "find", return_value=device), patch.object(worker, "qt_endpoints", return_value=(5, 3, 0, 0x86, 5)):
            with self.assertRaises(CaptureError) as exc:
                t.open()
            self.assertEqual(exc.exception.code, 17)
            self.assertTrue(t.close())
        device.ctrl_transfer.assert_not_called()

    def test_successful_open_claims_only_selected_interface_and_restores_in_order(self):
        t = self.transport()
        before, active, restored = Mock(), Mock(), Mock()
        events = []
        t.util.release_interface.side_effect = lambda *_: events.append("release")
        active.ctrl_transfer.side_effect = lambda *_args, **_kwargs: events.append("restore")
        with patch.object(t, "find", side_effect=[before, active, restored]), patch.object(worker, "qt_endpoints", side_effect=[None, (5, 3, 0, 0x86, 5), None]):
            t.open()
            before.ctrl_transfer.assert_called_once_with(0x40, 0x52, 0, 2, b"", timeout=1000)
            active.set_configuration.assert_called_once_with(5)
            t.util.claim_interface.assert_called_once_with(active, 3)
            self.assertTrue(t.close())
            self.assertTrue(t.close())
        self.assertEqual(events, ["release", "restore"])

    def test_cleanup_after_partial_configuration_activation(self):
        t = self.transport()
        t.changed = True
        device = Mock()
        with patch.object(t, "find", return_value=device), patch.object(worker, "qt_endpoints", side_effect=[(5, 3, 0, 0x86, 5), None]):
            self.assertTrue(t.close())
        t.util.claim_interface.assert_called_once_with(device, 3)
        device.ctrl_transfer.assert_called_once_with(0x40, 0x52, 0, 0, b"", timeout=1000)
        self.assertFalse(t.changed)

    def test_failed_open_never_disables_a_quicktime_interface_now_owned_elsewhere(self):
        t = self.transport()
        t.changed = True
        device = Mock()
        t.device = device
        t.util.claim_interface.side_effect = FakeUSBError("busy")
        with patch.object(worker, "qt_endpoints", return_value=(5, 3, 0, 0x86, 5)):
            self.assertFalse(t.close())
        device.ctrl_transfer.assert_not_called()
        t.util.dispose_resources.assert_called_once_with(device)

    def test_read_timeout_is_not_a_disconnect_and_writes_handle_partial_results(self):
        t = self.transport()
        t.device = Mock()
        t.endpoints = (5, 3, 0, 0x86, 5)
        t.device.read.side_effect = FakeTimeout()
        self.assertEqual(t.read(), b"")
        t.device.write.side_effect = [2, 1]
        t.write(b"abc")
        self.assertEqual(t.device.write.call_args_list[1].args[1], b"c")
        t.device.write.side_effect = None
        t.device.write.return_value = 0
        with self.assertRaises(CaptureError):
            t.write(b"data")

    def test_only_exact_libusb0_read_timeout_is_ignored(self):
        t = self.transport()
        t.device = Mock()
        t.endpoints = (5, 3, 0, 0x86, 5)
        for code in (-116, -5, -19, None, 116):
            error = FakeUSBError("private USB error")
            error.backend_error_code = code
            t.device.read.side_effect = error
            if code == -116:
                self.assertEqual(t.read(), b"")
            else:
                with self.assertRaises(FakeUSBError):
                    t.read()
        # A command write timeout is not harmless: do not silently drop it.
        error.backend_error_code = -116
        t.device.write.side_effect = error
        with self.assertRaises(FakeUSBError):
            t.write(b"command")

    def test_endpoint_selection_requires_one_vendor_bulk_pair(self):
        class Descriptor(list):
            pass
        config = Descriptor()
        config.bConfigurationValue = 5
        interface = Descriptor([SimpleNamespace(bEndpointAddress=0x86, bmAttributes=2), SimpleNamespace(bEndpointAddress=5, bmAttributes=2)])
        interface.bInterfaceClass, interface.bInterfaceSubClass = 0xFF, 0x2A
        interface.bInterfaceNumber, interface.bAlternateSetting = 3, 0
        config.append(interface)
        self.assertEqual(worker.qt_endpoints([config]), (5, 3, 0, 0x86, 5))
        duplicate = Descriptor([interface])
        duplicate.bConfigurationValue = 6
        with self.assertRaises(CaptureError) as exc:
            worker.qt_endpoints([config, duplicate])
        self.assertEqual(exc.exception.code, 25)
        interface.bInterfaceSubClass = 0xFE
        self.assertIsNone(worker.qt_endpoints([config]))


class CaptureAndSessionTests(unittest.TestCase):
    def session(self, **kwargs):
        return sessions.WindowsIOSVideoSession(device_key="iphone:private", device_kind="iphone",
                                               device_name="私人手机", identifier=SERIAL, log=lambda _line: None, **kwargs)

    def test_capture_translates_packets_and_restores_without_extra_frame(self):
        stop = threading.Event()
        output = io.BytesIO()
        transport = Mock(claimed=True)
        wire = vector("cwpa-request1") + sync("cvrp", payload=struct.pack("<Q", 32)) + async_packet("feed", payload=sample())
        transport.read.side_effect = [wire, async_packet("rels")]
        transport.close.return_value = True
        class Output:
            write = output.write
            def flush(self):
                stop.set()
        with patch("sys.stderr", io.StringIO()):
            worker.capture(transport, Output(), stop)
        encoded = output.getvalue()
        self.assertEqual(struct.unpack_from(">III", encoded), (0x68323634, 1126, 2436))
        self.assertEqual(struct.unpack_from(">Q", encoded, 12)[0], CONFIG_FLAG)
        transport.close.assert_called_once()
        self.assertEqual(transport.write.call_args.args[0], QuickTimeProtocol().stop_packet())

    def test_capture_exception_still_restores_usb_and_warns_if_not_confirmed(self):
        transport = Mock(claimed=False)
        transport.open.side_effect = CaptureError(19)
        transport.close.return_value = False
        with patch("sys.stderr", io.StringIO()) as stderr, self.assertRaises(CaptureError):
            worker.capture(transport, io.BytesIO(), threading.Event())
        transport.close.assert_called_once()
        self.assertEqual(stderr.getvalue(), "restore_failed\n")

    def test_quality_scales_only_display_and_audio_is_explicitly_unsupported(self):
        session = self.session(quality="720p")
        session._width, session._height = 1206, 2622
        result = session.status()
        self.assertEqual((result["width"], result["height"]), (1206, 2622))
        self.assertEqual((result["displayWidth"], result["displayHeight"]), (720, 1564))
        self.assertAlmostEqual(result["displayScale"], 720 / 1206)
        self.assertFalse(result["audioSupported"])
        self.assertEqual(result["audioReason"], "quicktime_usb_video_only")

    def test_quicktime_does_not_offer_or_start_a_second_controller(self):
        import sidecar
        status = dict(self.session().status(), active=True, sessionId="session-1")
        manager = Mock()
        manager.status.return_value = status
        manager.ios_coredevice_session.return_value = None
        ctx = {"deviceKey": status["deviceKey"], "sessionId": status["sessionId"]}
        with patch.object(sys, "platform", "win32"), patch.object(sidecar, "_MIRROR", manager), \
                patch.object(sidecar, "IOSCoreDeviceController") as controller:
            control = sidecar._mirror_control_state(status)
            self.assertFalse(control["supported"])
            self.assertFalse(control["ready"])
            self.assertEqual(control["phase"], "unsupported")
            with self.assertRaisesRegex(RuntimeError, "QuickTime"):
                sidecar.handle_mirror_control_start(ctx)
            controller.assert_not_called()

    def test_platform_quality_identity_dependency_gates_precede_processes(self):
        cases = [("darwin", "native", None, 10), ("win32", "720p", CaptureError(11), 11), ("win32", "native", CaptureError(11), 11)]
        for platform, quality, failure, code in cases:
            s = self.session(quality=quality)
            with patch.object(sessions.sys, "platform", platform), patch.object(sessions, "verify_runtime", side_effect=failure), patch.object(sessions.subprocess, "Popen") as launch:
                with self.assertRaises(MirrorError) as exc:
                    s.start()
                self.assertEqual(str(exc.exception), ERRORS[code])
                launch.assert_not_called()
                self.assertIsNone(s._server)

    def test_manager_routes_windows_iphone_to_new_backend_not_avfoundation(self):
        with patch("mirror.sys.platform", "win32"), patch.object(sessions.WindowsIOSVideoSession, "start", return_value={"transport": "h264"}), patch.object(sessions.WindowsIOSVideoSession, "stop"):
            manager = MirrorManager(log=lambda _line: None)
            result = manager.start(device_key="iphone:private", device_kind="iphone", device_name="私人手机", identifier=SERIAL)
            self.assertIsInstance(manager._session, sessions.WindowsIOSVideoSession)
            self.assertEqual(result["transport"], "h264")
            manager.stop()

    def test_worker_stderr_is_bounded_whitelisted_and_never_echoed(self):
        logs = []
        s = self.session()
        s._log = logs.append
        s._drain_worker_stderr(SimpleNamespace(stderr=io.BytesIO((SERIAL + " private\n").encode() + b"x" * 100000 + b"\nrestore_failed\n")))
        self.assertTrue(s._restore_failed)
        self.assertEqual(len(logs), 1)
        self.assertNotIn(SERIAL, logs[0])
        self.assertIsNone(s.status()["fps"])

    def test_restore_warning_survives_manager_stop_and_is_only_emitted_once(self):
        import sidecar
        manager = MirrorManager(log=lambda _: None, on_warning=sidecar._emit_mirror_warning)
        with patch("mirror.sys.platform", "win32"), \
                patch.object(sessions.WindowsIOSVideoSession, "start", return_value={}), \
                patch.object(sidecar, "_write_frame") as emit:
            manager.start(device_key="iphone:private", device_kind="iphone", device_name="私人手机", identifier=SERIAL)
            s = manager._session
            def cleanup():
                self.assertIsNone(manager._session)
                s._drain_worker_stderr(SimpleNamespace(stderr=io.BytesIO(b"restore_failed\nrestore_failed\n")))
                s._report_restore_failure(forced=True)
            with patch.object(s, "stop", side_effect=cleanup):
                self.assertTrue(manager.stop())
            self.assertFalse(manager.status()["active"])
        emit.assert_called_once()
        frame = emit.call_args.args[0]
        self.assertEqual(frame["event"], "mirror.warning")
        self.assertEqual(set(frame["data"]), {"code", "warningId"})
        self.assertEqual(frame["data"]["code"], "usb_restore_failed")
        self.assertRegex(frame["data"]["warningId"], r"^[a-f0-9]{32}$")
        self.assertNotIn(SERIAL, json.dumps(frame))
        self.assertNotIn(s.token, json.dumps(frame))

    def test_start_failure_and_cancellation_still_deliver_cleanup_warning(self):
        for cancel in (False, True):
            with self.subTest(cancel=cancel):
                warnings, errors = [], []
                manager = MirrorManager(log=lambda _: None, on_warning=lambda *args: warnings.append(args))
                entered, release = threading.Event(), threading.Event()
                def start(session):
                    entered.set()
                    if cancel:
                        if not release.wait(3):
                            raise AssertionError("cancel test timed out")
                        return {}
                    raise MirrorError("fixed startup failure")
                def cleanup(session):
                    self.assertIsNone(manager._session)
                    session._report_restore_failure()
                def run():
                    try:
                        manager.start(device_key="iphone:private", device_kind="iphone", device_name="私人手机", identifier=SERIAL)
                    except Exception as exc:
                        errors.append(exc)
                with patch("mirror.sys.platform", "win32"), \
                        patch.object(sessions.WindowsIOSVideoSession, "start", start), \
                        patch.object(sessions.WindowsIOSVideoSession, "stop", cleanup):
                    thread = threading.Thread(target=run)
                    thread.start()
                    try:
                        self.assertTrue(entered.wait(2))
                        if cancel:
                            self.assertTrue(manager.stop())
                    finally:
                        release.set()
                        thread.join(timeout=4)
                self.assertFalse(thread.is_alive())
                self.assertEqual(len(errors), 1)
                self.assertIsInstance(errors[0], MirrorError)
                self.assertEqual(len(warnings), 1)
                self.assertEqual(warnings[0][0], "usb_restore_failed")

    def test_watchdog_exit_or_forced_termination_warn_even_without_stderr(self):
        for forced in (False, True):
            with self.subTest(forced=forced):
                warnings = []
                s = self.session(on_warning=lambda *args: warnings.append(args))
                process = Mock(stdout=io.BytesIO(), stderr=io.BytesIO())
                process.wait.return_value = 40
                process.poll.return_value = 40
                if forced:
                    process.wait.side_effect = subprocess.TimeoutExpired("unit-worker", 0)
                s._procs.append(process)
                s.stop()
                s.stop()
                self.assertEqual(len(warnings), 1)
                self.assertEqual(s.status()["error"], ERRORS[40])

    def test_stop_closes_stdin_before_waiting_then_releases_cached_video(self):
        s = self.session()
        process = Mock(stdout=io.BytesIO(), stderr=io.BytesIO())
        events = []
        process.stdin.close.side_effect = lambda: events.append("stdin")
        process.wait.side_effect = lambda **_: events.append("wait")
        process.poll.return_value = 0
        s._procs.append(process)
        s._gop.append(b"data")
        s.stop()
        self.assertEqual(events[:2], ["stdin", "wait"])
        self.assertFalse(s._gop)
        self.assertTrue(process.stdout.closed)
        s.stop()

    def test_concurrent_stop_from_reader_and_caller_runs_cleanup_once(self):
        logs = []
        s = self.session()
        s._log = logs.append
        s._started = True
        barrier = threading.Barrier(2)
        wait_calls = []
        process = Mock(stdout=io.BytesIO(), stderr=io.BytesIO())

        def slow_wait(**_kwargs):
            wait_calls.append(1)
            threading.Event().wait(0.05)
            return 0

        process.wait.side_effect = slow_wait
        process.poll.return_value = 0
        s._procs.append(process)

        def worker_stop():
            barrier.wait(timeout=2)
            s.stop("error")

        peer = threading.Thread(target=worker_stop)
        peer.start()
        barrier.wait(timeout=2)
        s.stop("error")
        peer.join(timeout=2)
        self.assertFalse(peer.is_alive())
        self.assertEqual(len(wait_calls), 1)
        self.assertEqual(sum("stopped reason=" in line for line in logs), 1)

    def test_real_child_pipe_and_http_lifecycle_without_any_usb_calls(self):
        config = format_description(vector("feed-fdsc")[8:])[2]
        key = b"\x00\x00\x00\x01\x65unit-protocol-only"
        payload = struct.pack(">III", 0x68323634, 1126, 2436)
        payload += struct.pack(">QI", CONFIG_FLAG, len(config)) + config
        payload += struct.pack(">QI", KEY_FLAG | 123, len(key)) + key
        # Real OS pipes/process/server, but a private byte-protocol test peer,
        # not an application provider and not a claim of device verification.
        self._child_roundtrip(payload, succeeds=True)
        self._child_roundtrip(payload, succeeds=True, restore_failed=True)

    def test_malformed_child_header_can_exit_gracefully_without_blocked_pipe(self):
        self._child_roundtrip(struct.pack(">III", 0, 0, 0), succeeds=False)

    def test_no_first_frame_still_closes_child_and_server(self):
        self._child_roundtrip(b"", succeeds=False)
        self._child_roundtrip(b"", succeeds=False, restore_failed=True)

    def _child_roundtrip(self, payload, succeeds, restore_failed=False):
        warnings = []
        s = self.session(on_warning=lambda *args: warnings.append(args))
        logs = []
        s._log = logs.append
        original_popen = subprocess.Popen
        children = []
        def launch(command, **kwargs):
            self.assertNotIn(SERIAL, " ".join(command))
            self.assertEqual(kwargs["env"]["PMD_QT_DEVICE_ID"], SERIAL)
            self.assertEqual(command[1:3], ["-I", "-B"])
            child = original_popen([sys.executable, "-I", "-B", "-c",
                "import sys,base64;sys.stdout.buffer.write(base64.b64decode(sys.argv[1]));sys.stdout.buffer.flush();sys.stdin.buffer.read();print(sys.argv[2],file=sys.stderr,flush=True)",
                base64.b64encode(payload).decode("ascii"), "restore_failed" if restore_failed else "restore_ok"], **kwargs)
            children.append(child)
            return child
        with patch.object(sessions.sys, "platform", "win32"), patch.object(sessions, "verify_runtime"), \
                patch.object(sessions.subprocess, "Popen", side_effect=launch), \
                patch.object(sessions, "FIRST_FRAME_SECONDS", 1 if payload else 0.1):
            try:
                if succeeds:
                    result = s.start()
                    self.assertEqual(result["transport"], "h264")
                    self.assertIsNone(result["fps"])
                    self.assertEqual((result["width"], result["height"]), (1126, 2436))
                    self.assertTrue(result["url"].startswith("http://127.0.0.1:"))
                    self.assertEqual(s._frames, 1)
                else:
                    with self.assertRaises(MirrorError):
                        s.start()
            finally:
                s.stop()
        self.assertTrue(children)
        self.assertTrue(all(child.poll() == 0 for child in children))
        self.assertTrue(all(not thread.is_alive() for thread in s._threads))
        self.assertEqual(s._restore_failed, restore_failed)
        self.assertEqual(len(warnings), int(restore_failed))
        self.assertEqual(sum("stopped reason=" in line for line in logs), 1)
        if not restore_failed:
            self.assertTrue(any("usb restore ok" in line for line in logs))

    def test_windows_quality_reaches_quicktime_backend_and_replaces_session(self):
        manager = MirrorManager(log=lambda _line: None)
        previous = Mock(quality="native")
        manager._session = previous
        with (
            patch("mirror.sys.platform", "win32"),
            patch.dict(os.environ, {"PMD_WIN_IOS_BACKEND": "quicktime"}),
            patch.object(
                sessions.WindowsIOSVideoSession, "start",
                return_value={"transport": "h264", "quality": "720p"},
            ) as start,
            patch.object(sessions.WindowsIOSVideoSession, "stop"),
        ):
            result = manager.start(
                device_key="iphone:private", device_kind="iphone", device_name="私人手机",
                identifier=SERIAL, quality="720p",
            )
        self.assertEqual(result["quality"], "720p")
        self.assertEqual(manager._session.quality, "720p")
        self.assertEqual(start.call_count, 1)
        previous.stop.assert_called_once()


class WpdRoutingTests(unittest.TestCase):
    INSTANCE = r"USB\VID_05AC&PID_12A8&MI_00\6&1234567&0&0000"
    INTERFACE = "\\\\?\\" + INSTANCE.lower().replace("\\", "#") + "#{6ac27878-a6fa-4155-ba85-f98f491d4f33}"
    PARENT = "USB\\VID_05AC&PID_12A8\\" + SERIAL

    def start_for(self, identifier, platform="win32", kind="wpd"):
        import sidecar
        result = {}
        def start(**kwargs):
            result.update(kwargs)
            return {"transport": "h264"}
        manager = SimpleNamespace(start=start)
        snapshot = {"activeKey": "wpd:selected", "devices": [{
            "key": "wpd:selected", "kind": kind, "name": "iPhone", "identifier": identifier,
        }]}
        with patch.object(sidecar.sys, "platform", platform), patch.object(sidecar, "_MIRROR", manager), \
                patch.object(sidecar, "_devices_snapshot", return_value=snapshot), \
                patch.object(sidecar, "_invalidate_mirror_input_queue"), patch.object(sidecar, "_close_mirror_control"), \
                patch.object(sidecar, "_resolve_adb_path", return_value=None), \
                patch.object(sidecar, "_MIRROR_SESSION_STARTED_AT", None):
            sidecar.handle_mirror_start({"deviceKey": "wpd:selected", "quality": "native"})
        return result

    def test_wpd_media_channel_can_capture_the_same_physical_iphone(self):
        result = self.start_for("USB\\VID_05AC&PID_12A8\\" + SERIAL)
        self.assertEqual(result["device_key"], "wpd:selected")
        self.assertEqual(result["identifier"], SERIAL)
        self.assertEqual(result["device_kind"], "iphone")

    def test_wpd_interface_uses_its_exact_parent_but_keeps_the_media_key(self):
        with patch("ios_quicktime_runtime._windows_usb_parent", return_value=(self.INSTANCE, self.PARENT)) as lookup:
            result = self.start_for(self.INTERFACE)
            lookup.assert_called_once_with(self.INTERFACE)
            self.assertEqual(result["identifier"], SERIAL)
            self.assertEqual(result["device_kind"], "iphone")
            self.assertEqual(result["device_key"], "wpd:selected")
            lookup.reset_mock()
            self.assertEqual(self.start_for(self.PARENT)["identifier"], SERIAL)
            lookup.assert_not_called()

    def test_wpd_rejects_other_interface_or_usb_parent_and_hides_details(self):
        for instance, parent in (
            (self.INSTANCE.replace("MI_00", "MI_01"), self.PARENT),
            (self.INSTANCE, self.PARENT.replace("05AC", "1234")),
            (self.INSTANCE, self.PARENT.replace("12A8", "1299")),
            (self.INSTANCE, self.INSTANCE), (self.INSTANCE, self.PARENT + "suffix"),
        ):
            with patch("ios_quicktime_runtime._windows_usb_parent", return_value=(instance, parent)), \
                    self.assertRaisesRegex(RuntimeError, "USB 身份") as caught:
                self.start_for(self.INTERFACE)
            self.assertNotIn(SERIAL, str(caught.exception))
            self.assertNotIn(self.INTERFACE, str(caught.exception))
        with patch("ios_quicktime_runtime._windows_usb_parent", side_effect=OSError(SERIAL)), \
                self.assertRaises(RuntimeError) as caught:
            self.start_for(self.INTERFACE)
        self.assertNotIn(SERIAL, str(caught.exception))

    def test_only_apple_composite_interfaces_use_the_windows_device_tree(self):
        with patch("ios_quicktime_runtime._windows_usb_parent") as lookup:
            for path in (self.INTERFACE.replace("05ac", "0000"), self.INTERFACE + "extra",
                         self.INTERFACE.replace("&mi_00", ""), "6&1234567&0&0000"):
                with self.assertRaises(RuntimeError):
                    self.start_for(path)
            lookup.assert_not_called()

    def test_generic_wpd_and_wrong_host_never_become_iphone_capture(self):
        for identifier, platform in (("generic-storage", "win32"), ("USB\\VID_05AC&PID_12A8\\" + SERIAL, "darwin")):
            with self.assertRaises(RuntimeError) as exc:
                self.start_for(identifier, platform)
            self.assertNotIn(SERIAL, str(exc.exception))


if __name__ == "__main__":
    unittest.main()

"""Isolated Windows capture worker. No installs, driver writes, DDI or network.

Only an explicit capture start may enumerate USB or change the selected phone's
temporary QuickTime configuration. --check only reads Windows PnP/driver state.
Closing stdin (also on parent death) requests graceful video/USB restoration.
"""
from __future__ import annotations

import argparse
import base64
import ctypes
import hashlib
import json
import os
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

# -I deliberately excludes the working directory; add only this trusted script
# directory, never PYTHONPATH, before importing sibling modules.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from ios_quicktime_protocol import (  # noqa: E402
    CONFIG_FLAG, KEY_FLAG, USB_READ_SIZE, PacketFramer, ProtocolError, QuickTimeProtocol,
)
from ios_quicktime_runtime import CaptureError, install_verified_importer, usb_identifier, verify_runtime  # noqa: E402

# libusb-win32 uses -ETRANSFER_TIMEDOUT (116), whereas Windows Python's
# errno.ETIMEDOUT is WSAETIMEDOUT (10060). PyUSB 1.3.1 therefore raises an
# ordinary USBError for this backend's normal read timeout.
LIBUSB0_READ_TIMEOUT = -116

# EncodedCommand avoids PS 5.1 source-encoding ambiguities. Its output is one
# small numeric code, never device names, IDs, paths or PowerShell exceptions.
DRIVER_PROBE = r"""
$ErrorActionPreference = 'Stop'
try {
  if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64' -or $env:PROCESSOR_ARCHITEW6432 -eq 'ARM64') { '10'; exit }
  $serial = $env:PMD_QT_DEVICE_ID
  $devices = @(Get-PnpDevice -PresentOnly | Where-Object {
    $_.InstanceId -match '^USB\\VID_05AC&PID_12A8\\([0-9A-F-]+)$' -and
    ($Matches[1] -replace '-', '').ToLowerInvariant() -eq $serial
  })
  if ($devices.Count -ne 1) { '12'; exit }
  $device = $devices[0]
  $service = (Get-PnpDeviceProperty -InstanceId $device.InstanceId -KeyName 'DEVPKEY_Device_Service').Data
  if ($service -ne 'usbccgp') { '13'; exit }
  $filters = @((Get-PnpDeviceProperty -InstanceId $device.InstanceId -KeyName 'DEVPKEY_Device_UpperFilters' -ErrorAction SilentlyContinue).Data)
  if ($filters -notcontains 'libusb0') { '14'; exit }
  $sysdir = [Environment]::SystemDirectory
  $driver = Get-CimInstance Win32_SystemDriver -Filter "Name='libusb0'"
  $expectedDriver = Join-Path $sysdir 'drivers\libusb0.sys'
  $driverPath = [Environment]::ExpandEnvironmentVariables([string]$driver.PathName).Trim('"')
  if ($driverPath.StartsWith('\SystemRoot\', [StringComparison]::OrdinalIgnoreCase)) { $driverPath = Join-Path $env:SystemRoot $driverPath.Substring(12) }
  if ($driverPath.StartsWith('\??\', [StringComparison]::Ordinal)) { $driverPath = $driverPath.Substring(4) }
  if ([IO.Path]::GetFullPath($driverPath) -ne [IO.Path]::GetFullPath($expectedDriver)) { '15'; exit }
  $signature = Get-AuthenticodeSignature -FilePath $expectedDriver
  if ($device.Status -ne 'OK' -or $driver.State -ne 'Running' -or $signature.Status -ne 'Valid') { '15'; exit }
  if (-not (Test-Path -LiteralPath (Join-Path $sysdir 'libusb0.dll') -PathType Leaf)) { '14'; exit }
  '0'
} catch { '16' }
"""


def check_driver(serial: str, stop: threading.Event) -> Path:
    if sys.platform != "win32" or struct.calcsize("P") != 8:
        raise CaptureError(10)
    system = ctypes.create_unicode_buffer(32768)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    count = kernel.GetSystemDirectoryW(system, len(system))
    if count == 0 or count >= len(system):
        raise CaptureError(16)
    sysdir = Path(system.value)
    command = [str(sysdir / "WindowsPowerShell" / "v1.0" / "powershell.exe"),
               "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand",
               base64.b64encode(DRIVER_PROBE.encode("utf-16-le")).decode("ascii")]
    environment = dict(os.environ, PMD_QT_DEVICE_ID=serial)
    # The script prints at most a code. stderr is deliberately discarded.
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env=environment,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
        deadline = time.monotonic() + 10
        while process.poll() is None:
            if stop.wait(0.05) or time.monotonic() >= deadline:
                process.kill()
                process.wait(timeout=2)
                raise CaptureError(16)
        output = process.stdout.read(128).decode("ascii", "ignore").strip()
        if process.returncode != 0 or output not in {"0", "10", "12", "13", "14", "15", "16"}:
            raise CaptureError(16)
        if output != "0":
            raise CaptureError(int(output))
    dll = sysdir / "libusb0.dll"
    try:
        with dll.open("rb") as handle:
            dos = handle.read(64)
            if len(dos) != 64 or dos[:2] != b"MZ":
                raise ValueError()
            pe_offset = struct.unpack_from("<I", dos, 60)[0]
            if pe_offset > 1024 * 1024:
                raise ValueError()
            handle.seek(pe_offset)
            if handle.read(6) != b"PE\x00\x00\x64\x86":
                raise ValueError()
    except (OSError, ValueError) as exc:
        raise CaptureError(15) from exc
    return dll


class DeviceGuard:
    """A per-device named object prevents two of our workers from racing."""
    def __init__(self, serial):
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        self.kernel.CreateMutexW.restype = ctypes.c_void_p
        self.kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        name = "Local\\PhoneMediaQuickTime." + hashlib.sha256(serial.encode("ascii")).hexdigest()
        self.handle = self.kernel.CreateMutexW(None, False, name)
        error = ctypes.get_last_error()
        if not self.handle or error == 183:
            self.close()
            raise CaptureError(24)

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def qt_endpoints(device):
    candidates = []
    for config in device:
        for interface in config:
            if interface.bInterfaceClass != 0xFF or interface.bInterfaceSubClass != 0x2A:
                continue
            inputs = [ep.bEndpointAddress for ep in interface if ep.bmAttributes & 3 == 2 and ep.bEndpointAddress & 0x80]
            outputs = [ep.bEndpointAddress for ep in interface if ep.bmAttributes & 3 == 2 and not ep.bEndpointAddress & 0x80]
            if len(inputs) == len(outputs) == 1:
                candidates.append((config.bConfigurationValue, interface.bInterfaceNumber,
                                   interface.bAlternateSetting, inputs[0], outputs[0]))
    if len(candidates) > 1:
        raise CaptureError(18)
    return candidates[0] if candidates else None


class USBTransport:
    def __init__(self, core, util, backend, serial: str, stop: threading.Event):
        self.core, self.util, self.backend = core, util, backend
        self.serial, self.stop = serial, stop
        self.device = None
        self.endpoints = None
        self.claimed = False
        self.changed = False

    def find(self):
        matches = []
        for device in self.core.find(find_all=True, idVendor=0x05AC, idProduct=0x12A8, backend=self.backend):
            matched = False
            try:
                serial = self.util.get_string(device, device.iSerialNumber)
                if serial and usb_identifier(serial) == self.serial:
                    matches.append(device)
                    matched = True
            except (self.core.USBError, CaptureError, UnicodeError, ValueError):
                pass
            finally:
                if not matched:
                    self.util.dispose_resources(device)
        if len(matches) != 1:
            for device in matches:
                self.util.dispose_resources(device)
            raise CaptureError(18)
        return matches[0]

    def open(self):
        self.device = self.find()
        if qt_endpoints(self.device) is not None:
            # Never disable or borrow another program's enabled QT config.
            raise CaptureError(17)
        if self.stop.is_set():
            raise CaptureError(21)
        self.changed = True  # Even a failed transfer can have re-enumerated it.
        try:
            self.device.ctrl_transfer(0x40, 0x52, 0, 2, b"", timeout=1000)
        except self.core.USBError:
            pass  # A successful switch may disconnect its original USB handle.
        self.util.dispose_resources(self.device)
        self.device = None
        deadline = time.monotonic() + 6
        while not self.stop.is_set() and time.monotonic() < deadline:
            try:
                self.device = self.find()
                self.endpoints = qt_endpoints(self.device)
                if self.endpoints:
                    break
            except (CaptureError, self.core.USBError):
                pass
            if self.device is not None:
                self.util.dispose_resources(self.device)
                self.device = None
            self.stop.wait(0.1)
        if self.device is None or self.endpoints is None or self.stop.is_set():
            raise CaptureError(19)
        config, interface, alternate, incoming, outgoing = self.endpoints
        self.device.set_configuration(config)
        self.util.claim_interface(self.device, interface)
        self.claimed = True
        if alternate:
            self.device.set_interface_altsetting(interface=interface, alternate_setting=alternate)
        self.device.clear_halt(incoming)
        self.device.clear_halt(outgoing)

    def read(self) -> bytes:
        try:
            return bytes(self.device.read(self.endpoints[3], USB_READ_SIZE, timeout=100))
        except self.core.USBTimeoutError:
            return b""
        except self.core.USBError as exc:
            if getattr(exc, "backend_error_code", None) == LIBUSB0_READ_TIMEOUT:
                return b""
            raise

    def write(self, data: bytes):
        sent = 0
        while sent < len(data):
            amount = self.device.write(self.endpoints[4], data[sent:], timeout=500)
            if not isinstance(amount, int) or not 0 < amount <= len(data) - sent:
                raise CaptureError(19)
            sent += amount

    def close(self) -> bool:
        """Only restore a configuration this object requested; never reset USB."""
        try:
            if not self.changed:
                return True
            if self.device is None:
                self.device = self.find()
            if not self.claimed:
                # Activation may have succeeded just before an open/claim
                # failure. Do not blindly turn off QT: first acquire its exact
                # video interface. BUSY can mean another program owns it.
                self.endpoints = qt_endpoints(self.device)
                if self.endpoints is None:
                    self.changed = False  # Already back in normal USB mode.
                    return True
                self.util.claim_interface(self.device, self.endpoints[1])
                self.claimed = True
            self.util.release_interface(self.device, self.endpoints[1])
            self.claimed = False
            try:
                self.device.ctrl_transfer(0x40, 0x52, 0, 0, b"", timeout=1000)
            except self.core.USBError:
                pass  # The accepted request can disconnect its USB handle.
        except (CaptureError, self.core.USBError):
            return False
        finally:
            if self.device is not None:
                try:
                    self.util.dispose_resources(self.device)
                except self.core.USBError:
                    pass
                self.device = None
            self.claimed = False
        self.changed = False
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            device = None
            try:
                device = self.find()
                if qt_endpoints(device) is None:
                    return True
            except (CaptureError, self.core.USBError):
                pass
            finally:
                if device is not None:
                    self.util.dispose_resources(device)
            time.sleep(0.1)
        return False


def capture(transport, output, stop: threading.Event):
    protocol = QuickTimeProtocol()
    framer = PacketFramer()
    started = False
    pending_config = None
    try:
        transport.open()
        while not stop.is_set():
            for packet in framer.feed(transport.read()):
                if stop.is_set():
                    break
                responses, frame = protocol.receive(packet)
                for response in responses:
                    transport.write(response)
                if protocol.stopping:
                    raise CaptureError(21)
                if frame is not None and frame.config:
                    pending_config = frame.config
                if frame is None or not frame.width or not frame.data:
                    continue
                if not started:
                    if not frame.key or not protocol.video.config:
                        continue
                    output.write(struct.pack(">III", 0x68323634, frame.width, frame.height))
                    started = True
                    config = protocol.video.config
                else:
                    config = pending_config
                if config:
                    output.write(struct.pack(">QI", CONFIG_FLAG, len(config)) + config)
                    pending_config = None
                flags = frame.pts | (KEY_FLAG if frame.key else 0)
                output.write(struct.pack(">QI", flags, len(frame.data)) + frame.data)
                output.flush()
                if stop.is_set():
                    break
    finally:
        if transport.claimed:
            try:
                transport.write(protocol.stop_packet())
                deadline = time.monotonic() + 0.5
                while not protocol.released and time.monotonic() < deadline:
                    for packet in framer.feed(transport.read()):
                        responses, _ = protocol.receive(packet)
                        for response in responses:
                            transport.write(response)
                transport.write(protocol.stop_packet())
            except Exception:
                pass
        owned_configuration = bool(transport.changed)
        try:
            restored = transport.close()
        except Exception:
            restored = False
        if not restored:
            # Always report restoration separately, even if capture also failed.
            print("restore_failed", file=sys.stderr, flush=True)
        elif owned_configuration:
            print("restore_ok", file=sys.stderr, flush=True)


def watch_parent(stream, stop: threading.Event, finished: threading.Event):
    try:
        stream.read(1)  # STOP byte or EOF on parent death.
    except (OSError, ValueError):
        pass
    stop.set()
    if not finished.wait(3.5):
        # A broken native USB call must not leave an orphan forever after the
        # Electron/sidecar process dies. Restoration cannot be promised here.
        try:
            print("restore_failed", file=sys.stderr, flush=True)
        except (OSError, ValueError):
            pass
        os._exit(40)


def main() -> int:
    parser = argparse.ArgumentParser(description="Windows iPhone QuickTime USB 采集原型")
    parser.add_argument("--check", action="store_true", help="只读检查依赖和所选设备驱动，不访问 USB 接口")
    parser.add_argument("--quality", default="native", choices=("native", "1080p", "720p"))
    args = parser.parse_args()
    stop = threading.Event()
    finished = threading.Event()
    guard = None
    try:
        if sys.platform != "win32":
            raise CaptureError(10)
        if args.quality != "native":
            raise CaptureError(22)
        serial = usb_identifier(os.environ.get("PMD_QT_DEVICE_ID", ""))
        root = verify_runtime()
        if not args.check:
            threading.Thread(target=watch_parent, args=(sys.stdin.buffer, stop, finished),
                             name="pmd-qt-parent", daemon=True).start()
        dll = check_driver(serial, stop)
        if args.check:
            print(json.dumps({"ok": True, "code": 0}))
            return 0
        guard = DeviceGuard(serial)
        install_verified_importer(root)
        import usb.core
        import usb.util
        import usb.backend.libusb0
        backend = usb.backend.libusb0.get_backend(find_library=lambda _name: str(dll))
        if backend is None:
            raise CaptureError(19)
        import msvcrt
        msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)
        transport = USBTransport(usb.core, usb.util, backend, serial, stop)
        capture(transport, sys.stdout.buffer, stop)
        return 0
    except CaptureError as exc:
        code = exc.code
    except ProtocolError:
        code = 20
    except Exception:
        code = 21  # Never print arbitrary DLL/USB exception text.
    finally:
        if guard:
            guard.close()
        finished.set()
    if args.check:
        print(json.dumps({"ok": False, "code": code}))
    else:
        print("capture_error=" + str(code), file=sys.stderr, flush=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())

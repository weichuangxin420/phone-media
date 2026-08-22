from __future__ import annotations

import ctypes
import ctypes.util
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path


_SUBPROCESS_CREATION_FLAGS = (
    getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if platform.system() == "Windows"
    else 0
)


class AfcError(RuntimeError):
    pass


class AfcClient:
    """Small read-only wrapper around libimobiledevice's AFC service."""

    _AFC_FOPEN_RDONLY = 1
    _IDEVICE_LOOKUP_USBMUX = 1 << 1

    def __init__(
        self,
        library_path: str | None = None,
        device_id: str | None = None,
    ) -> None:
        resolved_library = library_path or self.find_library()
        self.device_id = device_id
        self._dll_directory = None
        if platform.system() == "Windows" and hasattr(os, "add_dll_directory"):
            self._dll_directory = os.add_dll_directory(
                str(Path(resolved_library).resolve().parent)
            )
        self._library = ctypes.CDLL(resolved_library)
        self._device = ctypes.c_void_p()
        self._client = ctypes.c_void_p()
        self._configure_api()

        result = self._library.idevice_new_with_options(
            ctypes.byref(self._device),
            device_id.encode("utf-8") if device_id else None,
            self._IDEVICE_LOOKUP_USBMUX,
        )
        if result != 0 or not self._device:
            self.close()
            raise AfcError("没有发现通过 USB 连接的 iPhone。")

        result = self._library.afc_client_start_service(
            self._device, ctypes.byref(self._client), b"iphone-media-desktop"
        )
        if result != 0 or not self._client:
            self.close()
            raise AfcError(
                "iPhone 已连接，但 AFC 媒体服务无法启动。请解锁手机并确认信任这台电脑。"
            )

    @staticmethod
    def find_library() -> str:
        configured = os.environ.get("IPHONE_MEDIA_LIBIMOBILEDEVICE")
        executable = shutil.which("afcclient")
        executable_prefix = Path(executable).resolve().parent.parent if executable else None
        project_root = Path(__file__).resolve().parent
        system = platform.system()

        if system == "Darwin":
            names = ("libimobiledevice-1.0.dylib", "libimobiledevice-1.0.6.dylib")
            directories = [
                project_root / "bin",
                executable_prefix / "lib" if executable_prefix else None,
                Path("/opt/homebrew/opt/libimobiledevice/lib"),
                Path("/usr/local/opt/libimobiledevice/lib"),
            ]
        elif system == "Windows":
            names = ("libimobiledevice-1.0.dll", "libimobiledevice.dll")
            directories = [project_root / "bin", executable_prefix / "bin" if executable_prefix else None]
        else:
            names = ("libimobiledevice-1.0.so", "libimobiledevice-1.0.so.6")
            directories = [project_root / "bin", executable_prefix / "lib" if executable_prefix else None]

        candidates: list[Path] = []
        if configured:
            candidates.append(Path(configured))
        for directory in directories:
            if directory:
                candidates.extend(directory / name for name in names)
        for candidate in candidates:
            if candidate.exists():
                return str(candidate)

        detected = ctypes.util.find_library("imobiledevice-1.0") or ctypes.util.find_library("imobiledevice")
        if detected:
            return detected
        raise AfcError(
            "缺少 libimobiledevice。macOS 请执行 brew install libimobiledevice；"
            "Windows 请重新解压完整应用包。"
        )

    def _configure_api(self) -> None:
        library = self._library
        library.idevice_new_with_options.argtypes = [
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.c_char_p,
            ctypes.c_int,
        ]
        library.idevice_new_with_options.restype = ctypes.c_int
        library.idevice_free.argtypes = [ctypes.c_void_p]
        library.idevice_free.restype = ctypes.c_int
        library.afc_client_start_service.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.c_char_p,
        ]
        library.afc_client_start_service.restype = ctypes.c_int
        library.afc_client_free.argtypes = [ctypes.c_void_p]
        library.afc_client_free.restype = ctypes.c_int
        library.afc_read_directory.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.POINTER(ctypes.POINTER(ctypes.c_char_p)),
        ]
        library.afc_read_directory.restype = ctypes.c_int
        library.afc_get_file_info.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.POINTER(ctypes.POINTER(ctypes.c_char_p)),
        ]
        library.afc_get_file_info.restype = ctypes.c_int
        library.afc_dictionary_free.argtypes = [ctypes.POINTER(ctypes.c_char_p)]
        library.afc_dictionary_free.restype = None
        library.afc_file_open.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_uint64),
        ]
        library.afc_file_open.restype = ctypes.c_int
        library.afc_file_read.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint64,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        library.afc_file_read.restype = ctypes.c_int
        library.afc_file_close.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
        library.afc_file_close.restype = ctypes.c_int

    def close(self) -> None:
        if self._client:
            self._library.afc_client_free(self._client)
            self._client = ctypes.c_void_p()
        if self._device:
            self._library.idevice_free(self._device)
            self._device = ctypes.c_void_p()
        if self._dll_directory is not None:
            self._dll_directory.close()
            self._dll_directory = None

    def __enter__(self) -> "AfcClient":
        return self

    def __exit__(self, _exc_type, _exc_value, _traceback) -> None:
        self.close()

    def _strings(self, function, path: str) -> list[str]:
        values = ctypes.POINTER(ctypes.c_char_p)()
        result = function(self._client, path.encode("utf-8"), ctypes.byref(values))
        if result != 0 or not values:
            raise AfcError(f"无法读取 iPhone 路径：{path}（AFC 错误 {result}）")
        try:
            result_values: list[str] = []
            index = 0
            while values[index]:
                result_values.append(values[index].decode("utf-8", errors="replace"))
                index += 1
            return result_values
        finally:
            self._library.afc_dictionary_free(values)

    def list_directory(self, path: str) -> list[str]:
        return [
            name
            for name in self._strings(self._library.afc_read_directory, path)
            if name not in (".", "..")
        ]

    def file_info(self, path: str) -> dict[str, str]:
        values = self._strings(self._library.afc_get_file_info, path)
        return dict(zip(values[::2], values[1::2]))

    def copy_file(self, remote_path: str, local_path: Path) -> None:
        handle = ctypes.c_uint64()
        result = self._library.afc_file_open(
            self._client,
            remote_path.encode("utf-8"),
            self._AFC_FOPEN_RDONLY,
            ctypes.byref(handle),
        )
        if result != 0:
            raise AfcError(f"无法打开 {Path(remote_path).name}（AFC 错误 {result}）")

        buffer_size = 1024 * 1024
        buffer = ctypes.create_string_buffer(buffer_size)
        try:
            with local_path.open("wb") as output:
                while True:
                    bytes_read = ctypes.c_uint32()
                    result = self._library.afc_file_read(
                        self._client,
                        handle,
                        buffer,
                        buffer_size,
                        ctypes.byref(bytes_read),
                    )
                    if result != 0:
                        raise AfcError(f"读取 {Path(remote_path).name} 失败（AFC 错误 {result}）")
                    if bytes_read.value == 0:
                        break
                    output.write(buffer.raw[: bytes_read.value])
        except Exception:
            local_path.unlink(missing_ok=True)
            raise
        finally:
            self._library.afc_file_close(self._client, handle)


def _find_idevice_tool(name: str) -> str | None:
    executable = f"{name}.exe" if platform.system() == "Windows" else name
    project_root = Path(__file__).resolve().parent
    directories = [
        project_root / "bin",
        Path(sys.executable).resolve().parent / "bin",
        Path(sys.executable).resolve().parent.parent / "bin",
    ]
    if platform.system() == "Darwin":
        directories.extend([Path("/opt/homebrew/bin"), Path("/usr/local/bin")])
    elif platform.system() == "Linux":
        directories.extend([Path("/usr/local/bin"), Path("/usr/bin")])
    bundle_directory = getattr(sys, "_MEIPASS", None)
    if bundle_directory:
        directories.append(Path(bundle_directory) / "bin")
    for directory in directories:
        candidate = directory / executable
        if candidate.is_file():
            return str(candidate)
    return shutil.which(executable) or shutil.which(name)


def read_device_name(device_id: str | None = None) -> str:
    command = _find_idevice_tool("ideviceinfo")
    if not command:
        return "iPhone"
    try:
        arguments = [command]
        if device_id:
            arguments.extend(["-u", device_id])
        arguments.extend(["-k", "DeviceName"])
        result = subprocess.run(
            arguments,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
            check=False,
            creationflags=_SUBPROCESS_CREATION_FLAGS,
        )
        return result.stdout.strip() or "iPhone"
    except (OSError, subprocess.SubprocessError):
        return "iPhone"


def connected_device_ids() -> list[str]:
    command = _find_idevice_tool("idevice_id")
    if not command:
        return []
    try:
        result = subprocess.run(
            [command, "-l"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
            check=False,
            creationflags=_SUBPROCESS_CREATION_FLAGS,
        )
        if result.returncode != 0:
            return []
        return [line.strip() for line in result.stdout.splitlines() if line.strip()]
    except (OSError, subprocess.SubprocessError):
        return []

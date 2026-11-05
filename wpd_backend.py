"""Windows WPD/PTP 媒体通道的低层客户端。

这里只负责“把 wpd-helper.exe 请起来并读懂它的输出”，不含任何界面逻辑，
与 macOS 侧的 afc_backend 是同一层次。上层适配器 WpdMediaProvider 定义在
app.py 中。

为什么走子进程而不是纯 Python 的 COM 客户端
--------------------------------------------
在目标机器上实测：只要请求里带了访问位，IPortableDevice::Open 对任何非
SYSTEM 令牌都返回 E_ACCESSDENIED；唯一能打开的取值（访问位=0）拿到的是
一个没有任何权限的句柄，紧接着第一次 EnumObjects 就会失败（对 SYSTEM 也
一样）。所以媒体访问必须跑在 SYSTEM 上下文里，而唯一可移植的做法就是另
起一个进程。项目对 adb / hdc 本来就是外挂原生二进制的做法，这里保持一致。

关于 SYSTEM 上下文
------------------
BridgeTaskRunner 通过一个固定路径的 SYSTEM 计划任务把助手提升到 SYSTEM。
默认开启：首次使用时注册一次该任务（需要管理员权限），注册不了就退回当前
身份并把原因记在 system_channel_status() 里交给界面显示。设置
WPD_SYSTEM_HELPER=0 可以显式关掉这条路径。见该类的文档字符串。
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

_SUBPROCESS_CREATION_FLAGS = (
    getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if platform.system() == "Windows"
    else 0
)

# 与 native/windows/WpdHelper.cs 的退出码约定一一对应。
EXIT_OK = 0
EXIT_NO_DEVICE = 2
EXIT_NO_MEDIA = 3
EXIT_ACCESS_DENIED = 4
EXIT_OBJECT_NOT_FOUND = 5
EXIT_READ_FAILED = 6
EXIT_USAGE = 64
EXIT_INTERNAL = 70

HELPER_RELATIVE_PATH = Path("bin") / "wpd" / "wpd-helper.exe"
HELPER_ENV_VAR = "WPD_HELPER_PATH"
SYSTEM_HELPER_ENV_VAR = "WPD_SYSTEM_HELPER"
DEFAULT_TIMEOUT_SECONDS = 180.0


class WpdError(RuntimeError):
    """助手返回了结构化错误，或助手本身不可用。"""

    def __init__(self, message: str, *, code: str = "error", exit_code: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.exit_code = exit_code


class WpdUnavailableError(WpdError):
    """找不到或无法运行 wpd-helper.exe。"""


class WpdAccessDeniedError(WpdError):
    """设备打开了，但当前身份没有读取媒体的权限。"""


class WpdDeviceUnavailableError(WpdError):
    """没有设备，或设备上没有找到媒体。"""


@dataclass(frozen=True)
class WpdDevice:
    pnp_id: str
    name: str
    description: str
    manufacturer: str


@dataclass(frozen=True)
class WpdObject:
    object_id: str
    name: str
    kind: str
    size: int
    created: datetime | None
    modified: datetime | None
    persistent_id: str | None = None
    content_type: str | None = None
    thumbnail_path: Path | None = None
    #: 设备没有单独提供缩略图资源，thumbnail_path 指向的其实是原图。
    thumbnail_is_original: bool = False


@dataclass(frozen=True)
class WpdTransfer:
    path: Path
    bytes_written: int
    reported_size: int
    size_match: bool
    resource_count: int
    #: 落盘的是不是原图。两条路径都用"字节数与对象声明的大小一致"这一个判据：
    #: read 选中的就是原图因此在成功时恒为 True；thumbnail 在设备没有单独缩略图
    #: 资源、只能退回原图时为 True。
    is_original: bool = False


def helper_path() -> Path | None:
    """定位 wpd-helper.exe。

    顺序：环境变量显式指定 → Provider 目录下的 bin/wpd → 旧版安装包的
    resources/app/bin/wpd → PATH。Windows 桌面版把 Provider 放在
    resources/、助手放在 resources/bin/wpd；早期打包版本则把助手放在
    resources/app/bin/wpd，因此两种位置都要兼容。

    助手刻意放在 bin/wpd/ 而不是 bin/：Windows 打包校验会 glob bin/*.dll
    并逐个 ctypes.CDLL 加载，而助手依赖的互操作程序集是托管程序集。
    """
    override = os.environ.get(HELPER_ENV_VAR)
    if override:
        candidate = Path(override)
        if candidate.is_file():
            return candidate
        return None
    provider_dir = Path(__file__).resolve().parent
    candidates = [
        provider_dir / HELPER_RELATIVE_PATH,
        provider_dir / "app" / HELPER_RELATIVE_PATH,
    ]
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent / HELPER_RELATIVE_PATH)
    else:
        # sidecar 由安装包内的 runtime/python.exe 启动：runtime 的三级父目录
        # 分别是 resources/app、resources 与安装目录，覆盖两种历史布局。
        executable = Path(sys.executable).resolve()
        for parent in (
            executable.parent,
            executable.parent.parent,
            executable.parent.parent.parent,
        ):
            candidates.append(parent / HELPER_RELATIVE_PATH)
    seen: set[Path] = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        if candidate.is_file():
            return candidate
    found = shutil.which("wpd-helper")
    return Path(found) if found else None


def _parse_isoformat(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _decode_json_output(raw: bytes, *, source: str) -> dict:
    """助手承诺 stdout 上只有一个 JSON 对象；除此之外都是异常情况。"""
    text = raw.decode("utf-8", "replace").strip()
    if not text:
        raise WpdError(f"{source} 没有输出。", code="empty_output")
    # 只取最后一行非空输出，这样即便有杂音也不会整体解析失败。
    line = text.splitlines()[-1].strip()
    try:
        payload = json.loads(line)
    except ValueError as exc:
        raise WpdError(f"{source} 输出不是 JSON：{line[:200]}", code="bad_output") from exc
    if not isinstance(payload, dict):
        raise WpdError(f"{source} 输出不是 JSON 对象。", code="bad_output")
    return payload


# 助手错误码 → 退出码，用于把结构化错误重新贴回进程语义，方便日志里一眼
# 看出是权限问题还是设备问题。
_EXIT_CODES = {
    "access_denied": EXIT_ACCESS_DENIED,
    "no_device": EXIT_NO_DEVICE,
    "no_media": EXIT_NO_MEDIA,
    "object_not_found": EXIT_OBJECT_NOT_FOUND,
    "read_failed": EXIT_READ_FAILED,
    "usage": EXIT_USAGE,
}


def _raise_for_payload(payload: dict) -> None:
    if payload.get("ok"):
        return
    code = str(payload.get("code") or "error")
    message = str(payload.get("error") or "未知错误")
    exit_code = _EXIT_CODES.get(code, EXIT_INTERNAL)
    if code == "access_denied":
        raise WpdAccessDeniedError(message, code=code, exit_code=exit_code)
    if code in {"no_device", "no_media"}:
        raise WpdDeviceUnavailableError(message, code=code, exit_code=exit_code)
    raise WpdError(message, code=code, exit_code=exit_code)


class WpdHelper:
    """wpd-helper.exe 的同步客户端。

    线程安全靠一把锁串行化；助手本身是一次一进程，没有可复用的会话状态，
    并发调用只会互相争抢设备，没有收益。
    """

    def __init__(
        self,
        executable: Path | None = None,
        *,
        device_index: int = 0,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        runner=None,
    ) -> None:
        self.executable_override = executable
        self.device_index = device_index
        self.timeout = timeout
        self.lock = threading.RLock()
        self.runner = runner or self._default_runner
        self.last_error: str | None = None

    # ---- 运行方式 ---------------------------------------------------------

    def _default_runner(self, argv: list[str]) -> subprocess.CompletedProcess:
        available, reason = system_channel_status()
        if available:
            try:
                return BridgeTaskRunner()(argv)
            except Exception as exc:  # 提升失败就退回当前身份，让错误码说话
                self.last_error = f"SYSTEM 计划任务不可用：{exc}"
        elif reason:
            # 记下来给界面显示：读不到相册时要能说清是权限没拿到，而不是让
            # 用户对着一个空列表猜。
            self.last_error = reason
        return subprocess.run(
            argv,
            capture_output=True,
            timeout=self.timeout,
            creationflags=_SUBPROCESS_CREATION_FLAGS,
        )

    def executable(self) -> Path:
        if self.executable_override is not None:
            return self.executable_override
        found = helper_path()
        if found is None:
            raise WpdUnavailableError(
                "找不到 wpd-helper.exe，Windows WPD 通道不可用。",
                code="helper_missing",
            )
        return found

    def available(self) -> bool:
        try:
            self.executable()
        except WpdUnavailableError:
            return False
        return True

    # ---- 调用 -------------------------------------------------------------

    def _invoke(self, arguments: list[str]) -> dict:
        executable = self.executable()
        argv = [str(executable)] + arguments + ["--device-index", str(self.device_index)]
        with self.lock:
            try:
                result = self.runner(argv)
            except subprocess.TimeoutExpired as exc:
                raise WpdError("WPD 助手响应超时。", code="timeout") from exc
            except OSError as exc:
                raise WpdUnavailableError(
                    f"无法启动 WPD 助手：{exc}", code="helper_failed"
                ) from exc
        stdout = result.stdout or b""
        stderr = result.stderr or b""
        payload = _decode_json_output(stdout, source="WPD 助手")
        try:
            _raise_for_payload(payload)
        except WpdAccessDeniedError as exc:
            # 助手报权限不足时，真正的原因往往是 SYSTEM 通道没建起来（注册
            # 失败 / 不是管理员 / 被显式关掉）。把那个原因接在错误里，否则用
            # 户只看到一个 access_denied，无从下手。
            available, reason = system_channel_status()
            if available:
                raise
            raise WpdAccessDeniedError(f"{exc}；{reason}", code=exc.code) from exc
        if stderr:
            self.last_error = stderr.decode("utf-8", "replace").strip()[:400] or None
        return payload

    # ---- 命令 -------------------------------------------------------------

    def version(self) -> str:
        executable = self.executable()
        result = subprocess.run(
            [str(executable), "version"],
            capture_output=True,
            timeout=self.timeout,
            creationflags=_SUBPROCESS_CREATION_FLAGS,
        )
        return str(_decode_json_output(result.stdout, source="WPD 助手")["build"])

    def devices(self) -> list[WpdDevice]:
        payload = self._invoke_devices()
        return [
            WpdDevice(
                pnp_id=str(item.get("id") or ""),
                name=str(item.get("name") or ""),
                description=str(item.get("description") or ""),
                manufacturer=str(item.get("manufacturer") or ""),
            )
            for item in payload.get("devices") or []
        ]

    def _invoke_devices(self) -> dict:
        # devices 不接受 --device-index，单独走一遍以免产生无意义参数。
        #
        # 刻意不走 self.runner：设备枚举在任何身份下都能成功（实测），不需要
        # SYSTEM，而走计划任务要多付一次注册、启动、轮询、注销的开销。发现
        # 设备是每几秒一次的轮询动作，那笔开销不能摊在这里。
        executable = self.executable()
        with self.lock:
            try:
                result = subprocess.run(
                    [str(executable), "devices"],
                    capture_output=True,
                    timeout=self.timeout,
                    creationflags=_SUBPROCESS_CREATION_FLAGS,
                )
            except subprocess.TimeoutExpired as exc:
                raise WpdError("WPD 助手响应超时。", code="timeout") from exc
            except OSError as exc:
                raise WpdUnavailableError(
                    f"无法启动 WPD 助手：{exc}", code="helper_failed"
                ) from exc
        payload = _decode_json_output(result.stdout or b"", source="WPD 助手")
        _raise_for_payload(payload)
        return payload

    def list_media(
        self,
        *,
        limit: int = 300,
        thumbnail_directory: Path | None = None,
        thumbnail_count: int = 0,
        scan_cap: int = 0,
    ) -> tuple[list[WpdObject], dict]:
        """枚举媒体，并可顺带取回前若干项的缩略图。

        缩略图在同一次设备会话里取回，而不是每张图再起一个进程：助手每次
        启动都要重新枚举设备并重新打开，那个开销远大于读一张小图。
        """
        arguments = ["list", "--limit", str(max(0, int(limit)))]
        if scan_cap > 0:
            arguments += ["--scan-cap", str(int(scan_cap))]
        if thumbnail_directory is not None and thumbnail_count > 0:
            thumbnail_directory.mkdir(parents=True, exist_ok=True)
            arguments += [
                "--thumb-dir", str(thumbnail_directory),
                "--thumb-count", str(int(thumbnail_count)),
            ]
        payload = self._invoke(arguments)
        items: list[WpdObject] = []
        for raw in payload.get("items") or []:
            if not isinstance(raw, dict):
                continue
            object_id = raw.get("object_id")
            if not object_id:
                continue
            raw_thumbnail = raw.get("thumbnail")
            items.append(
                WpdObject(
                    object_id=str(object_id),
                    name=str(raw.get("name") or ""),
                    kind=str(raw.get("kind") or "image"),
                    size=int(raw.get("size") or 0),
                    created=_parse_isoformat(raw.get("created")),
                    modified=_parse_isoformat(raw.get("modified")),
                    persistent_id=raw.get("persistent_id"),
                    content_type=raw.get("content_type"),
                    thumbnail_path=Path(str(raw_thumbnail)) if raw_thumbnail else None,
                    thumbnail_is_original=bool(raw.get("thumbnail_is_original")),
                )
            )
        meta = {
            "device_id": payload.get("device_id"),
            "device_name": payload.get("device_name"),
            "media_root_is_dcim": bool(payload.get("media_root_is_dcim")),
            "album_count": int(payload.get("album_count") or 0),
            "total": int(payload.get("total") or len(items)),
            "partial": bool(payload.get("partial")),
        }
        return items, meta

    def read(
        self,
        destination: Path,
        *,
        object_id: str | None = None,
        persistent_id: str | None = None,
    ) -> WpdTransfer:
        return self._transfer("read", destination, object_id, persistent_id)

    def thumbnail(
        self,
        destination: Path,
        *,
        object_id: str | None = None,
        persistent_id: str | None = None,
    ) -> WpdTransfer:
        return self._transfer("thumbnail", destination, object_id, persistent_id)

    def _transfer(
        self,
        command: str,
        destination: Path,
        object_id: str | None,
        persistent_id: str | None,
    ) -> WpdTransfer:
        if not object_id and not persistent_id:
            raise WpdError("读取媒体需要 object_id 或 persistent_id。", code="usage")
        destination.parent.mkdir(parents=True, exist_ok=True)
        arguments = [command, "--out", str(destination)]
        if object_id:
            arguments += ["--object", object_id]
        if persistent_id:
            arguments += ["--persistent", persistent_id]
        try:
            payload = self._invoke(arguments)
        finally:
            # 助手在失败路径上可能留下 .part；正常路径上它已经改名，这里
            # 只是兜底，避免半截文件被缓存逻辑当成完整文件。
            partial = destination.with_name(destination.name + ".part")
            if partial.exists() and not destination.exists():
                partial.unlink(missing_ok=True)
        return WpdTransfer(
            path=Path(str(payload.get("path") or destination)),
            bytes_written=int(payload.get("bytes") or 0),
            reported_size=int(payload.get("reported_size") or 0),
            size_match=bool(payload.get("size_match", True)),
            resource_count=int(payload.get("resource_count") or 0),
            is_original=bool(payload.get("is_original", False)),
        )


BRIDGE_TASK_NAME = "PhoneMediaDesktopWpdHelper"
BRIDGE_RELATIVE_PATH = Path("bin") / "wpd" / "wpd-bridge.exe"
BRIDGE_DIR_ENV_VAR = "WPD_BRIDGE_DIR"

#: 应用侧与 SYSTEM 侧交换请求/响应的目录。必须在调用方进程可写的位置，
#: 因为请求是由普通用户进程写、由 SYSTEM 读的。
def bridge_directory() -> Path:
    override = os.environ.get(BRIDGE_DIR_ENV_VAR)
    if override:
        return Path(override)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "PhoneMediaDesktop" / "wpd-bridge"
    return Path(tempfile.gettempdir()) / "PhoneMediaDesktop" / "wpd-bridge"


def bridge_path() -> Path | None:
    """定位 wpd-bridge.exe：固定跟 wpd-helper.exe 放在同一个目录里。"""
    helper = helper_path()
    if helper is None:
        return None
    candidate = helper.parent / "wpd-bridge.exe"
    return candidate if candidate.is_file() else None


class BridgeTaskRunner:
    """用固定路径的 SYSTEM 计划任务运行助手，以取得读取媒体所需的权限。

    实测结论（见 native/windows/WpdHelper.cs 中 OpenDevice 的注释）：在这个
    目标机器上，非 SYSTEM 身份无论请求哪种访问权限，IPortableDevice::Open
    都会被拒绝。系统里只有 SYSTEM 身份能完整枚举并读取媒体。

    做法与取舍
    ----------
    计划任务指向一个固定的、应用自带的 wpd-bridge.exe，不接受调用方给的命令
    行。它自己从 bridge_directory() 读请求文件，请求内容只可能是一条
    wpd-helper.exe 的命令行。因此 SYSTEM 侧执行的永远是这个固定二进制，而
    不是调用方写出来的脚本——这消掉了先前"把 .cmd 写在用户可写的 TEMP 里让
    SYSTEM 执行"带来的任意代码执行面。

    剩下的风险要说清楚：任务指向的是安装目录，如果这个目录对非管理员可写，
    能写它的人就可以替换这个 exe。这比 TEMP 方案弱很多（那个不需要对安装目录
    有任何写权限），但不是零。换成从管理员独占目录注册可以彻底堵上，评估后
    没有采用，见 docs/windows-wpd-channel.md。

    任务在首次使用时注册一次，需要管理员权限；注册失败不影响程序启动，只是
    退回当前身份并给出原因。
    """

    TASK_NAME = BRIDGE_TASK_NAME
    RUNNER_TIMEOUT_SECONDS = 300.0
    #: 任务起来之后应该立刻读走请求文件；超过这个时间还不见动静就判定它根本
    #: 没跑起来，不必干等到整体超时。
    LIVENESS_SECONDS = 30.0

    def __init__(self, task_name: str = TASK_NAME,
                 directory: Path | None = None) -> None:
        self.task_name = task_name
        self.directory = Path(directory) if directory is not None else bridge_directory()

    # ---- 任务登记 ---------------------------------------------------------

    @classmethod
    def is_registered(cls, task_name: str = TASK_NAME) -> bool:
        return cls._query_xml(task_name) != ""

    @classmethod
    def matches(cls, executable: Path, request_file: Path,
                task_name: str = TASK_NAME) -> bool:
        """已注册的任务是不是指向当前这个助手和这个请求文件。

        便携包会被解压到不同目录，同一个用户也可能换一个包；任务留着旧路径
        的话每次调用都会跑起一个找不到请求文件的进程，而 is_registered()
        仍然返回 True。用 /xml 而不是 /fo LIST 来读，是因为 XML 的元素名不
        随系统语言变化，而 LIST 的字段名会被本地化。
        """
        xml = cls._query_xml(task_name)
        if not xml:
            return False
        return str(executable) in xml and str(request_file) in xml

    @classmethod
    def _query_xml(cls, task_name: str) -> str:
        try:
            result = subprocess.run(
                ["schtasks.exe", "/query", "/tn", task_name, "/xml"],
                capture_output=True,
                timeout=60,
                creationflags=_SUBPROCESS_CREATION_FLAGS,
            )
        except (OSError, subprocess.TimeoutExpired):
            return ""
        if result.returncode:
            return ""
        return (result.stdout or b"").decode("utf-8", "replace")

    @classmethod
    def register(cls, task_name: str = TASK_NAME,
                 directory: Path | None = None) -> None:
        """注册常驻的 SYSTEM 任务。需要管理员权限，失败时抛 WpdUnavailableError。

        请求文件路径是固定的，直接写进任务的命令行里——这样 SYSTEM 侧那条命令
        行里没有任何随调用变化的内容，任务本身也就没什么可被利用的。
        """
        if platform.system() != "Windows":
            raise WpdUnavailableError("SYSTEM 计划任务只在 Windows 上可用。")
        executable = bridge_path()
        if executable is None:
            raise WpdUnavailableError(
                f"找不到 {BRIDGE_RELATIVE_PATH.name}；需要先构建助手。",
                code="bridge_missing",
            )
        request = (Path(directory) if directory is not None else bridge_directory()) / "request.txt"
        # schtasks 要求带空格的路径整体带引号，所以 /tr 的值本身是一个带引号
        # 的命令行字符串。
        command = f'"{executable}" --request "{request}"'
        cls._schtasks(["/create", "/tn", task_name, "/tr", command,
                       "/sc", "once", "/st", "00:00", "/ru", "SYSTEM", "/f"])

    @classmethod
    def unregister(cls, task_name: str = TASK_NAME) -> None:
        try:
            cls._schtasks(["/delete", "/tn", task_name, "/f"])
        except WpdUnavailableError:
            pass

    # ---- 调用 -------------------------------------------------------------

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess:
        if platform.system() != "Windows":
            raise WpdUnavailableError("SYSTEM 计划任务只在 Windows 上可用。")

        bridge = Path(argv[0]).parent / BRIDGE_RELATIVE_PATH.name
        if not bridge.is_file():
            raise WpdUnavailableError(f"找不到 {bridge}。", code="bridge_missing")

        self.directory.mkdir(parents=True, exist_ok=True)
        token = uuid.uuid4().hex[:12]
        request_file = self.directory / "request.txt"
        stdout_file = self.directory / f"out-{token}.json"
        stderr_file = self.directory / f"err-{token}.txt"
        code_file = self.directory / f"code-{token}.txt"
        for path in (stdout_file, stderr_file, code_file):
            path.unlink(missing_ok=True)

        # 请求固定写成同一个文件名，因为 SYSTEM 侧那条命令行必须是固定的。
        # 调用本身由 WpdHelper.lock 串行化，所以不会有两次调用抢同一个文件。
        request_file.write_text(
            "\n".join([token, *(str(argument) for argument in argv)]) + "\n",
            encoding="utf-8",
        )

        try:
            self._schtasks(["/run", "/tn", self.task_name])
            self._wait_for(request_file, stdout_file, stderr_file, code_file)
            stdout = stdout_file.read_bytes() if stdout_file.exists() else b""
            stderr = stderr_file.read_bytes() if stderr_file.exists() else b""
            returncode = 0
            if code_file.exists():
                try:
                    returncode = int(code_file.read_text("ascii", "ignore").strip() or 0)
                except ValueError:
                    returncode = 0
            return subprocess.CompletedProcess(argv, returncode, stdout, stderr)
        finally:
            for path in (request_file, stdout_file, stderr_file, code_file):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass

    def _wait_for(self, request_file: Path, stdout_file: Path,
                  stderr_file: Path, code_file: Path) -> None:
        """等 SYSTEM 侧跑完。

        退出码文件由 wpd-bridge.exe 最后写入，所以它出现即代表整条命令跑完，
        不需要再靠文件大小猜。请求文件被读走是很早的存活信号：任务根本没起
        来时它会一直躺在那里，这种失败快速报出来，不干等到整体超时。
        """
        started = time.monotonic()
        deadline = started + self.RUNNER_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            if code_file.exists():
                return
            if not request_file.exists():
                started = time.monotonic()  # 已经起来了，重新计时
            elif time.monotonic() - started > self.LIVENESS_SECONDS:
                raise WpdUnavailableError(
                    "SYSTEM 计划任务没有读取请求文件；任务可能未注册或当前账户"
                    "没有权限启动它。",
                    code="task_not_running",
                )
            time.sleep(0.2)
        detail = ""
        if stderr_file.exists():
            detail = stderr_file.read_text("utf-8", "replace").strip()
        raise WpdError(
            f"等待 SYSTEM 计划任务输出超时。{detail}".strip(),
            code="timeout",
        )

    # ---- schtasks ---------------------------------------------------------

    @staticmethod
    def _schtasks(arguments: list[str]) -> str:
        result = subprocess.run(
            ["schtasks.exe"] + arguments,
            capture_output=True,
            timeout=60,
            creationflags=_SUBPROCESS_CREATION_FLAGS,
        )
        if result.returncode:
            message = (result.stderr or result.stdout or b"").decode("utf-8", "replace").strip()
            raise WpdUnavailableError(
                f"schtasks {' '.join(arguments[0:2])} 失败：{message or result.returncode}",
                code="schtasks_failed",
            )
        return (result.stdout or b"").decode("utf-8", "replace")


_bridge_status: tuple[bool, str] | None = None


def system_channel_status(*, refresh: bool = False) -> tuple[bool, str]:
    """能不能把助手提升到 SYSTEM，结果在本进程内缓存。

    默认开启：Windows 上首次调用会尝试注册固定路径的计划任务（需要管理员权
    限）。注册不了不是错误——退回当前身份、把原因交给界面显示，比直接不可用
    要好。WPD_SYSTEM_HELPER=0 可以显式关掉这条路径，=1 用于强制。
    """
    global _bridge_status
    if _bridge_status is not None and not refresh:
        return _bridge_status

    if platform.system() != "Windows":
        _bridge_status = (False, "SYSTEM 助手只在 Windows 上可用。")
        return _bridge_status

    mode = os.environ.get(SYSTEM_HELPER_ENV_VAR, "").strip()
    if mode == "0":
        _bridge_status = (False, "已通过 WPD_SYSTEM_HELPER=0 关闭。")
        return _bridge_status

    executable = bridge_path()
    if executable is None:
        _bridge_status = (
            False,
            f"缺少 {BRIDGE_RELATIVE_PATH.name}，无法以 SYSTEM 身份读取媒体；"
            "需要用当前代码重新构建助手。",
        )
        return _bridge_status

    request_file = bridge_directory() / "request.txt"
    if BridgeTaskRunner.matches(executable, request_file):
        _bridge_status = (True, "")
        return _bridge_status

    try:
        BridgeTaskRunner.register(directory=request_file.parent)
    except WpdUnavailableError as exc:
        _bridge_status = (
            False,
            f"注册 SYSTEM 助手失败（{exc}）。以管理员身份运行一次即可启用，"
            f"或先手动执行：schtasks /create /tn {BRIDGE_TASK_NAME} /tr "
            f'\"<安装目录>\\bin\\wpd\\wpd-bridge.exe\" /sc once /st 00:00 /ru SYSTEM /f',
        )
        return _bridge_status

    _bridge_status = (True, "")
    return _bridge_status

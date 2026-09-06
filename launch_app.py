"""Log before importing GUI/native dependencies; used by portable launchers."""
from __future__ import annotations

import faulthandler
import io
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import platform
import sys
import threading
import traceback

LOGGER = logging.getLogger("phone_media.startup")
_stream_state = threading.local()


class LogStream(io.TextIOBase):
    """Bound each write, including libraries printing a line without a newline."""

    def __init__(self, level: int) -> None:
        self.level = level

    def writable(self) -> bool:
        return True

    @property
    def encoding(self) -> str:
        return "utf-8"

    def write(self, text: str) -> int:
        if text[:8192].strip() and not getattr(_stream_state, "writing", False):
            # A failed file handler may itself write to stderr (e.g. a full disk).
            _stream_state.writing = True
            try:
                LOGGER.log(self.level, "%s", text[:8192].rstrip())
            finally:
                _stream_state.writing = False
        return len(text)


def log_runtime_exception(kind: type, value: BaseException, tb) -> None:
    # Runtime exception messages can contain media names or device IDs.
    LOGGER.error("Unhandled %s (winerror=%s)\n%s", kind.__name__,
                 getattr(value, "winerror", None), "".join(traceback.format_tb(tb)))


def main() -> int:
    directory = Path(os.environ.get("PHONE_MEDIA_LOG_DIR") or
                     (Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) /
                      "PhoneMediaDesktop" / "Logs"))
    directory.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(directory / "startup.log", maxBytes=1024 * 1024,
                                  backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    LOGGER.setLevel(logging.INFO)
    LOGGER.propagate = False
    LOGGER.addHandler(handler)
    old_stdout, old_stderr, old_thread_hook = sys.stdout, sys.stderr, threading.excepthook
    sys.stdout, sys.stderr = LogStream(logging.INFO), LogStream(logging.INFO)
    native_log = None
    ui_ready = False

    def ready() -> None:
        nonlocal ui_ready
        ui_ready = True
        LOGGER.info("UI_READY")

    try:
        LOGGER.info("START pid=%s Python=%s Windows=%s machine=%s bits=%s",
                    os.getpid(), platform.python_version(), platform.version(),
                    platform.machine(), 64 if sys.maxsize > 2**32 else 32)
        native_log = (directory / "startup-native.log").open("w", encoding="utf-8")
        faulthandler.enable(native_log)
        threading.excepthook = lambda args: log_runtime_exception(
            args.exc_type, args.exc_value, args.exc_traceback)
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import tkinter
        tkinter.Tk.report_callback_exception = lambda _self, kind, value, tb: log_runtime_exception(kind, value, tb)
        import app
        LOGGER.info("APP_IMPORTED version=%s Tk=%s", app.APP_VERSION, tkinter.TkVersion)
        app.main(on_ready=ready)
        LOGGER.info("EXIT_OK")
        return 0
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (1 if exc.code else 0)
        LOGGER.info("EXIT code=%s", code)
        return code
    except BaseException as exc:
        if ui_ready:
            log_runtime_exception(type(exc), exc, exc.__traceback__)
        else:
            # Before UI/device polling starts: retain the missing module/DLL/Tcl error.
            LOGGER.exception("STARTUP_FAILED")
        return 1
    finally:
        if native_log is not None:
            faulthandler.disable()
            native_log.close()
        threading.excepthook = old_thread_hook
        sys.stdout, sys.stderr = old_stdout, old_stderr
        LOGGER.removeHandler(handler)
        handler.close()


if __name__ == "__main__":
    raise SystemExit(main())

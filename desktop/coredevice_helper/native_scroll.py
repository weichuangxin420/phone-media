# SPDX-License-Identifier: GPL-3.0-or-later
"""Pure report builders for the iOS 27 trackpad-style native scroll surface.

The iPhone exposes a touchscreenGesture HID surface at _ServiceID 1281
(0x501). It accepts two report families captured from Device Hub:

* AbsolutePointerReport (report ID 0x13 / 19, 19 bytes) positions the
  pointer the scroll gesture acts on. X/Y are signed 16.16 fixed point.
* ScrollReport (report ID 0x07, 21 bytes) carries one scroll frame:
  flags/phase (byte 1), momentum (byte 2), signed int8 X/Y deltas
  (bytes 3-4), signed 16.16 accelX/accelY (bytes 5-12) and the raw
  mach_absolute_time() tick (bytes 13-20).

No third-party SDK is imported: this module only needs the standard library
so it can be unit-tested offline and runs inside the isolated helper process.
"""
from __future__ import annotations

import ctypes
import math
import struct
import sys
import time

REPORT_ID_SCROLL = 7
REPORT_ID_ABSOLUTE_POINTER = 19
SCROLL_REPORT_BYTES = 21
ABSOLUTE_POINTER_REPORT_BYTES = 19

PHASE_MOMENTUM = 0x00
PHASE_MAY_BEGIN = 0x80
PHASE_BEGIN = 0x01
PHASE_CHANGE = 0x02
PHASE_END = 0x04
SCROLL_PHASES = frozenset({PHASE_MOMENTUM, PHASE_MAY_BEGIN, PHASE_BEGIN, PHASE_CHANGE, PHASE_END})

MOMENTUM_NONE = 0
MOMENTUM_CONTINUE = 1
MOMENTUM_START = 2
SCROLL_MOMENTA = frozenset({MOMENTUM_NONE, MOMENTUM_CONTINUE, MOMENTUM_START})

NATIVE_SCROLL_SERVICE_ID = 0x501  # 1281
NATIVE_SCROLL_DEVICE_HINT = "Trackpad"
POINTER_EDGE_MIN = 0.02
POINTER_EDGE_MAX = 0.98
ACCEL_DIVISOR = 40.0
INT8_MIN = -128
INT8_MAX = 127

_TIMESTAMP_MASK = (1 << 64) - 1

_mach_absolute_time = None
if sys.platform == "darwin":
    try:
        _mach_absolute_time = ctypes.CDLL("/usr/lib/libSystem.B.dylib").mach_absolute_time
        _mach_absolute_time.restype = ctypes.c_uint64
        _mach_absolute_time.argtypes = ()
    except (AttributeError, OSError):
        _mach_absolute_time = None


def mach_absolute_time() -> int:
    """Raw Mach absolute-time ticks from libSystem, or a monotonic fallback."""
    if _mach_absolute_time is not None:
        try:
            return int(_mach_absolute_time())
        except OSError:
            pass
    return time.monotonic_ns() & _TIMESTAMP_MASK


def _finite(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("invalid_input")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise ValueError("invalid_input")
    return numeric


def _timestamp(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= _TIMESTAMP_MASK:
        raise ValueError("invalid_input")
    return value


def _edge(value: object) -> float:
    return min(POINTER_EDGE_MAX, max(POINTER_EDGE_MIN, _finite(value)))


def _fixed_16_16(value: float) -> int:
    fixed = int(round(value * 65536.0))
    return max(-(1 << 31), min((1 << 31) - 1, fixed))


def _int8_delta(value: object) -> int:
    return max(INT8_MIN, min(INT8_MAX, int(round(_finite(value)))))


def build_absolute_pointer_report(x: object, y: object, *, timestamp: int | None = None) -> bytes:
    """Build the 19-byte AbsolutePointerReport (ID 19) at normalized x/y.

    The pointer is clamped to 0.02..0.98 so a gesture never starts exactly on
    a screen edge, matching the ipb/Device Hub sequence. The timestamp covers
    bytes 11-18; byte 9 is the button mask and byte 10 stays reserved.
    """
    ticks = mach_absolute_time() if timestamp is None else _timestamp(timestamp)
    report = struct.pack(
        "<BiiBxQ",
        REPORT_ID_ABSOLUTE_POINTER,
        _fixed_16_16(_edge(x)),
        _fixed_16_16(_edge(y)),
        0,
        ticks,
    )
    assert len(report) == ABSOLUTE_POINTER_REPORT_BYTES
    return report


def build_scroll_report(
    phase: int,
    *,
    momentum: int = MOMENTUM_NONE,
    delta_x: object = 0,
    delta_y: object = 0,
    timestamp: int | None = None,
) -> bytes:
    """Build the 21-byte ScrollReport (ID 7) for one native scroll frame.

    delta_x/delta_y are already in the UI contract's DOM wheel direction
    (positive means content up/left); the worker forwards them without
    negating. They are rounded and clamped to int8; accelX/accelY are the
    actually emitted int8 delta divided by 40 in 16.16 fixed point, the
    magnitude verified against ipb on a real iPhone.
    """
    if isinstance(phase, bool) or not isinstance(phase, int) or phase not in SCROLL_PHASES:
        raise ValueError("invalid_input")
    if isinstance(momentum, bool) or not isinstance(momentum, int) or momentum not in SCROLL_MOMENTA:
        raise ValueError("invalid_input")
    if phase != PHASE_MOMENTUM and momentum != MOMENTUM_NONE:
        raise ValueError("invalid_input")
    x = _int8_delta(delta_x)
    y = _int8_delta(delta_y)
    accel_x = int(round(x / ACCEL_DIVISOR * 65536.0))
    accel_y = int(round(y / ACCEL_DIVISOR * 65536.0))
    ticks = mach_absolute_time() if timestamp is None else _timestamp(timestamp)
    report = struct.pack("<BBBbbiiQ", REPORT_ID_SCROLL, phase, momentum, x, y, accel_x, accel_y, ticks)
    assert len(report) == SCROLL_REPORT_BYTES
    return report


def native_scroll_service_id(reply: object) -> int | None:
    """Return 0x501 only when the trackpad-style gesture surface is present.

    The iOS 27 trackpad surface is identified by both _ServiceID == 1281 and
    DeviceTypeHint == "Trackpad". A missing surface or a descriptor with
    another hint must leave the renderer on the synthetic-touch fallback.
    """
    if isinstance(reply, dict):
        services = reply.get("connectedServices")
    elif isinstance(reply, list):
        services = reply
    else:
        return None
    if not isinstance(services, list):
        return None
    matches = 0
    for service in services:
        if not isinstance(service, dict):
            continue
        service_id = service.get("_ServiceID")
        hint = service.get("DeviceTypeHint")
        if (isinstance(service_id, int) and not isinstance(service_id, bool)
                and service_id == NATIVE_SCROLL_SERVICE_ID
                and isinstance(hint, str) and hint.strip().lower() == NATIVE_SCROLL_DEVICE_HINT.lower()):
            matches += 1
    return NATIVE_SCROLL_SERVICE_ID if matches == 1 else None


def native_scroll_supported(reply: object) -> bool:
    return native_scroll_service_id(reply) is not None


__all__ = [
    "ABSOLUTE_POINTER_REPORT_BYTES",
    "ACCEL_DIVISOR",
    "MOMENTUM_CONTINUE",
    "MOMENTUM_NONE",
    "MOMENTUM_START",
    "NATIVE_SCROLL_SERVICE_ID",
    "PHASE_BEGIN",
    "PHASE_CHANGE",
    "PHASE_END",
    "PHASE_MAY_BEGIN",
    "PHASE_MOMENTUM",
    "POINTER_EDGE_MAX",
    "POINTER_EDGE_MIN",
    "REPORT_ID_ABSOLUTE_POINTER",
    "REPORT_ID_SCROLL",
    "SCROLL_REPORT_BYTES",
    "build_absolute_pointer_report",
    "build_scroll_report",
    "mach_absolute_time",
    "native_scroll_service_id",
    "native_scroll_supported",
]

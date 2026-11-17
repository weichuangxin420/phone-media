# SPDX-License-Identifier: GPL-3.0-or-later
"""Pure validation shared by the isolated CoreDevice worker and its tests."""
from __future__ import annotations

import math
import uuid

MAX_TEXT_BYTES = 64 * 1024
MAX_LINE_BYTES = 512 * 1024
TEXT_UTIS = frozenset({"public.utf8-plain-text", "public.plain-text", "public.text"})


def text_value(value: object) -> str:
    if not isinstance(value, str) or "\0" in value:
        raise ValueError("invalid_text")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError:
        raise ValueError("invalid_text") from None
    if size > MAX_TEXT_BYTES:
        raise ValueError("text_too_large")
    return value


def number(value: object, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("invalid_input")
    if not low <= value <= high:
        raise ValueError("invalid_input")
    return float(value)


def choose_display(reply: dict) -> dict:
    """Never invent a display/service ID when discovery is ambiguous."""
    candidates = [d for d in reply.get("displays", []) if isinstance(d, dict) and not d.get("external")]
    active = [d for d in candidates if d.get("active") is True]
    lit = [d for d in candidates if d.get("backlightState") not in {None, "off"}]
    if len(active) > 1:
        raise ValueError("ambiguous_display")
    selected = active if len(active) == 1 else lit if len(lit) == 1 else candidates
    if len(selected) != 1 or isinstance(selected[0].get("displayId"), bool) or not isinstance(selected[0].get("displayId"), int):
        raise ValueError("ambiguous_display")
    return selected[0]


def touchscreen_id(reply: dict, display: dict) -> int:
    services = [s for s in reply.get("connectedServices", []) if isinstance(s, dict)]
    uid = display.get("uniqueId")
    matches = [s for s in services if uid and s.get("displayUUID") == uid]
    # Older single-panel DDIs omit displayUUID, but still enumerate the physical
    # touchscreen as _ServiceID 257. Accept it only for an already unique display.
    if not matches:
        matches = [s for s in services if s.get("_ServiceID") == 257 and not s.get("displayUUID")
                   and s.get("PrimaryUsagePage") == 13 and s.get("PrimaryUsage") == 4]
    if len(matches) != 1 or not isinstance(matches[0].get("_ServiceID"), int):
        raise ValueError("ambiguous_touchscreen")
    return matches[0]["_ServiceID"]


def pure_text_primary(snapshot: dict) -> bool:
    """Metadata-only gate. Never pull an image/file/rich primary representation."""
    pb = snapshot.get("pasteboard", snapshot)
    items = pb.get("items", []) if isinstance(pb, dict) else []
    if len(items) != 1 or not isinstance(items[0], dict):
        return False
    item = items[0]
    types = item.get("types")
    if not isinstance(types, list) or not types or types[0] not in TEXT_UTIS:
        return False
    datum = item.get("data", {}).get(types[0], {})
    if not isinstance(datum, dict):
        return False
    size = datum.get("size")
    return size is None or (isinstance(size, int) and 0 <= size <= MAX_TEXT_BYTES)


def owned_stream_tokens(status: dict, session_id: uuid.UUID) -> list[int]:
    """Only tokens explicitly tied to our session UUID can ever be stopped.

    Device/DDI revisions vary in the status envelope. Walk dictionaries, but
    never infer ownership just because a session appeared between two reads.
    """
    result: set[int] = set()
    expected = str(session_id).lower()

    def visit(value: object, depth: int = 0) -> None:
        if depth > 12:
            return
        if isinstance(value, dict):
            connection = value.get("connection", value)
            options = connection.get("options", {}) if isinstance(connection, dict) else {}
            client = options.get("avcMediaStreamOptionClientSessionID", {}) if isinstance(options, dict) else {}
            client = client.get("uuid") if isinstance(client, dict) else client
            if str(client).lower() == expected:
                for name in ("identifier", "token", "streamIdentifier", "id"):
                    token = value.get(name)
                    if isinstance(token, int) and not isinstance(token, bool) and 0 <= token <= 0xFFFFFFFF:
                        result.add(token)
            for nested in value.values():
                visit(nested, depth + 1)
        elif isinstance(value, list):
            for nested in value[:128]:
                visit(nested, depth + 1)

    visit(status)
    return sorted(result)

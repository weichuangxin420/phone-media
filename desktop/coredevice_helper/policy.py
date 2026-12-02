# SPDX-License-Identifier: GPL-3.0-or-later
"""Pure validation shared by the isolated CoreDevice worker and its tests."""
from __future__ import annotations

import math
import uuid

MAX_TEXT_BYTES = 64 * 1024
MAX_LINE_BYTES = 512 * 1024
TEXT_UTIS = frozenset({"public.utf8-plain-text", "public.plain-text", "public.text"})


def canonical_udid_match(device_serial: object, target: object) -> bool:
    """Case- and hyphen-insensitive exact hex UDID/serial comparison; never prefix/fuzzy."""
    left = str(device_serial or "").strip().replace("-", "").lower()
    right = str(target or "").strip().replace("-", "").lower()
    return bool(left) and left == right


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


# Apple's DisplayService appends a fixed 14-byte proprietary footer after the
# final fragment of each coded-slice NAL; strip it on exact suffix match.
_DISPLAYSERVICE_NAL_TRAILER = bytes.fromhex("04f00ac0000003000004ec0ab003")


def _is_key_nal(nal_type: int) -> bool:
    return nal_type in (19, 20, 21)


def _strip_displayservice_trailer(nal: bytes) -> bytes:
    if nal.endswith(_DISPLAYSERVICE_NAL_TRAILER):
        return nal[: -len(_DISPLAYSERVICE_NAL_TRAILER)]
    return nal


def depacketize_hevc(payload: bytes, fu_buffer: bytearray, nal_out: list[bytes]) -> None:
    """Process one RTP/HEVC payload (RFC 7798) and emit complete NAL units."""
    if len(payload) < 2:
        return
    nal_type = (payload[0] >> 1) & 0x3F
    if nal_type == 48:  # Aggregation Packet (AP)
        i = 2
        while i + 2 <= len(payload):
            size = int.from_bytes(payload[i : i + 2], "big")
            i += 2
            if i + size > len(payload):
                break
            nal_out.append(payload[i : i + size])
            i += size
    elif nal_type == 49:  # Fragmentation Unit (FU)
        if len(payload) < 3:
            return
        fu_header = payload[2]
        start = fu_header & 0x80
        end = fu_header & 0x40
        original_nal_type = fu_header & 0x3F
        if start:
            orig_byte0 = (payload[0] & 0x81) | (original_nal_type << 1)
            orig_byte1 = payload[1]
            fu_buffer[:] = bytes([orig_byte0, orig_byte1]) + payload[3:]
        elif fu_buffer:
            fu_buffer.extend(payload[3:])
        if end and fu_buffer:
            nal_out.append(_strip_displayservice_trailer(bytes(fu_buffer)))
            fu_buffer.clear()
    else:
        nal_out.append(_strip_displayservice_trailer(payload))


def hevc_codec_string_from_sps(sps_nal: bytes) -> str:
    """Parse HEVC SPS NAL unit and return ISO/IEC 14496-15 §A.3.3.1 WebCodecs codec string."""
    rb = bytearray()
    i = 2
    while i < len(sps_nal):
        if i + 2 < len(sps_nal) and sps_nal[i] == 0 and sps_nal[i + 1] == 0 and sps_nal[i + 2] == 3:
            rb.extend(sps_nal[i : i + 2])
            i += 3
        else:
            rb.append(sps_nal[i])
            i += 1
    pos = 0

    def read_bits(n: int) -> int:
        nonlocal pos
        v = 0
        for _ in range(n):
            v = (v << 1) | ((rb[pos >> 3] >> (7 - (pos & 7))) & 1)
            pos += 1
        return v

    read_bits(4)
    read_bits(3)
    read_bits(1)
    profile_space = read_bits(2)
    tier_flag = read_bits(1)
    profile_idc = read_bits(5)
    pcf = read_bits(32)
    cif = read_bits(48)
    level_idc = read_bits(8)
    rev = 0
    x = pcf
    for _ in range(32):
        rev = (rev << 1) | (x & 1)
        x >>= 1
    ps_char = ("", "A", "B", "C")[profile_space]
    tier_char = "H" if tier_flag else "L"
    cif_hex = f"{cif:012X}"
    while len(cif_hex) > 2 and cif_hex.endswith("00"):
        cif_hex = cif_hex[:-2]
    return f"hev1.{ps_char}{profile_idc}.{rev:X}.{tier_char}{level_idc}.{cif_hex}"

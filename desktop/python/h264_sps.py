"""把 H.264 SPS 重写为低延迟 VUI，避免 VideoToolbox 按 Level 最大 DPB 缓冲。

iPhone 的 VideoToolbox 编码器只在编码器属性里设置 AllowFrameReordering=false，
默认不会把 max_num_reorder_frames / max_dec_frame_buffering 写进 SPS VUI。
macOS WebCodecs 的硬件解码器会因此按 Level 5.1 的最大 DPB（1206x2622 下 14 帧）
排队输出，实测 decode() 到 output() 约 230 到 300 ms；Android/scrcpy 的 SPS 显式写了
bitstream_restriction，故没有这个问题。这里只改 SPS 参数集，不改 PPS、像素数据或协议。
"""
from __future__ import annotations

import re

SPS_NAL_TYPE = 7
_ANNEXB = re.compile(b"\x00\x00\x00?\x01")
_HIGH_PROFILES = frozenset((100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135))


class _Bits:
    def __init__(self, bits: list[int]) -> None:
        self.bits = bits
        self.pos = 0

    def read(self, count: int = 1) -> int:
        if self.pos + count > len(self.bits):
            raise ValueError("truncated SPS")
        value = 0
        for _ in range(count):
            value = (value << 1) | self.bits[self.pos]
            self.pos += 1
        return value

    def ue(self) -> int:
        zeros = 0
        while self.read() == 0:
            zeros += 1
            if zeros > 31:
                raise ValueError("invalid SPS")
        return (1 << zeros) - 1 + self.read(zeros)

    def se(self) -> int:
        value = self.ue()
        return (value + 1) // 2 if value & 1 else -(value // 2)


def _bytes_to_bits(data: bytes) -> list[int]:
    return [(value >> (7 - index)) & 1 for value in data for index in range(8)]


def _bits_to_bytes(bits: list[int]) -> bytes:
    padded = list(bits)
    while len(padded) % 8:
        padded.append(0)
    return bytes(
        sum(padded[offset + index] << (7 - index) for index in range(8))
        for offset in range(0, len(padded), 8)
    )


def _remove_emulation(payload: bytes) -> bytes:
    out = bytearray()
    index = 0
    while index < len(payload):
        if index + 2 < len(payload) and payload[index:index + 3] == b"\x00\x00\x03":
            out += b"\x00\x00"
            index += 3
        else:
            out.append(payload[index])
            index += 1
    return bytes(out)


def _add_emulation(rbsp: bytes) -> bytes:
    out = bytearray()
    zeros = 0
    for value in rbsp:
        if zeros >= 2 and value <= 3:
            out.append(3)
            zeros = 0
        out.append(value)
        zeros = zeros + 1 if value == 0 else 0
    return bytes(out)


def _trailing_start(bits: list[int]) -> int:
    for index in range(len(bits) - 1, -1, -1):
        if bits[index] == 1:
            if any(bits[index + 1:]):
                raise ValueError("invalid RBSP trailing bits")
            return index
    raise ValueError("missing RBSP trailing bits")


def _skip_scaling_list(reader: _Bits, size: int) -> None:
    last = 8
    next_scale = 8
    for _ in range(size):
        if next_scale != 0:
            delta = reader.se()
            next_scale = (last + delta + 256) % 256
        last = next_scale if next_scale != 0 else last


def _skip_hrd(reader: _Bits) -> None:
    count = reader.ue() + 1
    reader.read(4)
    reader.read(4)
    for _ in range(count):
        reader.ue()
        reader.ue()
        reader.read(1)
    reader.read(5)
    reader.read(5)
    reader.read(5)
    reader.read(5)


def _parse_sps(bits: list[int]) -> dict[str, int | bool]:
    reader = _Bits(bits)
    profile_idc = reader.read(8)
    reader.read(8)
    reader.read(8)
    reader.ue()  # seq_parameter_set_id
    chroma_format_idc = 1
    if profile_idc in _HIGH_PROFILES:
        chroma_format_idc = reader.ue()
        if chroma_format_idc == 3:
            reader.read(1)
        reader.ue()  # bit_depth_luma_minus8
        reader.ue()  # bit_depth_chroma_minus8
        reader.read(1)  # qpprime_y_zero_transform_bypass_flag
        if reader.read(1):
            for index in range(8 if chroma_format_idc != 3 else 12):
                if reader.read(1):
                    _skip_scaling_list(reader, 16 if index < 6 else 64)
    reader.ue()  # log2_max_frame_num_minus4
    pic_order_cnt_type = reader.ue()
    if pic_order_cnt_type == 0:
        reader.ue()  # log2_max_pic_order_cnt_lsb_minus4
    elif pic_order_cnt_type == 1:
        reader.read(1)
        reader.se()
        reader.se()
        for _ in range(reader.ue()):
            reader.se()
    refs_pos = reader.pos
    refs = reader.ue()  # max_num_ref_frames；决定 DPB 下限
    reader.read(1)  # gaps_in_frame_num_value_allowed_flag
    reader.ue()  # pic_width_in_mbs_minus1
    reader.ue()  # pic_height_in_map_units_minus1
    frame_mbs_only = reader.read(1)
    if not frame_mbs_only:
        reader.read(1)  # mb_adaptive_frame_field_flag
    reader.read(1)  # direct_8x8_inference_flag
    if reader.read(1):  # frame_cropping_flag
        for _ in range(4):
            reader.ue()
    vui_flag_pos = reader.pos
    vui = bool(reader.read(1))
    info: dict[str, int | bool] = {
        "vui": vui, "vui_flag_pos": vui_flag_pos,
        "refs": refs, "refs_pos": refs_pos,
    }
    if not vui:
        return info
    if reader.read(1):  # aspect_ratio_info_present_flag
        aspect_ratio_idc = reader.read(8)
        if aspect_ratio_idc == 255:
            reader.read(16)
            reader.read(16)
    if reader.read(1):  # overscan_info_present_flag
        reader.read(1)
    if reader.read(1):  # video_signal_type_present_flag
        reader.read(3)
        reader.read(1)
        if reader.read(1):
            reader.read(8)
            reader.read(8)
            reader.read(8)
    if reader.read(1):  # chroma_loc_info_present_flag
        reader.ue()
        reader.ue()
    if reader.read(1):  # timing_info_present_flag
        reader.read(32)
        reader.read(32)
        reader.read(1)
    nal_hrd = bool(reader.read(1))
    if nal_hrd:
        _skip_hrd(reader)
    vcl_hrd = bool(reader.read(1))
    if vcl_hrd:
        _skip_hrd(reader)
    if nal_hrd or vcl_hrd:
        reader.read(1)
    reader.read(1)  # pic_struct_present_flag
    restriction_flag_pos = reader.pos
    restriction = bool(reader.read(1))
    info["restriction"] = restriction
    info["restriction_flag_pos"] = restriction_flag_pos
    if restriction:
        reader.read(1)  # motion_vectors_over_pic_boundaries_flag
        reader.ue()  # max_bytes_per_pic_denom
        reader.ue()  # max_bits_per_mb_denom
        reader.ue()  # log2_max_mv_length_horizontal
        reader.ue()  # log2_max_mv_length_vertical
        info["reorder"] = reader.ue()
        info["buffering"] = reader.ue()
        info["restriction_end"] = reader.pos
    return info


def _ue_bits(value: int) -> list[int]:
    encoded = bin(value + 1)[2:]
    return [0] * (len(encoded) - 1) + [int(bit) for bit in encoded]


def _restriction_bits(refs: int) -> list[int]:
    # H.264 要求 max_dec_frame_buffering >= max_num_ref_frames；不能为了
    # 低延迟把 buffering 固定成 1，否则 refs>1 的合法码流会生成非法 VUI。
    buffering = max(refs, 1)
    return [1] + _ue_bits(0) * 4 + _ue_bits(0) + _ue_bits(buffering)


def _minimal_vui_bits(refs: int) -> list[int]:
    return [0, 0, 0, 0, 0, 0, 0, 0, 1] + _restriction_bits(refs)


def _rewrite_sps_nal(nal: bytes) -> tuple[bytes, bool]:
    if len(nal) < 4:
        return nal, False
    header = nal[0]
    bits = _bytes_to_bits(_remove_emulation(nal[1:]))
    info = _parse_sps(bits)
    refs = int(info["refs"])
    expected_buffering = max(refs, 1)
    trailing_start = _trailing_start(bits)
    syntax = bits[:trailing_start]
    if not info["vui"]:
        flag_pos = int(info["vui_flag_pos"])
        new_bits = syntax[:flag_pos] + [1] + _minimal_vui_bits(refs) + syntax[flag_pos + 1:]
        changed = True
    elif not info["restriction"]:
        flag_pos = int(info["restriction_flag_pos"])
        new_bits = syntax[:flag_pos] + [1] + _restriction_bits(refs) + syntax[flag_pos + 1:]
        changed = True
    else:
        if info.get("reorder") == 0 and info.get("buffering") == expected_buffering:
            return nal, False
        flag_pos = int(info["restriction_flag_pos"]) + 1
        end_pos = int(info["restriction_end"])
        new_bits = syntax[:flag_pos] + _restriction_bits(refs) + syntax[end_pos:]
        changed = True
    new_bits.append(1)
    while len(new_bits) % 8:
        new_bits.append(0)
    check = _parse_sps(new_bits)
    if not (
        check.get("vui") and check.get("restriction")
        and check.get("reorder") == 0
        and check.get("buffering") == max(int(check.get("refs", 1)), 1)
    ):
        return nal, False
    return bytes([header]) + _add_emulation(_bits_to_bytes(new_bits)), changed


def rewrite_low_latency_config(data: bytes) -> tuple[bytes, bool]:
    """重写 H.264 配置包中的 SPS；无法安全解析时原样返回。"""
    if not data or len(data) < 8:
        return data, False
    matches = list(_ANNEXB.finditer(data))
    if not matches:
        return data, False
    output = bytearray()
    changed = False
    cursor = 0
    for index, match in enumerate(matches):
        output += data[cursor:match.start()]
        start_code = data[match.start():match.end()]  # 保留原始 3/4 字节起始码
        nal_start = match.end()
        nal_end = matches[index + 1].start() if index + 1 < len(matches) else len(data)
        nal = data[nal_start:nal_end]
        if nal and (nal[0] & 31) == SPS_NAL_TYPE:
            try:
                nal, rewritten = _rewrite_sps_nal(nal)
            except Exception:  # 解析器异常不得中断视频线程；安全回退原 NAL
                rewritten = False
            changed = changed or rewritten
        output += start_code + nal
        cursor = nal_end
    output += data[cursor:]
    return bytes(output), changed


__all__ = ["rewrite_low_latency_config"]


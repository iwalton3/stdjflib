"""A Dolby Vision RPU writer, and the splice that puts it into an HEVC stream.

There is no Dolby Vision *encoder* outside licensed tooling, but a profile 5
or 8 stream is an ordinary single-layer HEVC stream with one extra NAL unit
per access unit — type 62, the "Reference Processing Unit" — plus a
configuration record in the container. Both halves are reachable here:

* the RPU is written by hand, like `vobsub.py` and `pgs.py`. It is the
  smallest one ffmpeg's decoder accepts: static colour metadata, an identity
  reshaping curve (one first-order polynomial per component, coefficients
  0 and 1.0), no NLQ, and two extension blocks, L1 (per-frame min/avg/max)
  and L6 (the MaxCLL/MaxFALL the HDR10 base layer already carries);
* `splice` appends one RPU NAL to the end of every access unit of an Annex B
  stream, which is where ffmpeg's HEVC decoder looks for it;
* ffmpeg's `dovi_rpu` bitstream filter then writes the configuration record
  (`dvcC`/`dvvC` in MP4, a BlockAdditionMapping in Matroska) from the stream's
  colour tags, and re-serialises every RPU through ffmpeg's own writer on the
  way. That re-serialisation is why the file in the library carries ffmpeg's
  RPUs and not these: what this module writes only has to *parse*.

ffmpeg's libx265 wrapper can write RPUs itself (`-dolbyvision 1`), but only
from `AV_FRAME_DATA_DOVI_METADATA` attached to each input frame, and nothing on
an ffmpeg command line attaches that to a synthetic frame — it fails on the
first frame with "Invalid data". x265's own `--dolby-vision-rpu` is read by
the x265 command-line program, not by the library ffmpeg links, so it is out
of reach too.

Format reference: the RPU syntax as implemented by ffmpeg's `dovi_rpudec.c`
and `dovi_rpuenc.c`. The CRC is CRC-32/MPEG-2 (polynomial 0x04C11DB7, MSB
first, initial 0xFFFFFFFF, no final XOR) — *not* `zlib.crc32`, which is the
reflected variant and produces a checksum ffmpeg's `-err_detect crccheck`
rejects. `tests/test_dovi.py` round-trips everything here through a parser
written in the test.
"""

from __future__ import annotations

import dataclasses

# NAL unit type 62 (UNSPEC62), layer 0, temporal id plus one = 1.
NAL_HEADER = bytes([62 << 1, 0x01])
# First byte of every HEVC RPU payload; ffmpeg rejects anything else.
RPU_PREFIX = 0x19
TERMINATOR = 0x80

# Fixed-point reshaping coefficients: value = coef / 2**COEF_LOG2_DENOM.
COEF_LOG2_DENOM = 23

# The static colour block of a BT.2020 PQ source, as every profile 8.1 file
# in the wild carries it: YCbCr->RGB at 2**13, its offsets at 2**28,
# RGB->LMS at 2**14. ffmpeg validates only signal_bit_depth (8..16).
YCC_TO_RGB = (9574, 0, 13802, 9574, -1540, -5348, 9574, 17610, 0)
YCC_TO_RGB_OFFSET = (16777216, 134217728, 134217728)
RGB_TO_LMS = (7222, 8771, 390, 2654, 12430, 1300, 0, 422, 15962)


@dataclasses.dataclass(frozen=True)
class Profile:
    """What separates the single-layer profiles, and where each half lives.

    Profile 8 and 5 are told apart *inside the RPU* by `vdr_rpu_profile` (1
    against 0) and the base layer's range flag: ffmpeg's
    `ff_dovi_guess_profile_hevc` reads exactly those two. 8.1, 8.2 and 8.4 are
    *not* in the RPU at all — the suffix is the container record's
    compatibility id, which `dovi_rpu` derives from the stream's colour tags:
    PQ/BT.2020 -> 1, BT.709 -> 2, HLG/BT.2020 -> 4, and an untagged stream is
    taken to be IPTPQc2, i.e. profile 5 with id 0.
    """
    name: str
    vdr_rpu_profile: int
    bl_full_range: bool
    # (primaries, transfer, matrix) the base layer is tagged with, or None
    # for untagged, which is what makes `dovi_rpu` choose profile 5.
    color: tuple[str, str, str] | None
    dv_profile: int
    compat_id: int


PROFILES = {
    "8.1": Profile("8.1", 1, False, ("bt2020", "smpte2084", "bt2020nc"), 8, 1),
    "8.4": Profile("8.4", 1, False, ("bt2020", "arib-std-b67", "bt2020nc"), 8, 4),
    "5": Profile("5", 0, True, None, 5, 0),
}


# --------------------------------------------------------------------------
# Bits
# --------------------------------------------------------------------------

class BitWriter:
    def __init__(self) -> None:
        self.bits: list[int] = []

    def u(self, n: int, value: int) -> None:
        if value < 0 or value >= 1 << n:
            raise ValueError(f"{value} does not fit in {n} bits")
        self.bits.extend((value >> (n - 1 - i)) & 1 for i in range(n))

    def s(self, n: int, value: int) -> None:
        if not -(1 << (n - 1)) <= value < 1 << (n - 1):
            raise ValueError(f"{value} does not fit in {n} signed bits")
        self.u(n, value & ((1 << n) - 1))

    def ue(self, value: int) -> None:
        """Exp-Golomb: `value + 1` in binary, preceded by one fewer zeros."""
        v = value + 1
        self.u(2 * v.bit_length() - 1, v)

    def se(self, value: int) -> None:
        self.ue(2 * value - 1 if value > 0 else -2 * value)

    def align(self) -> None:
        while len(self.bits) % 8:
            self.bits.append(0)

    def to_bytes(self) -> bytes:
        if len(self.bits) % 8:
            raise ValueError("not byte-aligned")
        out = bytearray()
        for i in range(0, len(self.bits), 8):
            byte = 0
            for b in self.bits[i:i + 8]:
                byte = byte << 1 | b
            out.append(byte)
        return bytes(out)


def _crc_table() -> list[int]:
    table = []
    for i in range(256):
        c = i << 24
        for _ in range(8):
            c = ((c << 1) ^ 0x04C11DB7) if c & 0x80000000 else c << 1
        table.append(c & 0xFFFFFFFF)
    return table


_CRC = _crc_table()


def crc32_mpeg2(data: bytes) -> int:
    crc = 0xFFFFFFFF
    for b in data:
        crc = ((crc << 8) & 0xFFFFFFFF) ^ _CRC[(crc >> 24) ^ b]
    return crc


def escape(payload: bytes) -> bytes:
    """Insert emulation-prevention bytes: no `00 00 0x` with x <= 3 survives."""
    out = bytearray()
    zeros = 0
    for b in payload:
        if zeros >= 2 and b <= 3:
            out.append(3)
            zeros = 0
        out.append(b)
        zeros = zeros + 1 if b == 0 else 0
    return bytes(out)


# --------------------------------------------------------------------------
# The RPU
# --------------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class Levels:
    """The dynamic metadata, all in 12-bit PQ codes except L6's nits."""
    min_pq: int = 0
    avg_pq: int = 1229          # ~100 nits
    max_pq: int = 2081          # ~1000 nits, the mastering peak below
    max_luminance: int = 1000   # L6, nits
    min_luminance: int = 1      # L6, 0.0001 nits
    max_cll: int = 1000
    max_fall: int = 400


def rpu(profile: Profile, levels: Levels = Levels(), *,
        bl_bit_depth: int = 10, scene_refresh: bool = True) -> bytes:
    """One RPU payload, from the 0x19 prefix to the 0x80 terminator.

    Unescaped: `nal` adds the NAL header and the emulation prevention.
    """
    w = BitWriter()
    # rpu_data_header()
    w.u(6, 2)                       # rpu_type
    w.u(11, 18)                     # rpu_format: (rpu_format & 0x700) == 0
    w.u(4, profile.vdr_rpu_profile)
    w.u(4, 0)                       # vdr_rpu_level
    w.u(1, 1)                       # vdr_seq_info_present_flag
    w.u(1, 0)                       # chroma_resampling_explicit_filter_flag
    w.u(2, 0)                       # coefficient_data_type: fixed point
    w.ue(COEF_LOG2_DENOM)
    w.u(2, 1)                       # vdr_rpu_normalized_idc
    w.u(1, int(profile.bl_full_range))
    w.ue(bl_bit_depth - 8)
    w.ue(bl_bit_depth - 8)          # el_bit_depth (ext_mapping_idc 0 above it)
    w.ue(12 - 8)                    # vdr_bit_depth
    w.u(1, 0)                       # spatial_resampling_filter_flag
    w.u(3, 0)                       # reserved / dm compression: none
    w.u(1, 0)                       # el_spatial_resampling_filter_flag
    w.u(1, 1)                       # disable_residual_flag: no NLQ, no EL
    w.u(1, 1)                       # vdr_dm_metadata_present_flag
    w.u(1, 0)                       # use_prev_vdr_rpu_flag
    w.ue(0)                         # vdr_rpu_id
    w.ue(0)                         # mapping_color_space
    w.ue(0)                         # mapping_chroma_format_idc
    top = (1 << bl_bit_depth) - 1
    for _ in range(3):              # pivots: one piece spanning the range
        w.ue(0)                     # num_pivots_minus2
        w.u(bl_bit_depth, 0)
        w.u(bl_bit_depth, top)      # delta from the previous pivot
    w.ue(0)                         # num_x_partitions_minus1
    w.ue(0)                         # num_y_partitions_minus1
    # vdr_rpu_data_payload(): identity, y = 0 + 1.0 * x, per component
    for _ in range(3):
        w.ue(0)                     # mapping_idc: polynomial
        w.ue(0)                     # poly_order_minus1: first order
        w.u(1, 0)                   # linear_interp_flag
        for coef in (0, 1 << COEF_LOG2_DENOM):
            w.se(coef >> COEF_LOG2_DENOM)
            w.u(COEF_LOG2_DENOM, coef & ((1 << COEF_LOG2_DENOM) - 1))
    # vdr_dm_data_payload()
    w.ue(0)                         # affected_dm_metadata_id
    w.ue(0)                         # current_dm_metadata_id
    w.ue(int(scene_refresh))
    for v in YCC_TO_RGB:
        w.s(16, v)
    for v in YCC_TO_RGB_OFFSET:
        w.u(32, v)
    for v in RGB_TO_LMS:
        w.s(16, v)
    w.u(16, 65535)                  # signal_eotf: PQ
    w.u(16, 0)
    w.u(16, 0)
    w.u(32, 0)
    w.u(5, 12)                      # signal_bit_depth
    w.u(2, 0)                       # signal_color_space: YCbCr
    w.u(2, 0)                       # signal_chroma_format: 4:2:0
    w.u(2, 1)                       # signal_full_range_flag
    w.u(12, 62)                     # source_min_pq
    w.u(12, 3696)                   # source_max_pq: the 4000-nit grading peak
    w.u(10, 42)                     # source_diagonal, inches
    # Extension blocks, version 1: L1 then L6.
    w.ue(2)
    w.align()
    w.ue(5)                         # ext_block_length, bytes
    w.u(8, 1)
    w.u(12, levels.min_pq)
    w.u(12, levels.max_pq)
    w.u(12, levels.avg_pq)
    w.u(4, 0)                       # 36 bits used of 40
    w.ue(8)
    w.u(8, 6)
    w.u(16, levels.max_luminance)
    w.u(16, levels.min_luminance)
    w.u(16, levels.max_cll)
    w.u(16, levels.max_fall)
    w.align()
    body = w.to_bytes()
    return (bytes([RPU_PREFIX]) + body
            + crc32_mpeg2(body).to_bytes(4, "big") + bytes([TERMINATOR]))


def nal(payload: bytes) -> bytes:
    """The RPU as a NAL unit: header, then the escaped payload."""
    return NAL_HEADER + escape(payload)


# --------------------------------------------------------------------------
# Annex B
# --------------------------------------------------------------------------

def nal_units(stream: bytes) -> list[bytes]:
    """Split an Annex B stream on its start codes; trailing zeros dropped."""
    starts = []
    i = 0
    while True:
        i = stream.find(b"\x00\x00\x01", i)
        if i < 0:
            break
        starts.append(i + 3)
        i += 3
    units = []
    for k, s in enumerate(starts):
        end = starts[k + 1] - 3 if k + 1 < len(starts) else len(stream)
        units.append(stream[s:end].rstrip(b"\x00"))
    return units


def nal_type(unit: bytes) -> int:
    return (unit[0] >> 1) & 0x3F


# VCL types are 0-31; a slice whose first_slice_segment_in_pic_flag is set
# (the top bit of the byte after the header) starts a new picture.
def _first_slice(unit: bytes) -> bool:
    return nal_type(unit) < 32 and len(unit) > 2 and bool(unit[2] & 0x80)


def access_units(units: list[bytes]) -> list[list[bytes]]:
    """Group NAL units into access units.

    A new one starts at an AUD (35), or at the first of VPS/SPS/PPS/prefix
    SEI (32-34, 39) or the first slice of a picture *after* a slice has been
    seen — the rule in H.265 7.4.2.4.4, reduced to what an encoder emits.
    """
    aus: list[list[bytes]] = []
    current: list[bytes] = []
    seen_vcl = False
    for u in units:
        t = nal_type(u)
        starts = t == 35 or (seen_vcl and (t in (32, 33, 34, 39)
                                           or _first_slice(u)))
        if starts and current:
            aus.append(current)
            current, seen_vcl = [], False
        current.append(u)
        if t < 32:
            seen_vcl = True
    if current:
        aus.append(current)
    return aus


def splice(stream: bytes, rpu_for_frame) -> tuple[bytes, int]:
    """Append an RPU NAL to every access unit; return the stream and count.

    `rpu_for_frame(i)` gives the payload for the i-th access unit in decode
    order. The RPU goes last, after every slice, because that is the only
    place ffmpeg's HEVC decoder (and the Dolby spec) looks.
    """
    out = bytearray()
    aus = access_units(nal_units(stream))
    for i, au in enumerate(aus):
        for u in au:
            out += b"\x00\x00\x00\x01" + u
        out += b"\x00\x00\x00\x01" + nal(rpu_for_frame(i))
    return bytes(out), len(aus)

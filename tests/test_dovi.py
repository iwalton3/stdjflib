"""The Dolby Vision RPU writer, against a parser written here.

Same discipline as the VobSub tests: a wrong bit produces an RPU that ffmpeg
either rejects quietly ("Error parsing DOVI NAL unit", logged as a warning and
otherwise ignored) or parses into nonsense, and the file still plays. So the
writer is read back by an independent reader that follows ffmpeg's
`dovi_rpudec.c` field by field, rather than by asserting on bytes or calling
back into `dovi.py`.
"""

import unittest

from stdjflib import dovi, generate, recipes


class Reader:
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def bit(self) -> int:
        byte = self.data[self.pos >> 3]
        b = (byte >> (7 - (self.pos & 7))) & 1
        self.pos += 1
        return b

    def u(self, n: int) -> int:
        v = 0
        for _ in range(n):
            v = (v << 1) | self.bit()
        return v

    def s(self, n: int) -> int:
        v = self.u(n)
        return v - (1 << n) if v >> (n - 1) else v

    def ue(self) -> int:
        zeros = 0
        while self.bit() == 0:
            zeros += 1
        return (1 << zeros) - 1 + self.u(zeros)

    def se(self) -> int:
        k = self.ue()
        return (k + 1) // 2 if k & 1 else -(k // 2)

    def align(self) -> None:
        while self.pos & 7:
            if self.bit():
                raise AssertionError("alignment bit set")


def crc_bitwise(data: bytes) -> int:
    """CRC-32/MPEG-2 one bit at a time; the writer uses a table."""
    crc = 0xFFFFFFFF
    for byte in data:
        for i in range(8):
            top = (crc >> 31) ^ ((byte >> (7 - i)) & 1)
            crc = (crc << 1) & 0xFFFFFFFF
            if top:
                crc ^= 0x04C11DB7
    return crc


def unescape(data: bytes) -> bytes:
    out = bytearray()
    zeros = 0
    i = 0
    while i < len(data):
        b = data[i]
        if zeros >= 2 and b == 3:
            zeros = 0
            i += 1
            continue
        out.append(b)
        zeros = zeros + 1 if b == 0 else 0
        i += 1
    return bytes(out)


def parse_rpu(payload: bytes) -> dict:
    """Read one RPU payload (prefix to terminator) the way ffmpeg does."""
    assert payload[0] == 0x19, "NAL prefix"
    assert payload[-1] == 0x80, "terminator"
    body, crc = payload[1:-5], payload[-5:-1]
    r = Reader(body)
    f: dict = {}
    f["rpu_type"] = r.u(6)
    f["rpu_format"] = r.u(11)
    f["vdr_rpu_profile"] = r.u(4)
    f["vdr_rpu_level"] = r.u(4)
    f["vdr_seq_info_present"] = r.u(1)
    f["chroma_resampling_explicit_filter_flag"] = r.u(1)
    f["coef_data_type"] = r.u(2)
    f["coef_log2_denom"] = r.ue()
    f["vdr_rpu_normalized_idc"] = r.u(2)
    f["bl_video_full_range_flag"] = r.u(1)
    f["bl_bit_depth"] = r.ue() + 8
    el = r.ue()
    f["ext_mapping_idc"] = el >> 8
    f["el_bit_depth"] = (el & 0xFF) + 8
    f["vdr_bit_depth"] = r.ue() + 8
    f["spatial_resampling_filter_flag"] = r.u(1)
    f["dm_compression"] = r.u(3)
    f["el_spatial_resampling_filter_flag"] = r.u(1)
    f["disable_residual_flag"] = r.u(1)
    f["vdr_dm_metadata_present"] = r.u(1)
    f["use_prev_vdr_rpu"] = r.u(1)
    f["vdr_rpu_id"] = r.ue()
    f["mapping_color_space"] = r.ue()
    f["mapping_chroma_format_idc"] = r.ue()
    depth = f["bl_bit_depth"]
    pivots = []
    for _ in range(3):
        n = r.ue() + 2
        acc, ps = 0, []
        for _ in range(n):
            acc += r.u(depth)
            ps.append(acc)
        pivots.append(ps)
    f["pivots"] = pivots
    # disable_residual_flag set: no NLQ fields here.
    assert f["disable_residual_flag"] == 1
    f["num_x_partitions"] = r.ue() + 1
    f["num_y_partitions"] = r.ue() + 1
    denom = f["coef_log2_denom"]
    curves = []
    for c in range(3):
        pieces = []
        for _ in range(len(pivots[c]) - 1):
            idc = r.ue()
            order = r.ue() + 1
            interp = r.u(1) if order == 1 else 0
            coefs = []
            for _ in range(order + 1):
                ipart = r.se()
                coefs.append((ipart << denom) | r.u(denom))
            pieces.append((idc, order, interp, coefs))
        curves.append(pieces)
    f["curves"] = curves
    f["affected_dm_id"] = r.ue()
    f["current_dm_id"] = r.ue()
    f["scene_refresh_flag"] = r.ue()
    f["ycc_to_rgb"] = tuple(r.s(16) for _ in range(9))
    f["ycc_to_rgb_offset"] = tuple(r.u(32) for _ in range(3))
    f["rgb_to_lms"] = tuple(r.s(16) for _ in range(9))
    f["signal_eotf"] = r.u(16)
    f["signal_eotf_params"] = (r.u(16), r.u(16), r.u(32))
    f["signal_bit_depth"] = r.u(5)
    f["signal_color_space"] = r.u(2)
    f["signal_chroma_format"] = r.u(2)
    f["signal_full_range_flag"] = r.u(2)
    f["source_min_pq"] = r.u(12)
    f["source_max_pq"] = r.u(12)
    f["source_diagonal"] = r.u(10)
    n_ext = r.ue()
    r.align()
    ext = {}
    for _ in range(n_ext):
        length = r.ue()
        level = r.u(8)
        start = r.pos
        if level == 1:
            ext[1] = dict(min_pq=r.u(12), max_pq=r.u(12), avg_pq=r.u(12))
        elif level == 6:
            ext[6] = dict(max_luminance=r.u(16), min_luminance=r.u(16),
                          max_cll=r.u(16), max_fall=r.u(16))
        used = r.pos - start
        assert used <= length * 8, f"L{level} overran its {length} bytes"
        if r.u(length * 8 - used):
            raise AssertionError(f"L{level} padding not zero")
    f["ext"] = ext
    r.align()
    assert r.pos == len(body) * 8, "trailing bits before the CRC"
    f["crc"] = int.from_bytes(crc, "big")
    f["crc_ok"] = crc_bitwise(body) == f["crc"]
    return f


class TestBits(unittest.TestCase):
    def test_exp_golomb_boundaries(self):
        for value, bits in ((0, "1"), (1, "010"), (2, "011"), (3, "00100"),
                            (6, "00111"), (7, "0001000")):
            w = dovi.BitWriter()
            w.ue(value)
            self.assertEqual("".join(map(str, w.bits)), bits, value)

    def test_signed_exp_golomb_round_trips(self):
        for value in (-300, -2, -1, 0, 1, 2, 300):
            w = dovi.BitWriter()
            w.se(value)
            w.align()
            self.assertEqual(Reader(w.to_bytes()).se(), value)

    def test_fixed_widths_refuse_overflow(self):
        w = dovi.BitWriter()
        with self.assertRaises(ValueError):
            w.u(12, 4096)
        with self.assertRaises(ValueError):
            w.s(16, 32768)

    def test_crc_is_mpeg2_not_zlib(self):
        # The standard check value of CRC-32/MPEG-2.
        self.assertEqual(dovi.crc32_mpeg2(b"123456789"), 0x0376E6E7)
        self.assertEqual(crc_bitwise(b"123456789"), 0x0376E6E7)
        # And the property ffmpeg's crccheck relies on: CRC over data plus its
        # own big-endian CRC is zero.
        data = b"\x01\x02\x00\x00\x03dolby"
        whole = data + dovi.crc32_mpeg2(data).to_bytes(4, "big")
        self.assertEqual(crc_bitwise(whole), 0)

    def test_escape(self):
        cases = [b"\x00\x00\x00", b"\x00\x00\x01", b"\x00\x00\x02\x00\x00\x03",
                 b"\x00\x00\x04", bytes(9), b"\x00\x00\x03\x00"]
        for raw in cases:
            with self.subTest(raw=raw):
                esc = dovi.escape(raw)
                self.assertEqual(unescape(esc), raw)
                for i in range(len(esc) - 2):
                    self.assertFalse(esc[i] == 0 and esc[i + 1] == 0
                                     and esc[i + 2] <= 2,
                                     f"start-code emulation at {i}: {esc.hex()}")
        self.assertEqual(dovi.escape(b"\x00\x00\x04"), b"\x00\x00\x04")


class TestRpu(unittest.TestCase):
    def parsed(self, name="8.1", **kw):
        return parse_rpu(dovi.rpu(dovi.PROFILES[name], **kw))

    def test_header_is_a_profile_8_single_layer(self):
        f = self.parsed("8.1")
        self.assertEqual((f["rpu_type"], f["rpu_format"]), (2, 18))
        self.assertEqual(f["rpu_format"] & 0x700, 0)
        self.assertEqual(f["vdr_rpu_profile"], 1)
        self.assertEqual(f["bl_video_full_range_flag"], 0)
        self.assertEqual((f["bl_bit_depth"], f["el_bit_depth"],
                          f["vdr_bit_depth"]), (10, 10, 12))
        self.assertEqual(f["ext_mapping_idc"], 0)
        self.assertEqual(f["disable_residual_flag"], 1)
        self.assertEqual(f["dm_compression"], 0)
        self.assertEqual(f["use_prev_vdr_rpu"], 0)
        self.assertEqual(f["vdr_seq_info_present"], 1)
        self.assertEqual(f["vdr_dm_metadata_present"], 1)
        self.assertTrue(13 <= f["coef_log2_denom"] <= 32)

    def test_profiles_differ_where_ffmpeg_looks(self):
        # ff_dovi_guess_profile_hevc: vdr_rpu_profile 0 + full range -> 5;
        # vdr_rpu_profile 1 with no EL resampling -> 8.
        for name, prof in dovi.PROFILES.items():
            with self.subTest(name):
                f = self.parsed(name)
                if prof.dv_profile == 5:
                    self.assertEqual((f["vdr_rpu_profile"],
                                      f["bl_video_full_range_flag"]), (0, 1))
                else:
                    self.assertEqual(f["vdr_rpu_profile"], 1)
                    self.assertEqual(f["el_spatial_resampling_filter_flag"], 0)

    def test_reshaping_is_the_identity(self):
        f = self.parsed()
        one = 1 << f["coef_log2_denom"]
        for c in range(3):
            self.assertEqual(f["pivots"][c], [0, 1023])
            self.assertEqual(f["curves"][c], [(0, 1, 0, [0, one])])
        self.assertEqual((f["num_x_partitions"], f["num_y_partitions"]), (1, 1))

    def test_static_block(self):
        f = self.parsed()
        self.assertEqual(f["affected_dm_id"], f["current_dm_id"])
        self.assertEqual(f["ycc_to_rgb"], dovi.YCC_TO_RGB)
        self.assertEqual(f["rgb_to_lms"], dovi.RGB_TO_LMS)
        self.assertEqual(f["ycc_to_rgb_offset"], dovi.YCC_TO_RGB_OFFSET)
        self.assertTrue(8 <= f["signal_bit_depth"] <= 16)

    def test_extension_blocks(self):
        levels = dovi.Levels(min_pq=7, avg_pq=1000, max_pq=3000,
                             max_cll=900, max_fall=300)
        f = self.parsed(levels=levels)
        self.assertEqual(f["ext"][1],
                         dict(min_pq=7, max_pq=3000, avg_pq=1000))
        self.assertEqual(f["ext"][6]["max_cll"], 900)
        self.assertEqual(f["ext"][6]["max_fall"], 300)
        self.assertEqual(set(f["ext"]), {1, 6})

    def test_crc(self):
        self.assertTrue(self.parsed()["crc_ok"])

    def test_nal_wraps_and_escapes(self):
        payload = dovi.rpu(dovi.PROFILES["8.1"])
        unit = dovi.nal(payload)
        self.assertEqual((unit[0] >> 1) & 0x3F, 62)
        self.assertEqual(unit[0] & 0x80, 0)          # forbidden_zero_bit
        self.assertEqual(unit[1] & 0x07, 1)          # temporal id plus one
        self.assertEqual(unit[1] >> 3, 0)            # layer 0
        self.assertEqual(unescape(unit[2:]), payload)


def _slice(first: bool, kind: int = 1) -> bytes:
    return bytes([kind << 1, 1, 0x80 if first else 0x00, 0xAB])


class TestSplice(unittest.TestCase):
    def stream(self) -> bytes:
        units = [bytes([32 << 1, 1, 9]), bytes([33 << 1, 1, 9]),
                 bytes([34 << 1, 1, 9]), bytes([39 << 1, 1, 9]),
                 _slice(True, 19), _slice(False, 19),     # picture 1, 2 slices
                 _slice(True), _slice(False),             # picture 2
                 bytes([34 << 1, 1, 9]), _slice(True)]    # PPS starts picture 3
        return b"".join(b"\x00\x00\x00\x01" + u for u in units)

    def test_one_rpu_last_in_every_access_unit(self):
        out, count = dovi.splice(self.stream(), lambda i: bytes([0x19, i, 0x80]))
        self.assertEqual(count, 3)
        units = [u for u in out.split(b"\x00\x00\x00\x01") if u]
        types = [(u[0] >> 1) & 0x3F for u in units]
        self.assertEqual(types, [32, 33, 34, 39, 19, 19, 62,
                                 1, 1, 62, 34, 1, 62])
        rpus = [u for u in units if (u[0] >> 1) & 0x3F == 62]
        self.assertEqual([r[3] for r in rpus], [0, 1, 2])

    def test_three_byte_start_codes_and_trailing_zeros(self):
        stream = (b"\x00\x00\x01" + _slice(True) + b"\x00\x00"
                  + b"\x00\x00\x01" + _slice(True))
        units = dovi.nal_units(stream)
        self.assertEqual(units, [_slice(True), _slice(True)])

    def test_access_unit_delimiter_starts_one(self):
        aud = bytes([35 << 1, 1, 0x50])
        units = [aud, _slice(True), aud, _slice(True)]
        self.assertEqual(len(dovi.access_units(units)), 2)


class TestRecipes(unittest.TestCase):
    # GetVideoColorRange in MediaBrowser.Model/Entities/MediaStream.cs,
    # restated rather than imported: (dv_profile, compat id) -> range type.
    JELLYFIN = {(5, 0): "DOVI", (8, 1): "DOVIWithHDR10",
                (8, 2): "DOVIWithSDR", (8, 4): "DOVIWithHLG"}

    def dolby(self):
        return [r for r in recipes.all_recipes() if r.video and r.video.dovi]

    def test_there_are_dolby_vision_recipes(self):
        names = {r.video.dovi for r in self.dolby()}
        self.assertEqual(names, set(dovi.PROFILES))
        self.assertIn("minimal", {r.tier for r in self.dolby()})

    def test_every_recipe_is_10_bit_hevc_with_no_hdr_field(self):
        for r in self.dolby():
            with self.subTest(r.key):
                self.assertEqual(r.video.encoder, "libx265")
                # ffmpeg's configure insists on yuv420p10 for profiles 5 and 8.
                self.assertEqual(r.video.pix_fmt, "yuv420p10le")
                self.assertIsNone(r.video.hdr)
                self.assertIn(r.container, ("mkv", "mp4"))

    def test_range_types_match_the_server(self):
        for name, prof in dovi.PROFILES.items():
            with self.subTest(name):
                self.assertEqual(recipes.DOVI_RANGE_TYPES[name],
                                 self.JELLYFIN[(prof.dv_profile, prof.compat_id)])

    def test_profile_8_tags_are_what_jellyfin_requires(self):
        # Otherwise GetVideoColorRange returns DOVIInvalid.
        want = {1: "smpte2084", 4: "arib-std-b67"}
        for prof in dovi.PROFILES.values():
            if prof.dv_profile == 8:
                prim, trc, matrix = prof.color
                self.assertEqual((prim, matrix), ("bt2020", "bt2020nc"))
                self.assertEqual(trc, want[prof.compat_id])
            else:
                self.assertIsNone(prof.color)

    def test_base_layer_args(self):
        for r in self.dolby():
            with self.subTest(r.key):
                args = generate._dovi_args(r.video)
                params = args[args.index("-x265-params") + 1]
                self.assertIn("bframes=0", params)
                prof = dovi.PROFILES[r.video.dovi]
                if prof.color:
                    self.assertEqual(args[args.index("-color_trc") + 1],
                                     prof.color[1])
                else:
                    self.assertNotIn("-color_trc", args)
                    self.assertIn("range=full", params)

    def test_remux_command(self):
        for r in self.dolby():
            with self.subTest(r.key):
                argv = generate.dovi_remux_command(r, "v.hevc", "b.mkv", "o")
                self.assertIn("dovi_rpu=compression=none", argv)
                self.assertEqual(argv[argv.index("-strict") + 1], "unofficial")
                self.assertEqual(argv[argv.index("-r") + 1], r.video.fps)
                if r.container == "mp4":
                    self.assertEqual(argv[argv.index("-tag:v") + 1], "hvc1")
                self.assertEqual(argv[-1], "o")

    def test_record_lookup(self):
        probe = {"streams": [
            {"codec_type": "audio"},
            {"codec_type": "video", "side_data_list": [
                {"side_data_type": "Mastering display metadata"},
                {"side_data_type": "DOVI configuration record",
                 "dv_profile": 8}]}]}
        self.assertEqual(generate.dovi_record(probe)["dv_profile"], 8)
        self.assertIsNone(generate.dovi_record({"streams": []}))


if __name__ == "__main__":
    unittest.main()

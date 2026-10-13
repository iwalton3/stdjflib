"""Subtitle text generation, and the VobSub and PGS binary formats.

The VobSub and PGS tests matter more than they look: both formats are written
by hand here, and a wrong byte produces a file that still parses and renders
garbage. The round trips through a decoder written in the test are the ones
that would catch that.
"""

import unittest

from stdjflib import pgs, subs, vobsub


class TestCues(unittest.TestCase):
    def test_cues_are_ordered_and_within_the_clip(self):
        for duration in (10, 20, 30, 120):
            got = subs.cues(duration, "latin", "eng", "EN")
            with self.subTest(duration=duration):
                self.assertTrue(got)
                for start, end, _text in got:
                    self.assertLess(start, end)
                    self.assertLessEqual(end, duration + 0.01)
                for (s1, e1, _), (s2, _, _) in zip(got, got[1:]):
                    self.assertLessEqual(e1, s2 + 0.01,
                                         "cues must not overlap")

    def test_forced_track_is_shorter_than_the_full_one(self):
        """That asymmetry is what makes the forced flag observable."""
        full = subs.cues(30, "latin", "eng", "EN")
        forced = subs.cues(30, "latin", "eng", "EN", forced=True)
        self.assertLess(len(forced), len(full))
        self.assertIn("FORCED", forced[0][2])

    def test_scripts_are_actually_different(self):
        seen = {}
        for lang, script in (("eng", "latin"), ("rus", "cyrillic"),
                             ("jpn", "cjk"), ("heb", "rtl"), ("ara", "arabic")):
            text = subs.srt(20, script, lang, lang)
            self.assertNotIn(text, seen.values(),
                             f"{lang} produced the same text as another script")
            seen[lang] = text

    def test_hebrew_and_arabic_differ(self):
        """Both map to 'rtl' in the recipes; they must not collapse to one."""
        self.assertNotEqual(subs.sample_lines("rtl", "heb"),
                            subs.sample_lines("rtl", "ara"))


class TestFormats(unittest.TestCase):
    def test_srt_shape(self):
        text = subs.srt(20, "latin", "eng", "EN")
        self.assertTrue(text.startswith("1\n"))
        self.assertIn(" --> ", text)
        self.assertIn(",", text.split(" --> ")[0][-8:])  # comma, not dot

    def test_vtt_shape(self):
        text = subs.vtt(20, "latin", "eng", "EN")
        self.assertTrue(text.startswith("WEBVTT"))
        # WebVTT uses a dot for the fractional part, SubRip a comma.
        stamp = text.split(" --> ")[0].splitlines()[-1]
        self.assertIn(".", stamp)
        self.assertNotIn(",", stamp)

    def test_ass_has_styles_and_events(self):
        text = subs.ass(30, "latin", "eng", "EN")
        self.assertIn("[V4+ Styles]", text)
        self.assertIn("[Events]", text)
        self.assertIn("Dialogue:", text)
        # The three things plain-text rendering loses.
        self.assertIn("\\pos(", text)
        self.assertIn("\\k", text)
        self.assertIn("Style: Sign", text)

    def test_bitmap_codecs_fall_back_to_subrip_text(self):
        for codec in ("dvdsub", "dvbsub", "xsub"):
            text, ext = subs.render(codec, 20, "latin", "eng", "EN")
            self.assertEqual(ext, "srt")
            self.assertIn(" --> ", text)


class TestVobsubRLE(unittest.TestCase):
    def _decode(self, data: bytes, width: int, rows: int) -> list[list[int]]:
        """A reference decoder, so the encoder is checked against something."""
        nibbles = []
        for byte in data:
            nibbles += [byte >> 4, byte & 0xF]
        out, i = [], 0
        for _ in range(rows):
            line, x = [], 0
            while x < width and i < len(nibbles):
                value, taken = 0, 0
                while taken < 4:
                    value = (value << 4) | nibbles[i]
                    i += 1
                    taken += 1
                    if value >= 0x4 << (0 if taken == 1 else 0) and taken == 1 \
                            and value >= 0x4:
                        break
                    if taken == 2 and value >= 0x10:
                        break
                    if taken == 3 and value >= 0x40:
                        break
                count, color = value >> 2, value & 0x3
                if count == 0:
                    count = width - x
                count = min(count, width - x)
                line += [color] * count
                x += count
            if i % 2:
                i += 1  # rows are padded to a byte
            out.append(line)
        return out

    def test_emit_widths(self):
        """Run length picks the encoding width; the boundaries are the bugs."""
        cases = [(1, 1), (3, 1), (4, 2), (15, 2), (16, 3), (63, 3), (64, 4),
                 (255, 4)]
        for count, expected in cases:
            nibbles = []
            vobsub._emit(nibbles, count, 1)
            with self.subTest(count=count):
                self.assertEqual(len(nibbles), expected)

    def test_roundtrip_rle(self):
        """Encode a known bitmap and decode it back to the same pixels."""
        rows = [
            [0] * 40,
            [0] * 10 + [1] * 20 + [0] * 10,
            [2] * 40,
            [0, 1, 2, 1] * 10,
            [1] * 40,
            [0] * 39 + [2],
        ]
        encoded = vobsub.encode_field(rows)
        decoded = self._decode(encoded, 40, len(rows))
        self.assertEqual(decoded, rows)

    def test_long_runs_are_split(self):
        """A run wider than 255 needs more than one code."""
        rows = [[1] * 700]
        encoded = vobsub.encode_field(rows)
        self.assertEqual(self._decode(encoded, 700, 1), rows)

    def test_each_row_ends_byte_aligned(self):
        # One pixel per row is a single nibble, so each row needs a pad nibble.
        encoded = vobsub.encode_field([[1], [1], [1]])
        self.assertEqual(len(encoded), 3)


class TestVobsubFraming(unittest.TestCase):
    def _spu(self, rows=None):
        rows = rows or [[0] * 64 for _ in range(8)]
        return vobsub.build_spu(rows, 0, 400, 3.0)

    def test_spu_header_is_self_consistent(self):
        spu = self._spu()
        total = int.from_bytes(spu[0:2], "big")
        ctrl = int.from_bytes(spu[2:4], "big")
        self.assertEqual(total, len(spu))
        self.assertLess(ctrl, total)
        # The control block must start with the palette command.
        self.assertEqual(spu[ctrl + 4], 0x03)

    def test_sectors_are_whole_and_aligned(self):
        data = vobsub._sectors(self._spu(), 90000, 0)
        self.assertEqual(len(data) % vobsub.SECTOR, 0)
        for off in range(0, len(data), vobsub.SECTOR):
            with self.subTest(off=off):
                self.assertEqual(data[off:off + 4], b"\x00\x00\x01\xba")

    def test_large_spu_spans_several_sectors(self):
        """Real text rasterises to 2-4 KB, so splitting is the normal path."""
        rows = [[(x // 2) % 4 for x in range(720)] for _ in range(48)]
        spu = vobsub.build_spu(rows, 0, 400, 3.0)
        self.assertGreater(len(spu), vobsub.SECTOR)
        data = vobsub._sectors(spu, 90000, 0)
        self.assertGreater(len(data) // vobsub.SECTOR, 1)
        # Only the first packet carries a PTS.
        self.assertEqual(data[14 + 6:14 + 9], b"\x81\x80\x05")
        second = vobsub.SECTOR
        self.assertEqual(data[second + 14 + 6:second + 14 + 9], b"\x81\x00\x00")

    def test_pts_encoding(self):
        got = vobsub._pts_bytes(90000)
        self.assertEqual(got[0] & 0xF0, 0x20)      # '0010' prefix
        for i in (0, 2, 4):
            self.assertEqual(got[i] & 0x01, 0x01)  # marker bits


if __name__ == "__main__":
    unittest.main()


def _pgs_segments(data: bytes) -> list[tuple[int, int, bytes]]:
    """``(type, pts, payload)`` for each segment, read the way a demuxer does."""
    out, pos = [], 0
    while pos < len(data):
        assert data[pos:pos + 2] == b"PG", f"no magic at {pos}"
        pts = int.from_bytes(data[pos + 2:pos + 6], "big")
        kind = data[pos + 10]
        size = int.from_bytes(data[pos + 11:pos + 13], "big")
        out.append((kind, pts, data[pos + 13:pos + 13 + size]))
        pos += 13 + size
    return out


def _pgs_decode_rle(data: bytes, width: int) -> list[list[int]]:
    """A reference decoder for the PGS RLE, after ffmpeg's pgssubdec."""
    rows, line, i = [], [], 0
    while i < len(data):
        b = data[i]
        i += 1
        if b:
            line.append(b)
            continue
        flags = data[i]
        i += 1
        if flags == 0:                  # end of line
            assert len(line) == width, (len(line), width)
            rows.append(line)
            line = []
            continue
        count = flags & 0x3F
        if flags & 0x40:
            count = (count << 8) | data[i]
            i += 1
        color = 0
        if flags & 0x80:
            color = data[i]
            i += 1
        line += [color] * count
    return rows


class TestPgs(unittest.TestCase):
    ROWS = [
        [0] * 40,
        [0] * 10 + [1] * 20 + [0] * 10,
        [2] * 40,
        [0, 1, 2, 1] * 10,
        [1, 1] + [0] * 38,
        [0] * 39 + [2],
    ]

    def test_roundtrip_rle(self):
        """Every run form: single, doubled, short and long, colour 0 and not."""
        self.assertEqual(_pgs_decode_rle(pgs.encode_rle(self.ROWS), 40),
                         self.ROWS)

    def test_long_runs_take_the_14_bit_form(self):
        rows = [[0] * 300, [1] * 300, [2] * 70 + [0] * 230]
        self.assertEqual(_pgs_decode_rle(pgs.encode_rle(rows), 300), rows)

    def test_a_display_set_and_its_clear(self):
        data = pgs.display_set(self.ROWS, 0, 600, 1280, 720, 1.0, 3.0, 0)
        segs = _pgs_segments(data)
        self.assertEqual([k for k, _p, _d in segs],
                         [pgs.PCS, pgs.WDS, pgs.PDS, pgs.ODS, pgs.END,
                          pgs.PCS, pgs.WDS, pgs.END])
        self.assertEqual({p for _k, p, _d in segs[:5]}, {90000})
        self.assertEqual({p for _k, p, _d in segs[5:]}, {270000})
        # The show composes one object; the clear composes none.
        self.assertEqual(segs[0][2][10], 1)
        self.assertEqual(segs[5][2][10], 0)

    def test_object_length_counts_its_dimensions(self):
        """The 24-bit length covers width and height as well as the RLE."""
        data = pgs.display_set(self.ROWS, 0, 600, 1280, 720, 1.0, 3.0, 0)
        ods = [d for k, _p, d in _pgs_segments(data) if k == pgs.ODS][0]
        self.assertEqual(ods[3], 0xC0)          # first and last fragment
        length = int.from_bytes(ods[4:7], "big")
        self.assertEqual(length, len(ods) - 7)
        w, h = int.from_bytes(ods[7:9], "big"), int.from_bytes(ods[9:11], "big")
        self.assertEqual((w, h), (40, len(self.ROWS)))
        self.assertEqual(_pgs_decode_rle(ods[11:], w), self.ROWS)

    def test_a_large_object_is_split_and_reassembles(self):
        """Past 64 KiB the object spans several ODS segments."""
        rows = [[1, 2] * 600 for _ in range(120)]   # alternating: no runs
        data = pgs.display_set(rows, 0, 0, 1200, 720, 0.0, 1.0, 0)
        frags = [d for k, _p, d in _pgs_segments(data) if k == pgs.ODS]
        self.assertGreater(len(frags), 1)
        self.assertEqual(frags[0][3], 0x80)
        self.assertEqual(frags[-1][3], 0x40)
        body = frags[0][7:] + b"".join(f[4:] for f in frags[1:])
        self.assertEqual(int.from_bytes(frags[0][4:7], "big"), len(body))
        self.assertEqual(_pgs_decode_rle(body[4:], 1200), rows)

    def test_the_stream_starts_at_zero(self):
        """ffmpeg rebases a muxed .sup by its first timestamp, so a file
        whose first segment is the first cue moved every cue early by that
        much -- in the embedded and .mks fixtures, not the sidecar."""
        import os
        import tempfile
        from unittest import mock

        fd, path = tempfile.mkstemp(suffix=".sup")
        os.close(fd)
        try:
            with mock.patch.object(pgs.vobsub, "rasterise",
                                   return_value=self.ROWS):
                pgs.write([(1.0, 3.0, "a"), (5.0, 7.0, "b")], path, 1280, 720,
                          "unused.ttf")
            with open(path, "rb") as fh:
                segs = _pgs_segments(fh.read())
        finally:
            os.unlink(path)
        self.assertEqual(segs[0][:2], (pgs.PCS, 0))
        self.assertEqual(segs[0][2][10], 0)         # composes nothing
        shows = [p for k, p, d in segs if k == pgs.PCS and d[10] == 1]
        self.assertEqual(shows, [90000, 450000])

    def test_background_is_transparent(self):
        """An opaque index 0 paints a bar across the whole object rectangle."""
        data = pgs.display_set(self.ROWS, 0, 600, 1280, 720, 1.0, 3.0, 0)
        pds = [d for k, _p, d in _pgs_segments(data) if k == pgs.PDS][0]
        entries = {pds[i]: pds[i + 1:i + 5] for i in range(2, len(pds), 5)}
        self.assertEqual(entries[0][3], 0)
        self.assertEqual(entries[1][3], 255)

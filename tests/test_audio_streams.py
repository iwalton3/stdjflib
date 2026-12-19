"""Channel layouts, sample rates and bit depths.

Everything here is restated rather than read back out of the module under
test: which layouts an encoder writes as themselves was measured with ffmpeg
9.1, and what Jellyfin makes of a probe is read out of
`ProbeResultNormalizer` and was measured against master `4ed6ac128a`
(docs/COVERAGE_GAPS.md §28-§30). A table that drifted would otherwise pass a test
that inherited it. No ffmpeg needed.
"""

import os
import tempfile
import unittest

from stdjflib import generate, recipes, verify
from stdjflib.recipes import Audio, Recipe


def parse_channel_layout(value):
    """`ProbeResultNormalizer.ParseChannelLayout`, restated: everything
    before the first `(`, or null for an empty string."""
    if not value:
        return None
    return value.split("(", 1)[0]


class TestLayouts(unittest.TestCase):
    def test_the_layouts_that_share_a_count_name_different_speakers(self):
        # From `ffmpeg -layouts`. These are the pairs the whole change exists
        # for: a channel count alone cannot tell them apart.
        self.assertEqual(recipes.LAYOUTS["5.1"],
                         ("FL", "FR", "FC", "LFE", "BL", "BR"))
        self.assertEqual(recipes.LAYOUTS["5.1(side)"],
                         ("FL", "FR", "FC", "LFE", "SL", "SR"))
        self.assertEqual(recipes.LAYOUTS["hexagonal"],
                         ("FL", "FR", "FC", "BL", "BR", "BC"))
        self.assertEqual(recipes.LAYOUTS["quad"], ("FL", "FR", "BL", "BR"))
        self.assertEqual(recipes.LAYOUTS["4.0"], ("FL", "FR", "FC", "BC"))
        self.assertEqual(recipes.LAYOUTS["7.1(wide)"],
                         ("FL", "FR", "FC", "LFE", "BL", "BR", "FLC", "FRC"))

    def test_no_layout_names_a_speaker_twice(self):
        for name, speakers in recipes.LAYOUTS.items():
            self.assertEqual(len(set(speakers)), len(speakers), name)

    def test_channels_come_from_the_layout(self):
        self.assertEqual(Audio(layout="hexagonal").channels, 6)
        self.assertEqual(Audio(layout="2.1").channels, 3)
        self.assertEqual(Audio(encoder="flac", layout="7.1(wide)").channels, 8)
        self.assertEqual(Audio().layout, "stereo")

    def test_a_bare_count_resolves_to_what_the_encoder_writes(self):
        """`-ac 6` meant ffmpeg's default six-channel layout, and AC-3, DTS
        and TrueHD write that as 5.1(side). A count alone has to land on
        the same thing, or a track built the old way would fail its check."""
        self.assertEqual(Audio(encoder="aac", channels=6).layout, "5.1")
        self.assertEqual(Audio(encoder="flac", channels=6).layout, "5.1")
        for encoder in ("ac3", "eac3", "dca", "truehd"):
            self.assertEqual(Audio(encoder=encoder, channels=6).layout,
                             "5.1(side)", encoder)
        self.assertEqual(Audio(encoder="aac", channels=1).layout, "mono")
        self.assertEqual(Audio(encoder="aac", channels=8).layout, "7.1")

    def test_a_count_that_contradicts_the_layout_is_refused(self):
        with self.assertRaises(ValueError):
            Audio(layout="5.1", channels=8)
        with self.assertRaises(ValueError):
            Audio(layout="5.1(rear)")


class TestEncoderLayouts(unittest.TestCase):
    """Facts measured with ffmpeg 9.1 -- encode with `-ch_layout`, probe the
    file -- restated one at a time."""

    def allowed(self, encoder):
        return set(generate.ENCODER_LAYOUTS[encoder])

    def test_dolby_has_no_back_surrounds_and_stops_at_six(self):
        for encoder in ("ac3", "eac3"):
            allowed = self.allowed(encoder)
            # Accepted by the encoder, read back as (side): not themselves.
            for layout in ("5.1", "5.0", "quad"):
                self.assertNotIn(layout, allowed, encoder)
            self.assertIn("5.1(side)", allowed)
            self.assertTrue(all(len(recipes.LAYOUTS[x]) <= 6 for x in allowed))

    def test_truehd_and_dts_take_only_the_side_spellings(self):
        for encoder in ("truehd", "dca"):
            self.assertIn("5.1(side)", self.allowed(encoder))
            self.assertNotIn("5.1", self.allowed(encoder))
            self.assertNotIn("7.1", self.allowed(encoder))

    def test_aac_folds_side_into_back(self):
        allowed = self.allowed("aac")
        for layout in ("5.1(side)", "5.0(side)", "quad(side)", "6.0", "6.1",
                       "7.1(wide-side)"):
            self.assertNotIn(layout, allowed)
        # Round-trip on ffmpeg 9.1, "unknown" from jellyfin-ffmpeg 7.1.1's
        # encoder: not a fixture that means one thing.
        for layout in ("hexagonal", "6.1(back)", "7.0", "7.1(wide)"):
            self.assertNotIn(layout, allowed)
        for layout in ("5.1", "quad", "7.1"):
            self.assertIn(layout, allowed)

    def test_opus_has_one_layout_per_count(self):
        allowed = self.allowed("libopus")
        counts = [len(recipes.LAYOUTS[x]) for x in allowed]
        self.assertEqual(len(counts), len(set(counts)))
        self.assertNotIn("2.1", allowed)

    def test_flac_carries_both_five_one_spellings(self):
        self.assertTrue({"5.1", "5.1(side)", "7.1(wide)", "6.0"}
                        <= self.allowed("flac"))

    def test_every_table_entry_is_a_known_layout(self):
        for encoder, layouts in generate.ENCODER_LAYOUTS.items():
            for layout in layouts:
                self.assertIn(layout, recipes.LAYOUTS, encoder)


class TestChannelLimit(unittest.TestCase):
    def rec(self, audio):
        return Recipe(key="t", title="t", group="t", notes="t", audios=(audio,))

    def test_an_unwritable_layout_names_itself(self):
        why = generate.channel_limit(self.rec(Audio(encoder="ac3",
                                                    layout="7.1")))
        self.assertIn("7.1", why)
        self.assertIn("ac3", why)

    def test_opus_cannot_claim_a_low_rate(self):
        """libopus accepts 8 kHz and the file probes as 48 kHz anyway."""
        self.assertIsNotNone(generate.channel_limit(
            self.rec(Audio(encoder="libopus", rate=8000))))
        self.assertIsNone(generate.channel_limit(
            self.rec(Audio(encoder="libopus", rate=48000))))

    def test_dolby_rates(self):
        self.assertIsNone(generate.channel_limit(
            self.rec(Audio(encoder="ac3", rate=32000))))
        self.assertIsNotNone(generate.channel_limit(
            self.rec(Audio(encoder="ac3", rate=96000))))

    def test_a_sample_format_the_encoder_lacks(self):
        self.assertIsNotNone(generate.channel_limit(
            self.rec(Audio(encoder="flac", sample_fmt="s16p"))))
        self.assertIsNotNone(generate.channel_limit(
            self.rec(Audio(encoder="aac", sample_fmt="s16"))))
        self.assertIsNone(generate.channel_limit(
            self.rec(Audio(encoder="flac", sample_fmt="s16"))))


class TestTones(unittest.TestCase):
    def test_the_old_per_count_tables_are_what_the_rule_gives(self):
        # The pitches every file in the library was built with before
        # layouts existed. Changing them would re-encode all of it.
        self.assertEqual(generate.channel_tones("mono"), [440])
        self.assertEqual(generate.channel_tones("stereo"), [440, 554])
        self.assertEqual(generate.channel_tones("5.1"),
                         [440, 554, 659, 110, 784, 880])
        self.assertEqual(generate.channel_tones("7.1"),
                         [440, 554, 659, 110, 784, 880, 988, 1047])

    def test_every_channel_of_every_layout_is_its_own_note(self):
        for layout in recipes.LAYOUTS:
            tones = generate.channel_tones(layout)
            self.assertEqual(len(tones), len(recipes.LAYOUTS[layout]))
            self.assertEqual(len(set(tones)), len(tones), layout)

    def test_the_source_is_generated_in_the_track_layout(self):
        spec, layout = generate._audio_source(
            Audio(encoder="flac", layout="5.1(side)"), 10)
        self.assertEqual(layout, "5.1(side)")
        self.assertIn(":c=5.1(side):", spec)
        self.assertEqual(spec.split("exprs=")[1].split(":c=")[0].count("|"), 5)


class TestCommand(unittest.TestCase):
    def test_layout_rate_and_format_reach_the_encoder(self):
        rec = {r.key: r for r in recipes.all_recipes()}["bd-flac-16"]
        with tempfile.TemporaryDirectory() as work:
            argv = generate.build_command(rec, os.path.join(work, "o.mkv"),
                                          work)
        self.assertIn("-ch_layout:a:0", argv)
        self.assertEqual(argv[argv.index("-sample_fmt:a:0") + 1], "s16")
        # `-ac 6` means the default six-channel layout and would remix a
        # 5.1(side) or hexagonal source into 5.1 on the way in.
        self.assertFalse(any(a.startswith("-ac") for a in argv))

    def test_every_recipe_asks_for_its_layout_by_name(self):
        by = {r.key: r for r in recipes.all_recipes()}
        rec = by["ch-flac-hexagonal"]
        with tempfile.TemporaryDirectory() as work:
            argv = generate.build_command(rec, os.path.join(work, "o.mkv"),
                                          work)
        self.assertEqual(argv[argv.index("-ch_layout:a:0") + 1], "hexagonal")
        self.assertEqual(argv[argv.index("-ar:a:0") + 1], "48000")


class TestVerify(unittest.TestCase):
    def test_where_a_layout_survives_the_container(self):
        # Measured: PCM in Matroska and WMA v2 anywhere probe with no layout.
        self.assertFalse(verify.layout_recorded("pcm_s16le", "mkv"))
        self.assertFalse(verify.layout_recorded("pcm_s24le", "mkv"))
        self.assertFalse(verify.layout_recorded("wmav2", "wmv"))
        self.assertTrue(verify.layout_recorded("pcm_s16le", "mov"))
        self.assertTrue(verify.layout_recorded("flac", "mkv"))
        self.assertTrue(verify.layout_recorded("ac3", "ts"))

    def test_bit_depth_is_read_the_way_jellyfin_reads_it(self):
        self.assertEqual(verify.probed_bit_depth(
            {"bits_per_sample": 0, "bits_per_raw_sample": "24"}), 24)
        self.assertEqual(verify.probed_bit_depth(
            {"bits_per_sample": 16}), 16)
        self.assertEqual(verify.probed_bit_depth(
            {"bits_per_sample": 32, "bits_per_raw_sample": "24"}), 32)
        self.assertIsNone(verify.probed_bit_depth({"bits_per_sample": 0}))

    def probe(self, **kw):
        base = {"channel_layout": "stereo", "sample_rate": "48000",
                "bits_per_sample": 0}
        base.update(kw)
        return base

    def test_a_matching_stream_passes(self):
        want = Audio(encoder="flac", layout="5.1(side)", rate=96000)
        got = self.probe(channel_layout="5.1(side)", sample_rate="96000",
                         bits_per_raw_sample="24")
        self.assertEqual(verify.audio_shape_issues(want, got, "mkv"), [])

    def test_the_wrong_five_one_is_caught(self):
        want = Audio(encoder="flac", layout="5.1(side)")
        got = self.probe(channel_layout="5.1", bits_per_raw_sample="24")
        self.assertEqual(len(verify.audio_shape_issues(want, got, "mkv")), 1)

    def test_rate_and_depth_are_caught(self):
        want = Audio(encoder="flac", sample_fmt="s16", rate=44100)
        got = self.probe(bits_per_raw_sample="24")
        self.assertEqual(len(verify.audio_shape_issues(want, got, "mkv")), 2)

    def test_pcm_in_matroska_expects_no_layout(self):
        want = Audio(encoder="pcm_s16le")
        ok = {"sample_rate": "48000", "bits_per_sample": 16}
        self.assertEqual(verify.audio_shape_issues(want, ok, "mkv"), [])
        # If the muxer ever starts recording it, the expectation is stale.
        self.assertTrue(verify.audio_shape_issues(
            want, dict(ok, channel_layout="stereo"), "mkv"))

    def test_lossy_audio_has_no_bit_depth(self):
        want = Audio(encoder="ac3")
        self.assertEqual(verify.audio_shape_issues(
            want, self.probe(), "mkv"), [])
        self.assertTrue(verify.audio_shape_issues(
            want, self.probe(bits_per_sample=16), "mkv"))


class TestFixtures(unittest.TestCase):
    def setUp(self):
        self.by = {r.key: r for r in recipes.all_recipes()}

    def test_the_five_one_pair_collides_in_jellyfin(self):
        """The fixture is the collision: two layouts, one ChannelLayout."""
        back = self.by["ch-flac-51-back"].audios[0]
        side = self.by["ch-flac-51-side"].audios[0]
        self.assertNotEqual(back.layout, side.layout)
        self.assertEqual(parse_channel_layout(back.layout),
                         parse_channel_layout(side.layout))
        self.assertEqual(dict(vars(back), layout=None, channels=None),
                         dict(vars(side), layout=None, channels=None))

    def test_each_stripped_layout_has_a_twin_it_collides_with(self):
        """A parenthetical layout is only a fixture if something else in the
        library arrives as the same string."""
        layouts = {a.layout for r in recipes.all_recipes() for a in r.audios}
        for layout in layouts:
            if "(" in layout:
                short = parse_channel_layout(layout)
                twins = {x for x in layouts if x != layout
                         and parse_channel_layout(x) == short}
                self.assertTrue(twins, layout)

    def test_bit_depths(self):
        # BitDepth as Jellyfin will report it, restated per fixture.
        expected = {"bd-pcm-u8": 8, "bd-pcm-s32": 32, "bd-pcm-f32": 32,
                    "bd-flac-16": 16, "bd-alac-16": 16, "a-flac-stereo": 24,
                    "a-alac": 24, "a-pcm16": 16, "a-pcm24": 24,
                    "a-truehd-51": 24, "a-aac-stereo": None}
        for key, depth in expected.items():
            self.assertEqual(self.by[key].audios[0].bit_depth, depth, key)

    def test_the_rates_the_plan_names_exist(self):
        rates = {a.rate for r in recipes.all_recipes() for a in r.audios}
        for rate in (8000, 11025, 16000, 22050, 32000, 44100, 48000, 88200,
                     96000, 192000):
            self.assertIn(rate, rates)

    def test_the_heavy_rates_stay_out_of_minimal(self):
        for r in recipes.for_tier("minimal"):
            for a in r.audios:
                self.assertLess(a.rate, 192000, r.key)

    def test_every_new_group_reaches_minimal(self):
        groups = {r.group for r in recipes.for_tier("minimal")}
        for group in ("Channel Layouts", "Sample Rates", "Bit Depths"):
            self.assertIn(group, groups)


if __name__ == "__main__":
    unittest.main()

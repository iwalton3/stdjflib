"""Video stream properties: rotation, VFR, colour, GOP, Cues, program streams.

No ffmpeg here. The rules each fixture depends on are restated a second time
— the server's VOB playlist rule, the Matroska element layout — rather than
called back into the code that writes them.
"""

import os
import tempfile
import unittest

from stdjflib import generate, recipes, verify
from stdjflib.recipes import BT601, UNTAGGED, Recipe, Video

BY_KEY = {r.key: r for r in recipes.all_recipes()}


def _argv(rec: Recipe) -> list[str]:
    with tempfile.TemporaryDirectory() as work:
        return generate.build_command(rec, "/tmp/out." + rec.container, work)


def _filter(rec: Recipe) -> str:
    with tempfile.TemporaryDirectory() as work:
        argv = generate.build_command(rec, "/tmp/out." + rec.container, work)
        with open(argv[argv.index("-filter_complex_script") + 1]) as fh:
            return fh.read()


class TestRotation(unittest.TestCase):
    def test_matrix_options_belong_to_the_video_input(self):
        argv = _argv(BY_KEY["o-rot90"])
        first_input = argv.index("-i")
        self.assertIn("-noautorotate", argv[:first_input])
        self.assertEqual(argv[argv.index("-display_rotation") + 1], "90")
        self.assertLess(argv.index("-display_rotation"), first_input)
        self.assertNotIn("-display_hflip", argv)

    def test_mirror_asks_for_a_flip(self):
        self.assertIn("-display_hflip", _argv(BY_KEY["o-mirror"]))

    def test_unrotated_files_write_no_matrix(self):
        for key in ("o-portrait", "v-h264-main"):
            with self.subTest(key):
                self.assertNotIn("-display_rotation", _argv(BY_KEY[key]))

    def test_the_picture_is_drawn_turned_back(self):
        """Upright only once the player applies the matrix."""
        undo = {"o-rot90": "transpose=clock", "o-rot270": "transpose=cclock",
                "o-rot180": "hflip,vflip", "o-mirror": "hflip"}
        for key, chain in undo.items():
            with self.subTest(key):
                self.assertIn(chain, _filter(BY_KEY[key]))

    def test_source_is_the_display_shape(self):
        graph = _argv(BY_KEY["o-rot90"])
        source = next(a for a in graph if a.startswith("testsrc2"))
        self.assertIn("size=720x1280", source)

    def test_every_rotation_is_in_both_libraries(self):
        for slug, *_rest in recipes.ROTATIONS:
            with self.subTest(slug):
                self.assertEqual(BY_KEY[f"o-{slug}"].library, "Test Media")
                self.assertEqual(BY_KEY[f"home-phone-{slug}"].library,
                                 "Home Videos")

    def test_verify_knows_every_turn_a_recipe_asks_for(self):
        for r in recipes.all_recipes():
            if r.video and (r.video.rotation or r.video.hflip):
                with self.subTest(r.key):
                    turn = (r.video.rotation % 360, r.video.hflip)
                    self.assertIn(turn, verify._DISPLAY_MATRICES)

    def test_the_mirror_and_the_half_turn_share_a_rotation(self):
        """The whole point of the mirrored fixture, stated once more."""
        self.assertEqual(verify._PROBED_ROTATION[(0, True)],
                         verify._PROBED_ROTATION[(180, False)])
        self.assertNotEqual(verify._DISPLAY_MATRICES[(0, True)],
                            verify._DISPLAY_MATRICES[(180, False)])

    def test_matrix_parses_ffprobe_text(self):
        text = ("\n00000000:            0      -65536           0\n"
                "00000001:        65536           0           0\n"
                "00000002:            0           0  1073741824\n")
        self.assertEqual(verify._matrix(text), (0, -1, 1, 0))


class TestFrameRateAndGop(unittest.TestCase):
    def test_vfr_is_never_resampled(self):
        argv = _argv(BY_KEY["f-vfr-mp4"])
        self.assertNotIn("-r", argv)
        self.assertEqual(argv[argv.index("-fps_mode") + 1], "passthrough")
        self.assertEqual(sum(a.startswith("testsrc2") for a in argv), 3)

    def test_vfr_segments_split_the_duration_evenly(self):
        for key in ("f-vfr-mp4", "f-vfr-mkv"):
            rec = BY_KEY[key]
            with self.subTest(key):
                self.assertEqual(rec.duration % len(rec.video.vfr), 0)

    def test_audio_follows_every_video_input(self):
        argv = _argv(BY_KEY["f-vfr-mp4"])
        self.assertEqual(argv[argv.index("-map") + 2:argv.index("-map") + 4],
                         ["-map", "3:a"])

    def test_long_gop_switches_scene_cuts_off(self):
        argv = _argv(BY_KEY["k-long-gop"])
        self.assertEqual(argv[argv.index("-g") + 1], "600")
        self.assertEqual(argv[argv.index("-sc_threshold") + 1], "0")
        self.assertEqual(argv.count("-g"), 1)

    def test_long_gop_has_more_than_one_gap(self):
        rec = BY_KEY["k-long-gop"]
        frames = rec.duration * int(rec.video.fps)
        self.assertGreaterEqual(frames // rec.video.gop, 2)

    def test_x265_params_are_merged_not_replaced(self):
        for key, flag in (("k-hevc-open-gop", "open-gop=1"),
                          ("k-hevc-closed-gop", "open-gop=0")):
            argv = _argv(BY_KEY[key])
            with self.subTest(key):
                self.assertEqual(argv.count("-x265-params"), 1)
                params = argv[argv.index("-x265-params") + 1]
                self.assertIn("log-level=error", params)
                self.assertIn(flag, params)

    def test_merge_helper(self):
        self.assertEqual(
            generate._merge_x265_params(["-x265-params", "a=1"], ["b=2"]),
            ["-x265-params", "a=1:b=2"])
        self.assertEqual(generate._merge_x265_params(["-preset", "x"], ["b=2"]),
                         ["-preset", "x", "-x265-params", "b=2"])

    def test_open_gop_only_on_hevc(self):
        for r in recipes.all_recipes():
            if r.video and r.video.open_gop is not None:
                self.assertEqual(r.video.encoder, "libx265", r.key)

    def test_trace_parser(self):
        line = ("[trace_headers @ 0x77148440a0] 33          chroma_format_idc"
                "                                           1 = 0")
        self.assertEqual(verify.parse_trace(line), [("chroma_format_idc", "0")])


class TestSizesAndPixels(unittest.TestCase):
    def test_odd_sizes_are_scaled_to_exactly_and_kept_square(self):
        graph = _filter(BY_KEY["z-odd-444"])
        self.assertIn("scale=1279:719,setsar=1", graph)
        source = next(a for a in _argv(BY_KEY["z-odd-444"])
                      if a.startswith("testsrc2"))
        self.assertIn("size=1280x720", source)

    def test_no_odd_size_is_asked_of_420(self):
        """libx264 refuses an odd 4:2:0 frame outright."""
        for r in recipes.all_recipes():
            v = r.video
            if v and (v.width % 2 or v.height % 2):
                with self.subTest(r.key):
                    self.assertNotIn("420", v.pix_fmt)

    def test_full_range_converts_levels(self):
        graph = _filter(BY_KEY["p-h264-fullrange"])
        self.assertIn("scale=out_range=pc", graph)
        self.assertIn("-color_range", _argv(BY_KEY["p-h264-fullrange"]))

    def test_alpha_recipes_live_in_containers_that_carry_it(self):
        for r in recipes.all_recipes():
            if r.video and r.video.pix_fmt.startswith("yuva"):
                with self.subTest(r.key):
                    self.assertIn(r.container, ("webm", "mov", "mkv"))


class TestColour(unittest.TestCase):
    def test_tags_go_through_setparams(self):
        graph = _filter(BY_KEY["h-bt601-hd"])
        self.assertIn("setparams=color_primaries=smpte170m:color_trc=smpte170m"
                      ":colorspace=smpte170m", graph)

    def test_untagged_writes_nothing(self):
        self.assertNotIn("setparams", _filter(BY_KEY["h-untagged"]))
        self.assertEqual(BY_KEY["h-untagged"].video.expected_color, UNTAGGED)

    def test_no_recipe_uses_the_options_ffmpeg_drops(self):
        """From a filtergraph, -color_primaries and -color_trc do nothing."""
        for r in recipes.all_recipes():
            if r.video:
                with self.subTest(r.key):
                    self.assertNotIn("-color_primaries", r.video.args)
                    self.assertNotIn("-color_trc", r.video.args)

    def test_hdr_values_all_have_tags(self):
        for r in recipes.all_recipes():
            if r.video and r.video.hdr:
                self.assertIn(r.video.hdr, recipes.HDR_TAGS, r.key)

    def test_bare_hdr10_asks_for_no_static_metadata(self):
        args = " ".join(generate._hdr_args(BY_KEY["h-hdr10-bare"].video))
        for absent in ("hdr10=1", "master-display", "max-cll"):
            self.assertNotIn(absent, args)
        self.assertIn("transfer=smpte2084", args)

    def test_bt601_is_on_an_hd_frame(self):
        v = BY_KEY["h-bt601-hd"].video
        self.assertEqual(v.color_tags, BT601)
        self.assertGreaterEqual(v.height, 720)


def _el(eid: int, payload: bytes) -> bytes:
    """One EBML element with an 8-byte size field."""
    width = (eid.bit_length() + 7) // 8
    return (eid.to_bytes(width, "big")
            + (len(payload) | (1 << 56)).to_bytes(8, "big") + payload)


def _small_mkv() -> bytes:
    seek_cues = _el(0x4DBB, _el(0x53AB, (0x1C53BB6B).to_bytes(4, "big"))
                    + _el(0x53AC, b"\x10"))
    seek_info = _el(0x4DBB, _el(0x53AB, (0x1549A966).to_bytes(4, "big"))
                    + _el(0x53AC, b"\x20"))
    segment = (_el(0x114D9B74, seek_info + seek_cues)
               + _el(0x1549A966, b"\x00" * 6)
               + _el(0x1F43B675, b"\x01" * 40)
               + _el(0x1C53BB6B, b"\x02" * 30))
    return _el(0x1A45DFA3, b"\x42\x86\x81\x01") + _el(0x18538067, segment)


class TestCues(unittest.TestCase):
    def test_strip_voids_the_cues_and_keeps_every_offset(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "x.mkv")
            original = _small_mkv()
            with open(path, "wb") as fh:
                fh.write(original)
            self.assertIn(0x1C53BB6B, verify.mkv_segment_children(path))
            self.assertTrue(generate.strip_cues(path))
            with open(path, "rb") as fh:
                stripped = fh.read()
            self.assertEqual(len(stripped), len(original))
            ids = verify.mkv_segment_children(path)
            self.assertNotIn(0x1C53BB6B, ids)
            self.assertEqual(ids, [0x114D9B74, 0x1549A966, 0x1F43B675, 0xEC])
            # The SeekHead entry naming the Cues is voided too (a Void's
            # payload is left as it was, so look at the element id), and the
            # entry naming the Info is untouched.
            seeks = [i for i in range(len(original) - 1)
                     if original[i:i + 2] == b"\x4d\xbb"]
            self.assertEqual(len(seeks), 2)
            self.assertEqual(stripped[seeks[0]:seeks[0] + 2], b"\x4d\xbb")
            self.assertEqual(stripped[seeks[1]], 0xEC)
            self.assertFalse(generate.strip_cues(path))

    def test_void_fits_any_length(self):
        for total in (2, 9, 127, 128, 129, 16385, 70000):
            with self.subTest(total):
                buf = bytearray(total + 4)
                generate._void(buf, 2, 2 + total)
                self.assertEqual(buf[2], 0xEC)
                size, width = generate._ebml_size(buf, 3)
                self.assertEqual(1 + width + size, total)

    def test_only_matroska_recipes_drop_cues(self):
        for r in recipes.all_recipes():
            if r.video and not r.video.cues:
                self.assertIn(r.container, generate.MATROSKA, r.key)


def server_vob_playlist(names: dict[str, int]) -> list[str]:
    """`MediaEncoder.GetPrimaryPlaylistVobFiles`, restated: name -> bytes.

    Menus out by name, then grouped by the text after the *last* underscore,
    which is the segment number.
    """
    vobs = sorted(n for n in names if n.upper().endswith(".VOB")
                  and n.upper() != "VIDEO_TS.VOB"
                  and not n.upper().endswith("_0.VOB"))
    stem = lambda n: os.path.splitext(n)[0].rsplit("_", 1)[-1]  # noqa: E731
    titles = {stem(n) for n in vobs if names[n] >= 900 * 1024 * 1024}
    if not titles:
        titles = {stem(vobs[0])}
    return sorted(n for n in vobs if stem(n) in titles)


class TestDvdFolder(unittest.TestCase):
    def test_the_fixture_still_shows_the_wrong_playlist(self):
        files = {name: 1 for name, _ in recipes.DVD_FILES.values()}
        played = server_vob_playlist(files)
        main_title = sorted(n for n in files if n.startswith("VTS_01_")
                            and not n.endswith("_0.VOB"))
        self.assertEqual(played, ["VTS_01_1.VOB", "VTS_02_1.VOB"])
        self.assertNotEqual(played, main_title)

    def test_runtimes_tell_the_two_answers_apart(self):
        by_name = {name: recipes.DVD_SECONDS[key]
                   for key, (name, _) in recipes.DVD_FILES.items()}
        played = server_vob_playlist(dict.fromkeys(by_name, 1))
        intended = ["VTS_01_1.VOB", "VTS_01_2.VOB"]
        self.assertNotEqual(sum(by_name[n] for n in played),
                            sum(by_name[n] for n in intended))

    def test_menus_are_present_and_never_played(self):
        names = {name for name, _ in recipes.DVD_FILES.values()}
        self.assertIn("VIDEO_TS.VOB", names)
        self.assertTrue(any(n.endswith("_0.VOB") for n in names))
        played = server_vob_playlist(dict.fromkeys(names, 1))
        self.assertFalse(any(n == "VIDEO_TS.VOB" or n.endswith("_0.VOB")
                             for n in played))

    def test_every_vob_is_a_recipe(self):
        for key in recipes.DVD_FILES:
            self.assertEqual(BY_KEY[key].container, "vob")
            self.assertEqual(BY_KEY[key].library, "DVD Folder")


class TestDvdBigTitle(unittest.TestCase):
    """The 900 MiB branch, which the first rip's small files never reach."""

    def sizes(self, big: int) -> dict[str, int]:
        return {name: (big if key == "dvdbig-vts01-2" else 1)
                for key, (name, _) in recipes.DVD_BIG_FILES.items()}

    def seconds(self, names) -> int:
        by_name = {name: recipes.DVD_BIG_SECONDS[key]
                   for key, (name, _) in recipes.DVD_BIG_FILES.items()}
        return sum(by_name[n] for n in names)

    def test_the_big_file_picks_segment_two(self):
        played = server_vob_playlist(self.sizes(recipes.DVD_BIG_BYTES))
        self.assertEqual(played, ["VTS_01_2.VOB", "VTS_02_2.VOB"])

    def test_one_byte_short_falls_back(self):
        played = server_vob_playlist(self.sizes(recipes.DVD_BIG_BYTES - 1))
        self.assertEqual(played, ["VTS_01_1.VOB", "VTS_02_1.VOB"])

    def test_three_answers_three_runtimes(self):
        big = server_vob_playlist(self.sizes(recipes.DVD_BIG_BYTES))
        fallback = server_vob_playlist(self.sizes(1))
        title_one = ["VTS_01_1.VOB", "VTS_01_2.VOB"]
        runtimes = {self.seconds(big), self.seconds(fallback),
                    self.seconds(title_one)}
        self.assertEqual(len(runtimes), 3)

    def test_only_the_big_file_claims_a_size(self):
        for key in recipes.DVD_BIG_FILES:
            rec = BY_KEY[key]
            self.assertEqual(rec.min_bytes,
                             recipes.DVD_BIG_BYTES if key == "dvdbig-vts01-2"
                             else 0, key)
            self.assertEqual(rec.library, "DVD Big Title")
            self.assertEqual(rec.tier, "standard")

    def test_the_rate_fits_the_size_and_a_vob(self):
        # Video and audio at their nominal rates; the muxer adds a little,
        # measured at about 1 %. A VOB holds at most 1 GiB.
        rec = BY_KEY["dvdbig-vts01-2"]
        kbps = int(rec.video.bitrate.rstrip("k")) + int(
            rec.audios[0].bitrate.rstrip("k"))
        nominal = kbps * 1000 // 8 * rec.duration
        self.assertGreater(nominal, recipes.DVD_BIG_BYTES * 1.02)
        self.assertLess(nominal * 1.05, 1024 ** 3)


class TestContainers(unittest.TestCase):
    def test_new_extensions_have_their_muxers(self):
        for ext, muxer in (("vob", "vob"), ("mpg", "mpeg"), ("m4v", "ipod"),
                           ("mts", "mpegts")):
            self.assertEqual(generate.muxer_for(ext), muxer)

    def test_loose_vob_carries_a_vobsub(self):
        rec = BY_KEY["c-vob"]
        self.assertEqual([s.codec for s in rec.subs], ["dvdsub"])
        self.assertEqual(rec.video.encoder, "mpeg2video")
        self.assertEqual(rec.audios[0].encoder, "ac3")

    def test_mpg_is_mpeg1(self):
        self.assertEqual(BY_KEY["c-mpg"].video.encoder, "mpeg1video")
        self.assertEqual(verify.codec_of("mpeg1video"), "mpeg1video")


class TestDescribe(unittest.TestCase):
    def test_labels_name_the_new_properties(self):
        self.assertIn("rotate 90", generate.describe(BY_KEY["o-rot90"]))
        self.assertIn("mirror", generate.describe(BY_KEY["o-mirror"]))
        self.assertIn("VFR 24/30/60", generate.describe(BY_KEY["f-vfr-mp4"]))
        self.assertIn("no Cues", generate.describe(BY_KEY["k-no-cues"]))
        self.assertIn("untagged/untagged/untagged",
                      generate.describe(BY_KEY["h-untagged"]))
        self.assertIn("display_size", dir(Video()))


if __name__ == "__main__":
    unittest.main()

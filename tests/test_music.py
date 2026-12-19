"""The Music library: ReplayGain, sample rates, cue sheets and folder shapes.

No ffmpeg runs here. `build_music` is driven against a stand-in `ff.run`
that records every command line and touches the file it names, and the
assertions are made on those command lines — the tags, the tone levels, the
sample formats — and on the folders it laid out. `verify` is what reads the
same things back out of real files; this is what stops the tables drifting
away from the rules they were written against.

The server's rules are restated in this file rather than imported:

* `NamingOptions.ArtistSubfolders` and `AlbumStackingPrefixes`, and
  `AlbumParser.IsMultiPart`, ported line for line;
* `AudioFileProber`'s reading of a ReplayGain value;
* BS.1770 loudness of a stereo sine, so "the tags level the album" is
  checked by arithmetic on the amplitude actually handed to ffmpeg rather
  than by asking the builder whether it agrees with itself.
"""

import math
import os
import re
import shutil
import tempfile
import unittest
from unittest import mock

from stdjflib import artwork, config, ff, libraries, verify

# NamingOptions.cs, verbatim.
ARTIST_SUBFOLDERS = {
    "albums", "broadcasts", "bootlegs", "compilations", "dj-mixes", "eps",
    "live", "mixtapes", "others", "remixes", "singles", "soundtracks",
    "spokenwords", "streets"}
STACKING_PREFIXES = ["cd", "digital media", "disc", "disk", "vol", "volume",
                     "part", "act"]

# The slice of NamingOptions.AudioFileExtensions this library writes. `.tta`
# is deliberately not in it, because it is not in the server's.
AUDIO_EXTENSIONS = {".flac", ".mp3", ".opus", ".m4a", ".wav", ".aiff", ".wma",
                    ".wv", ".ogg", ".mka", ".cue", ".strm"}


def is_multipart(name: str) -> bool:
    """AlbumParser.IsMultiPart, ported.

    `CleanRegex` is `[-\\.\\(\\)\\s]+` → " "; then TrimStart; then for each
    prefix, case-insensitive StartsWith, Slice, Trim, LeftPart(' '),
    int.TryParse.
    """
    cleaned = re.sub(r"[-\.\(\)\s]+", " ", name).lstrip()
    for prefix in STACKING_PREFIXES:
        if not cleaned.lower().startswith(prefix):
            continue
        rest = cleaned[len(prefix):].strip()
        left = rest.split(" ", 1)[0]
        try:
            int(left)
            return True
        except ValueError:
            continue
    return False


def replaygain(value):
    """AudioFileProber: strip a trailing dB in any case, parse, keep finite."""
    if value is None:
        return None
    if value.lower().endswith("db"):
        value = value[:-2].strip()
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def sine_loudness(amplitude: float) -> float:
    """BS.1770 integrated loudness of a sine of this peak in both channels.

    Mean square per channel is A²/2, channel weights are 1, so the sum is A²
    and L = -0.691 + 10·log10(A²). K-weighting is taken as flat, which at
    440 Hz is true to better than 0.1 dB.
    """
    return -0.691 + 10 * math.log10(amplitude ** 2)


class Built:
    """`build_music` run once against a recording stand-in for ffmpeg."""

    def __init__(self, tier="standard"):
        self.tmp = tempfile.mkdtemp(prefix="stdjflib-music-")
        self.root = os.path.join(self.tmp, "Music")
        self.calls = []
        cfg = config.BuildConfig(root=self.tmp, tier=tier, jobs=1)

        def run(argv, **_kw):
            self.calls.append(list(argv))
            out = argv[-1]
            os.makedirs(os.path.dirname(out), exist_ok=True)
            open(out, "wb").close()
            return ""

        def draw(_kind, _key, _title, out_path, _cfg, **_kw):
            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            open(out_path, "wb").close()
            return out_path

        with mock.patch.object(ff, "run", run), \
                mock.patch.object(ff, "have", lambda *a: True), \
                mock.patch.object(artwork, "draw", draw), \
                mock.patch.object(artwork, "folder_images",
                                  lambda *a, **k: None):
            self.items = libraries.build_music(self.root, cfg)

        # Every encode, keyed by the final path it was renamed to.
        self.encodes = {}
        for argv in self.calls:
            out = argv[-1]
            directory, name = os.path.split(out)
            final = os.path.join(directory, name.replace(".stdjflib-tmp-", ""))
            self.encodes[final] = argv

    def tags(self, path):
        argv = self.encodes[path]
        out = {}
        for i, arg in enumerate(argv[:-1]):
            if arg == "-metadata":
                key, _, value = argv[i + 1].partition("=")
                out[key] = value
        return out

    def option(self, path, flag):
        argv = self.encodes[path]
        return argv[argv.index(flag) + 1] if flag in argv else None

    def source(self, path):
        argv = self.encodes[path]
        return argv[argv.index("-i") + 1]

    def album(self, key):
        return next(a for a in libraries.ALBUMS if a["key"] == key)

    def tracks(self, key):
        folder = libraries.album_dir(self.root, self.album(key))
        return sorted(p for p in self.encodes if p.startswith(folder + os.sep))

    def close(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


_BUILT = None


def setUpModule():
    # Once for the module: every class reads the same build.
    global _BUILT
    _BUILT = Built()


def tearDownModule():
    _BUILT.close()


class MusicCase(unittest.TestCase):
    @property
    def built(self):
        return _BUILT


class TestReplayGain(MusicCase):

    def amplitude(self, path):
        found = re.search(r"exprs=([0-9.]+)\*sin\(2\*PI\*440\*t\)",
                          self.built.source(path))
        self.assertIsNotNone(found, f"{path}: not a levelled tone")
        return float(found.group(1))

    def test_the_tags_level_the_album(self):
        """Every track whose gain the server can parse lands on -18 LUFS."""
        levelled = 0
        for album in ("rg-flac", "rg-mp3"):
            for path in self.built.tracks(album):
                gain = replaygain(
                    self.built.tags(path).get("REPLAYGAIN_TRACK_GAIN"))
                if gain is None:
                    continue
                levelled += 1
                played = sine_loudness(self.amplitude(path)) + gain
                self.assertAlmostEqual(played, -18.0, delta=0.01, msg=path)
        self.assertGreaterEqual(levelled, 7)

    def test_ignoring_the_tags_is_audible(self):
        """Levels at least 6 dB apart, so a client that ignores the gain plays
        an album that steps, and nobody needs a meter to hear it."""
        levels = sorted({round(sine_loudness(self.amplitude(p)))
                         for p in self.built.tracks("rg-flac")})
        self.assertGreaterEqual(len(levels), 5)
        self.assertGreaterEqual(levels[-1] - levels[0], 18)

    def test_every_spelling_the_parser_has_a_branch_for(self):
        values = [self.built.tags(p).get("REPLAYGAIN_TRACK_GAIN")
                  for p in self.built.tracks("rg-flac")]
        present = [v for v in values if v is not None]
        self.assertIn(None, values, "a track with no tag at all")
        self.assertTrue(any(v.endswith(" dB") for v in present))
        self.assertTrue(any(v.endswith(" db") for v in present),
                        "the dB strip is case-insensitive; one lowercase")
        self.assertTrue(any(re.fullmatch(r"[-+]?[0-9.]+", v) for v in present),
                        "a bare number with no unit")
        self.assertTrue(any(v.startswith("+") for v in present))
        garbage = [v for v in present if replaygain(v) is None]
        self.assertEqual(len(garbage), 1, "exactly one the parser discards")

    def test_the_untagged_track_carries_neither_gain(self):
        untagged = [p for p in self.built.tracks("rg-flac")
                    if "REPLAYGAIN_TRACK_GAIN" not in self.built.tags(p)]
        self.assertEqual(len(untagged), 1)
        self.assertNotIn("REPLAYGAIN_ALBUM_GAIN",
                         self.built.tags(untagged[0]))

    def test_the_keys_are_spelled_the_way_the_lookup_is(self):
        """`AdditionalFields.TryGetValue` is case-sensitive."""
        for path in self.built.encodes:
            for key in self.built.tags(path):
                if key.lower().startswith("replaygain_"):
                    self.assertIn(key, ("REPLAYGAIN_TRACK_GAIN",
                                        "REPLAYGAIN_ALBUM_GAIN"))

    def test_the_mp3_tracks_disagree_on_the_album_gain(self):
        gains = {self.built.tags(p)["REPLAYGAIN_ALBUM_GAIN"]
                 for p in self.built.tracks("rg-mp3")}
        self.assertGreaterEqual(len(gains), 2,
                                "first track refreshed wins; it has to matter")
        self.assertTrue(all(replaygain(g) is not None for g in gains))

    def test_the_opus_album_carries_only_r128(self):
        tracks = self.built.tracks("r128-opus")
        self.assertTrue(tracks)
        for path in tracks:
            tags = self.built.tags(path)
            self.assertFalse([k for k in tags if k.upper().startswith(
                "REPLAYGAIN")], path)
            # RFC 7845: Q7.8, relative to -23 LUFS.
            q78 = int(tags["R128_TRACK_GAIN"])
            loudness = sine_loudness(self.amplitude(path))
            self.assertAlmostEqual(q78 / 256, -23 - loudness, delta=1 / 256)
            self.assertIn("R128_ALBUM_GAIN", tags)

    def test_verify_reads_a_gain_the_way_the_server_does(self):
        for value in ("-3.5 dB", "-3.5", "+3.5 dB", "-3.5 db", "NaN dB",
                      "Infinity", "loud", " -1.00 DB "):
            self.assertEqual(verify.replaygain_value(value),
                             replaygain(value.strip()), value)


class TestSampleRates(MusicCase):

    # What each encoder's sample format comes out as, in bits. FLAC and ALAC
    # carry 24-bit audio in a 32-bit container format; ffprobe reports that as
    # bits_per_raw_sample 24, which is what Jellyfin reads into BitDepth.
    BITS = {("flac", "s16"): 16, ("flac", "s32"): 24, ("alac", "s32p"): 24,
            ("pcm_f32le", "flt"): 32}

    def test_each_hi_res_file_is_what_it_says(self):
        want = {
            "hires-16-44": (44100, 16), "hires-flac-24-96": (96000, 24),
            "hires-flac-24-192": (192000, 24),
            "hires-alac-24-96": (96000, 24), "hires-wav-f32-96": (96000, 32),
        }
        for key, (rate, bits) in want.items():
            tracks = self.built.tracks(key)
            self.assertTrue(tracks, key)
            album = self.built.album(key)
            for path in tracks:
                self.assertIn(f":s={rate}:", self.built.source(path), path)
                fmt = self.built.option(path, "-sample_fmt")
                codec = self.built.option(path, "-c:a")
                self.assertEqual(self.BITS[(codec, fmt)], bits, path)
            self.assertEqual((album["sample_rate"], album["bits"]),
                             (rate, bits))

    def test_192_khz_is_standard_tier_only(self):
        minimal = config.BuildConfig(root="/tmp/x", tier="minimal")
        keys = {a["key"] for a in libraries.music_albums(minimal)}
        self.assertNotIn("hires-flac-24-192", keys)
        self.assertIn("hires-flac-24-96", keys)

    def test_the_manifest_tells_verify_what_to_expect(self):
        entries = {i["key"]: i for i in self.built.items}
        entry = entries["hires-wav-f32-96-d1t1"]
        self.assertEqual(entry["audio"]["sample_rate"], 96000)
        self.assertEqual(entry["audio"]["bits"], 32)


class TestContainers(MusicCase):

    def test_one_track_per_container_and_one_the_server_skips(self):
        paths = self.built.tracks("containers")
        exts = [os.path.splitext(p)[1] for p in paths]
        self.assertEqual(len(exts), len(set(exts)))
        skipped = [e for e in exts if e not in AUDIO_EXTENSIONS]
        self.assertEqual(skipped, [".tta"])
        album = self.built.album("containers")
        ignored = [t["ext"] for t in album["track_list"] if t.get("ignored")]
        self.assertEqual(ignored, ["tta"])


class TestCueSheets(MusicCase):

    def folder(self, key):
        return libraries.album_dir(self.built.root, self.built.album(key))

    def read_cue(self, key):
        with open(os.path.join(self.folder(key), "album.cue"),
                  encoding="utf-8", newline="") as fh:
            return fh.read()

    def indexes(self, text):
        return [int(m) * 60 + int(s) for m, s in
                re.findall(r"INDEX 01 (\d\d):(\d\d):00", text)]

    def test_the_one_file_album_is_one_file_and_a_cue(self):
        folder = self.folder("cue-sidecar")
        names = sorted(n for n in os.listdir(folder)
                       if os.path.splitext(n)[1] in AUDIO_EXTENSIONS)
        self.assertEqual(names, ["album.cue", "album.flac"])
        text = self.read_cue("cue-sidecar")
        self.assertIn('FILE "album.flac" WAVE', text)
        self.assertIn("\r\n", text)
        starts = self.indexes(text)
        self.assertEqual(starts, sorted(starts))
        self.assertGreater(len(starts), 1)
        self.assertLess(starts[-1], self.built.album("cue-sidecar")["seconds"])

    def test_the_embedded_cue_is_a_cuesheet_comment(self):
        path, = self.built.tracks("cue-embedded")
        tags = self.built.tags(path)
        self.assertIn('FILE "album.flac" WAVE', tags["CUESHEET"])
        self.assertFalse(os.path.exists(
            os.path.join(self.folder("cue-embedded"), "album.cue")))

    def test_the_lone_cue_has_no_audio_beside_it(self):
        folder = self.folder("cue-alone")
        self.assertEqual(os.listdir(folder), ["album.cue"])
        self.assertFalse(self.built.tracks("cue-alone"))
        # Its FILE line names something that is not there.
        self.assertIn('FILE "album.flac"', self.read_cue("cue-alone"))

    def test_cue_is_on_the_servers_audio_list(self):
        """Which is the whole reason a lone cue sheet makes an album."""
        self.assertIn(".cue", AUDIO_EXTENSIONS)
        self.assertIn(".cue", verify._AUDIO_EXTENSIONS)


class TestFolderShapes(MusicCase):

    VECTORS = {
        "CD1": True, "cd 2": True, "Vol. 1": True, "Volume 3": True,
        "Part 1": True, "Act 1": True, "Digital Media 1": True,
        "Disc 1": True, "Disk 2": True, "CD1 - Live": True, "(Disc 2)": True,
        "Disc One": False, "Bonus": False, "Vol One": False, "Disc": False,
        "Discography": False, "CD Disc Folders (2024)": False,
    }

    def test_the_restated_parser_against_its_vectors(self):
        for name, want in self.VECTORS.items():
            self.assertEqual(is_multipart(name), want, name)
            self.assertEqual(verify.is_multipart_folder(name), want,
                             f"verify disagrees on {name!r}")

    def test_every_disc_fixture_reads_as_discs(self):
        for album in libraries.ALBUMS:
            if album.get("shape") == "split":
                continue
            dirs = [d for d in libraries.disc_dirs(album) if d]
            self.assertTrue(all(is_multipart(d) for d in dirs),
                            f"{album['key']}: {dirs}")

    def test_every_control_has_a_folder_that_is_not_a_disc(self):
        controls = [a for a in libraries.ALBUMS if a.get("shape") == "split"]
        self.assertGreaterEqual(len(controls), 2)
        for album in controls:
            self.assertTrue(any(not is_multipart(d)
                                for d in libraries.disc_dirs(album)))

    def test_every_prefix_has_a_fixture(self):
        """Which prefix a folder matched by: the one whose remainder is a
        number. `Volume 1` starts with `vol` too, and is not a `vol` case."""
        covered = set()
        for album in libraries.ALBUMS:
            if album.get("shape") == "split":
                continue
            for d in libraries.disc_dirs(album):
                cleaned = re.sub(r"[-\.\(\)\s]+", " ", d or "").strip().lower()
                for prefix in STACKING_PREFIXES:
                    rest = cleaned[len(prefix):].strip().split(" ")[0]
                    if cleaned.startswith(prefix) and rest.isdigit():
                        covered.add(prefix)
        self.assertEqual(covered, set(STACKING_PREFIXES))

    def test_the_plans_spellings_are_all_there(self):
        spellings = {d for a in libraries.ALBUMS
                     for d in libraries.disc_dirs(a) if d}
        for want in ("CD1", "cd 2", "Vol. 1", "Part 1", "Act 1",
                     "Digital Media 1"):
            self.assertIn(want, spellings)

    def test_no_album_or_artist_folder_reads_as_a_disc(self):
        """MusicArtistResolver skips a child that IsMultiPart, so an album
        folder named like a disc would silently stop counting."""
        for album in libraries.ALBUMS:
            rel = os.path.relpath(libraries.album_dir("/r", album), "/r")
            for part in rel.split(os.sep):
                self.assertFalse(is_multipart(part), f"{album['key']}: {part}")

    def test_the_release_type_folders(self):
        under = [a for a in libraries.ALBUMS
                 if a["artist"] == "Release Type Folders"]
        kinds = {a["path"].split("/")[0] for a in under}
        self.assertTrue(kinds <= ARTIST_SUBFOLDERS, kinds)
        self.assertGreaterEqual(len(kinds), 4)
        # Each is a folder of folders: nothing loose at the release-type level.
        artist = os.path.join(self.built.root, "Release Type Folders")
        for kind in kinds:
            loose = [n for n in os.listdir(os.path.join(artist, kind))
                     if os.path.isfile(os.path.join(artist, kind, n))]
            self.assertFalse(loose, kind)

    def test_the_unlisted_control(self):
        control = [a for a in libraries.ALBUMS
                   if a["artist"] == "Unlisted Subfolder"]
        self.assertTrue(control)
        for album in control:
            self.assertNotIn(album["path"].split("/")[0].lower(),
                             ARTIST_SUBFOLDERS)

    def test_no_two_discs_of_one_album_disagree_on_its_name(self):
        """An album tag that differs between discs is a second fixture hiding
        inside the first — and for the controls, identical tags are what make
        the split visible as two albums with one name."""
        by_folder = {}
        for album in libraries.ALBUMS:
            if album.get("stream") or album.get("untagged"):
                continue
            top = libraries.album_dir(self.built.root, album)
            for path in self.built.tracks(album["key"]):
                tags = self.built.tags(path)
                by_folder.setdefault(top, set()).add(tags["album"])
                if len(libraries.disc_dirs(album)) > 1:
                    disc = tags["disc"].split("/")
                    self.assertEqual(disc[1],
                                     str(len(libraries.disc_dirs(album))))
        for folder, names in by_folder.items():
            self.assertEqual(len(names), 1, folder)

    def test_album_folders_are_unique(self):
        dirs = [libraries.album_dir("/r", a) for a in libraries.ALBUMS]
        self.assertEqual(len(dirs), len(set(dirs)))

    def test_verify_has_a_shape_for_every_fixture_folder(self):
        shapes = {i["shape"] for i in self.built.items if i.get("shape")}
        self.assertEqual(shapes, {"discs", "split", "artist-subfolders",
                                  "unlisted-subfolder", "one-file-with-cue",
                                  "cue-only"})
        for item in self.built.items:
            if item.get("shape"):
                self.assertEqual(
                    verify._shape_problems(item["key"], item["path"],
                                           item["shape"]), [], item["key"])

    def test_verify_restates_the_subfolder_list(self):
        self.assertEqual(set(verify._ARTIST_SUBFOLDERS), ARTIST_SUBFOLDERS)
        self.assertEqual(list(verify._ALBUM_STACKING_PREFIXES),
                         STACKING_PREFIXES)


if __name__ == "__main__":
    unittest.main()

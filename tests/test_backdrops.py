"""Several backdrops per item, and the spellings the server finds them under.

The expectation in each fixture is written out by hand in `libraries.py`.
These tests hold it to the server's rule, restated here a *third* time —
once in `LocalImageProvider.PopulateBackdrops`, once in
`verify.server_backdrops`, and once below, written differently on purpose —
so a fixture whose files drift away from what its plot promises fails here
rather than on a server nobody is watching.

None of this runs ffmpeg.
"""

import os
import unittest

from stdjflib import artwork, libraries, verify

# Stems in the order `PopulateBackdrops` visits them, with the spelling of
# their numbered form. Read from MediaBrowser.LocalMetadata/Images/
# LocalImageProvider.cs.
STEMS = (("fanart", "fanart-{}"), ("background", "background-{}"),
         ("art", "art-{}"), ("backdrop", "backdrop{}"))


def scan(files, stem, *, consecutive=False):
    """The server's backdrop order for an item in its own folder.

    Builds the full list of names the server *asks for*, in order, and keeps
    the ones that exist — the opposite shape to `verify`'s add-as-you-go.
    `consecutive=True` is the misreading of the miss counter (reset on every
    hit), kept so a test can show the gap fixture tells the two apart.
    """
    present = {f.lower(): f for f in files if "/" not in f}
    extra = sorted(f for f in files if f.startswith("extrafanart/"))
    out = []

    def have(name):
        for ext in (".png", ".jpg"):
            if (name + ext).lower() in present:
                return present[(name + ext).lower()]
        return None

    def numbered(spelling, prefix):
        got, misses = [], 0
        for i in range(1, 21):
            hit = have(prefix + spelling.format(i))
            if hit:
                got.append(hit)
                if consecutive:
                    misses = 0
            else:
                misses += 1
                if misses == 3:
                    break
        return got

    for first, spelling in STEMS:
        if first == "backdrop":
            out += [f for f in extra]
        for prefix in (stem + "-", ""):
            hit = have(prefix + first)
            out += [hit] if hit else []
            out += numbered(spelling, prefix)
    return out


class TestTheFixtures(unittest.TestCase):
    def test_each_fixture_says_what_the_server_would_find(self):
        for key, title, files, expected, _plot in libraries.BACKDROP_FIXTURES:
            with self.subTest(key):
                self.assertEqual(scan(files, f"{title} ({libraries.YEAR})"),
                                 expected)

    def test_verify_restates_the_same_rule(self):
        for key, title, files, expected, _plot in libraries.BACKDROP_FIXTURES:
            names = [f for f in files if "/" not in f]
            extra = [os.path.basename(f) for f in files if "/" in f]
            with self.subTest(key):
                self.assertEqual(
                    verify.server_backdrops(
                        names, extra, f"{title} ({libraries.YEAR})"),
                    expected)

    def test_the_gap_fixture_tells_total_misses_from_consecutive_ones(self):
        """The whole point of the fixture. 1, 3, 5, 7 never misses twice in a
        row, so a counter reset on every hit would find all four; the
        server's is not, and stops before 7."""
        (_, title, files, expected, plot), = [
            f for f in libraries.BACKDROP_FIXTURES
            if f[0] == "backdrop-numbering-gap"]
        stem = f"{title} ({libraries.YEAR})"
        self.assertEqual(scan(files, stem, consecutive=True), files)
        self.assertEqual(scan(files, stem), expected)
        lost = sorted(set(files) - set(expected))
        self.assertEqual(lost, ["backdrop7.jpg"])
        self.assertIn("backdrop7", plot)

    def test_spellings_covers_every_stem_and_extrafanart(self):
        (_, _, files, _, _), = [f for f in libraries.BACKDROP_FIXTURES
                                if f[0] == "backdrop-spellings"]
        stems = {os.path.splitext(f)[0].split("-")[0].rstrip("0123456789")
                 for f in files}
        self.assertEqual(stems, {"fanart", "background", "art",
                                 "extrafanart/extra", "backdrop"})
        # And it is not in alphabetical order, so a client that sorts the
        # backdrops by name instead of keeping the server's order is visible.
        self.assertNotEqual(files, sorted(files))

    def test_every_backdrop_is_a_file_verify_shape_checks(self):
        for _, _, files, _, _ in libraries.BACKDROP_FIXTURES:
            for f in files:
                folder, name = os.path.split(f)
                self.assertEqual(verify._artwork_kind(name, folder), "backdrop",
                                 f)

    def test_the_fixture_set_draws_no_extra_backdrop(self):
        """A plain `backdrop.jpg` from the image set would be one more file
        in the scan each fixture is measuring."""
        self.assertNotIn("backdrop", artwork.SETS["backdrops"])
        # clearart.png beside art.jpg: the two spellings that are easy to
        # confuse, and which are different image types.
        self.assertIn("art", artwork.SETS["backdrops"])
        self.assertEqual(artwork.filename("art"), "clearart.png")

    def test_the_standard_show_has_several(self):
        names = artwork.backdrop_names(artwork.SERIES_BACKDROPS)
        self.assertGreater(len(names), 1)
        self.assertEqual(scan(names, "The Standard Show (2020)"), names)


class TestTheRule(unittest.TestCase):
    """`verify.server_backdrops` against cases worked out by hand."""

    def check(self, names, want, *, extra=(), stem="Film (2020)", mixed=False):
        self.assertEqual(verify.server_backdrops(list(names), list(extra), stem,
                                                 mixed=mixed), want)

    def test_misses_are_counted_in_total(self):
        self.check(["backdrop1.jpg", "backdrop3.jpg", "backdrop5.jpg",
                    "backdrop7.jpg"],
                   ["backdrop1.jpg", "backdrop3.jpg", "backdrop5.jpg"])

    def test_three_misses_in_a_row_stop_it_too(self):
        self.check(["backdrop1.jpg", "backdrop2.jpg", "backdrop6.jpg"],
                   ["backdrop1.jpg", "backdrop2.jpg"])

    def test_the_bare_name_is_not_a_number(self):
        """Missing `backdrop.jpg` costs nothing; missing `backdrop1` does."""
        self.check(["backdrop2.jpg", "backdrop3.jpg"],
                   ["backdrop2.jpg", "backdrop3.jpg"])

    def test_twenty_is_the_last_number_asked_for(self):
        names = ["backdrop.jpg"] + [f"backdrop{i}.jpg" for i in range(1, 22)]
        self.check(names, names[:21])

    def test_stems_come_back_in_scan_order_not_name_order(self):
        self.check(["backdrop.jpg", "art.jpg", "fanart.jpg", "background.jpg"],
                   ["fanart.jpg", "background.jpg", "art.jpg", "backdrop.jpg"])

    def test_extrafanart_sits_between_art_and_backdrop(self):
        self.check(["backdrop.jpg", "art.jpg"],
                   ["art.jpg", "extrafanart/x.jpg", "backdrop.jpg"],
                   extra=["x.jpg"])

    def test_clearart_is_not_a_backdrop_and_art_is(self):
        self.check(["clearart.png", "art.jpg"], ["art.jpg"])

    def test_numbered_fanart_wants_a_hyphen_and_backdrop_does_not(self):
        self.check(["fanart1.jpg", "fanart-1.jpg", "backdrop-1.jpg",
                    "backdrop1.jpg"],
                   ["fanart-1.jpg", "backdrop1.jpg"])

    def test_a_loose_file_only_gets_the_prefixed_names(self):
        self.check(["backdrop.jpg", "Film (2020)-backdrop.jpg",
                    "Film (2020)-fanart.jpg"],
                   ["Film (2020)-fanart.jpg", "Film (2020)-backdrop.jpg"],
                   mixed=True)

    def test_png_wins_a_tie_with_jpg(self):
        self.check(["backdrop.jpg", "backdrop.png"], ["backdrop.png"])


class TestNames(unittest.TestCase):
    def test_backdrop_names(self):
        self.assertEqual(artwork.backdrop_names(1), ["backdrop.jpg"])
        self.assertEqual(artwork.backdrop_names(3),
                         ["backdrop.jpg", "backdrop1.jpg", "backdrop2.jpg"])
        with self.assertRaises(ValueError):
            artwork.backdrop_names(22)

    def test_verify_recognises_the_numbered_spellings(self):
        for name in ("backdrop3.jpg", "fanart-2.jpg", "background.jpg",
                     "background-1.jpg", "art.jpg", "art-12.jpg"):
            self.assertEqual(verify._artwork_kind(name), "backdrop", name)
        self.assertEqual(verify._artwork_kind("clearart.png"), "art")
        self.assertEqual(verify._artwork_kind("anything.jpg", "a/extrafanart"),
                         "backdrop")
        for name in ("artwork.jpg", "backdrops.jpg", "fanart1.jpg",
                     "backdrop-1.jpg"):
            self.assertIsNone(verify._artwork_kind(name), name)


if __name__ == "__main__":
    unittest.main()

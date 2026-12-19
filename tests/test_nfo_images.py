"""Images named inside an NFO, and the parser that decides which survive.

`BaseNfoParser.FetchThumbNode` drops a good deal silently: a relative path,
an aspect containing a dot, every image of a type after the first, and every
`<thumb>` inside a `<fanart>` after the first. The fixtures lean on each of
those, so the tests restate the parser here — independently of
`verify.nfo_images`, and differently — and hold the NFOs the builders write
to what each fixture says the server keeps.

None of this runs ffmpeg or a server.
"""

import os
import shutil
import tempfile
import unittest
import xml.etree.ElementTree as ET
from urllib.parse import urlparse

from stdjflib import config, libraries, nfo, origin, verify

# BaseNfoParser.GetImageType, from the server's source.
IMAGE_TYPE = {"banner": "Banner", "clearlogo": "Logo", "discart": "Disc",
              "landscape": "Thumb", "clearart": "Art", "fanart": "Backdrop"}


def parse(path):
    """What the server keeps, as {ImageType: url}. Restated by hand."""
    kept = {}
    for el in ET.parse(path).getroot():
        if el.tag == "thumb":
            aspect, url = el.get("aspect") or "poster", el.text
        elif el.tag == "fanart" and len(el):
            first = el[0]
            if first.tag != "thumb":
                continue
            aspect, url = first.get("aspect") or "fanart", first.text
        else:
            continue
        if not url or "." in aspect:
            continue
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            # A relative path is refused outright. (A bare absolute path
            # would be kept by the server; nothing here writes one.)
            continue
        image_type = IMAGE_TYPE.get(aspect, "Primary")
        if image_type not in kept:
            kept[image_type] = url
    return kept


class _Written(unittest.TestCase):
    """Run the real builders' NFO step into a scratch folder."""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        cls.cfg = config.BuildConfig(root=cls.dir, tier="minimal")
        cls.written = {}
        for spec in libraries.NFO_IMAGE_FIXTURES:
            images = []
            for aspect, kind, role, _label, _expect in spec["images"]:
                _name, url = libraries.nfo_image_url(
                    cls.cfg, f"movie-{spec['key']}", role, kind)
                images.append((aspect, url))
            path = os.path.join(cls.dir, f"{spec['key']}.nfo")
            nfo.movie(path, key=spec["key"], title=spec["title"],
                      plot=spec["plot"], year=2020, runtime_minutes=1,
                      images=images)
            cls.written[spec["key"]] = (spec, path)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)


class TestTheFixtures(_Written):
    def expected(self, spec):
        return {expect: libraries.nfo_image_url(
                    self.cfg, f"movie-{spec['key']}", role, kind)[1]
                for _a, kind, role, _l, expect in spec["images"] if expect}

    def test_the_parser_keeps_what_each_fixture_says(self):
        for key, (spec, path) in self.written.items():
            with self.subTest(key):
                self.assertEqual(parse(path), self.expected(spec))

    def test_verify_restates_the_same_parser(self):
        for key, (spec, path) in self.written.items():
            with self.subTest(key):
                self.assertEqual(verify.nfo_images(path), self.expected(spec))

    def test_every_url_is_absolute_and_on_the_origin(self):
        for key, (_spec, path) in self.written.items():
            for el in ET.parse(path).getroot().iter("thumb"):
                self.assertTrue(el.text.startswith(self.cfg.stream_origin + "/"),
                                el.text)
                # Flat: the origin serves one directory and nothing below it.
                tail = el.text[len(self.cfg.stream_origin) + 1:]
                self.assertNotIn("/", tail)
                self.assertTrue(tail.startswith(origin.IMAGE_PREFIX))

    def test_the_dotted_aspect_would_have_taken_the_poster(self):
        """Ahead of the real poster on purpose: if the server ever stops
        skipping it, it wins Primary and its stamp says so on screen."""
        spec, path = self.written["nfo-images-only"]
        aspects = [el.get("aspect") for el in ET.parse(path).getroot()
                   if el.tag == "thumb"]
        self.assertLess(aspects.index("season.poster"), aspects.index("poster"))
        self.assertIn(".", "season.poster")

    def test_the_second_fanart_is_in_the_same_element(self):
        """Only the first `<thumb>` inside `<fanart>` is read at all, so the
        second has to be in the same element for that to be the case tested
        — a second `<fanart>` would be read, and dropped for a different
        reason."""
        _spec, path = self.written["nfo-images-only"]
        fanarts = ET.parse(path).getroot().findall("fanart")
        self.assertEqual(len(fanarts), 1)
        self.assertEqual(len(fanarts[0].findall("thumb")), 2)

    def test_nfo_images_only_has_no_sidecars_and_versus_has_a_rival(self):
        by_key = {s["key"]: s for s in libraries.NFO_IMAGE_FIXTURES}
        self.assertEqual(by_key["nfo-images-only"]["sidecars"], ())
        versus = by_key["nfo-versus-sidecar"]
        sidecar_kinds = {kind for kind, _ in versus["sidecars"]}
        contested = [i for i in versus["images"] if i[1] in sidecar_kinds]
        self.assertTrue(contested)
        # The parser keeps the NFO's image — the conflict is between what it
        # kept and the file beside the item, not inside the NFO.
        self.assertTrue(all(i[4] is not None for i in contested))

    def test_every_dropped_image_says_so_on_its_face(self):
        for spec in libraries.NFO_IMAGE_FIXTURES:
            for _a, _k, role, label, expect in spec["images"]:
                if expect is None and spec["key"] == "nfo-images-only":
                    self.assertIn("never", label, role)


class TestTheParserRules(unittest.TestCase):
    def nfo(self, body):
        fd, path = tempfile.mkstemp(suffix=".nfo")
        with os.fdopen(fd, "w") as fh:
            fh.write(f"<movie>{body}</movie>")
        self.addCleanup(os.unlink, path)
        return path

    def test_a_relative_path_is_dropped(self):
        self.assertEqual(verify.nfo_images(self.nfo(
            '<thumb aspect="poster">poster.jpg</thumb>')), {})

    def test_a_file_uri_is_dropped(self):
        self.assertEqual(verify.nfo_images(self.nfo(
            '<thumb aspect="poster">file:///media/poster.jpg</thumb>')), {})

    def test_no_aspect_is_a_poster(self):
        self.assertEqual(verify.nfo_images(self.nfo(
            '<thumb>http://h/p.jpg</thumb>')), {"Primary": "http://h/p.jpg"})

    def test_an_unknown_aspect_is_a_poster_too(self):
        self.assertEqual(verify.nfo_images(self.nfo(
            '<thumb aspect="keyart">http://h/k.jpg</thumb>')),
            {"Primary": "http://h/k.jpg"})

    def test_art_means_clearart_only(self):
        self.assertEqual(verify.nfo_images(self.nfo(
            '<thumb aspect="clearart">http://h/c.png</thumb>')),
            {"Art": "http://h/c.png"})


class TestActorThumbs(unittest.TestCase):
    def test_each_actor_carries_its_thumb(self):
        fd, path = tempfile.mkstemp(suffix=".nfo")
        os.close(fd)
        self.addCleanup(os.unlink, path)
        urls = [f"http://h/a{i}.jpg" for i in range(libraries.ACTOR_THUMB_COUNT)]
        nfo.tvshow(path, key="k", title="T", plot="P", year=2020,
                   actor_thumbs=urls)
        actors = ET.parse(path).getroot().findall("actor")
        self.assertEqual([a.findtext("thumb") for a in actors], urls)

    def test_no_other_nfo_names_a_person_image(self):
        fd, path = tempfile.mkstemp(suffix=".nfo")
        os.close(fd)
        self.addCleanup(os.unlink, path)
        nfo.movie(path, key="k", title="T", plot="P", year=2020,
                  runtime_minutes=1)
        root = ET.parse(path).getroot()
        self.assertIsNone(root.find("actor/thumb"))
        self.assertIsNone(root.find("thumb"))
        self.assertIsNone(root.find("fanart"))


class TestOriginServesImages(unittest.TestCase):
    def test_images_have_an_image_content_type(self):
        """`ProviderManager.SaveImage` takes the MIME type from the response,
        so `application/octet-stream` would save an image under the wrong
        type rather than fail."""
        self.assertEqual(origin.CONTENT_TYPES[".jpg"], "image/jpeg")
        self.assertEqual(origin.CONTENT_TYPES[".png"], "image/png")

    def test_image_names_are_flat(self):
        name = origin.image_name("movie-x", "poster", "jpg")
        self.assertEqual(name, "nfo-movie-x-poster.jpg")
        self.assertNotIn("/", name)


if __name__ == "__main__":
    unittest.main()

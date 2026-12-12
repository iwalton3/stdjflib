"""Four film plots carry markdown, and it reaches the NFO as it was written."""

import os
import tempfile
import unittest
import xml.etree.ElementTree as ET

from stdjflib import libraries, nfo


class MarkdownPlotsTest(unittest.TestCase):
    def test_every_key_is_a_film_that_exists(self):
        self.assertLessEqual(set(libraries.MARKDOWN_PLOTS),
                             {key for key, *_rest in libraries.NAMING_CASES})

    def test_the_plot_keeps_its_line_breaks_and_angle_brackets(self):
        """The line breaks are the markdown, so an indenter that reflowed
        the element would leave a paragraph where a list was."""
        for key in libraries.MARKDOWN_PLOTS:
            with self.subTest(key), tempfile.TemporaryDirectory() as tmp:
                plot = libraries.with_markdown(key, "What it is for.")
                path = os.path.join(tmp, "movie.nfo")
                nfo.movie(path, key=key, title="T", plot=plot, year=2020,
                          runtime_minutes=1)
                read = ET.parse(path).getroot().findtext("plot")
                self.assertEqual(plot, read)
                self.assertTrue(read.startswith("What it is for.\n\n"))

    def test_the_rest_are_plain(self):
        self.assertEqual("P", libraries.with_markdown("multi-part", "P"))

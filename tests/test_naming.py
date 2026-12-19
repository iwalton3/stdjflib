"""Naming fixtures: every filename is held to the server's own parser.

A naming fixture is a filename and a claim about what Jellyfin makes of it.
Nothing at build time can check the claim — ffmpeg does not care what a file
is called — and the server answers silently: a spelling that fails to parse
is an unnumbered episode or a movie with a strange name, not an error. So the
parsers are restated here, a second time and by hand, from
`../jellyfin/Emby.Naming/`:

* `NamingOptions.EpisodeExpressions` and `MultipleEpisodeExpressions`, run
  the way `EpisodePathParser.Parse` runs them — in order, first success wins,
  then `FillAdditional` for the series name and the end of a range;
* `SeasonPathParser.GetSeasonNumberFromPath`;
* `CleanDateTimes` and `CleanStrings`, the way `VideoResolver.Resolve` runs
  them — year first, then every junk-token expression in turn;
* `Format3DParser`, `StubResolver`, the stacking rule and the episode
  version key, because each of those can quietly change what a fixture is.

The expected values live in the tables in `libraries.py`, written down as
intent. Nothing here calls back into the code that writes the files, so a
table and a parser that drifted apart fail here, not on a server.

The one deliberate change to the expressions is escaping `[][ ._-]` as
`[\\]\\[ ._-]`: .NET and Python both read a leading `]` in a class as a
literal, but Python warns about the unescaped `[`.
"""

import functools
import os
import re
import tempfile
import unittest
import xml.etree.ElementTree as ET

from stdjflib import generate, libraries, nfo, verify

_I = re.IGNORECASE


def _net(pattern: str) -> str:
    """.NET's `(?<name>` is Python's `(?P<name>`. Lookbehinds `(?<=`/`(?<!`
    are left alone because the next character is not a letter."""
    return re.sub(r"\(\?<([A-Za-z])", r"(?P<\1", pattern)


# --------------------------------------------------------------------------
# EpisodePathParser
# --------------------------------------------------------------------------

# (expression, IsNamed, IsOptimistic, SupportsAbsoluteEpisodeNumbers,
#  IsByDate), in NamingOptions order. `SupportsAbsoluteEpisodeNumbers`
# defaults to *true* in `EpisodeExpression`'s constructor; only one
# expression turns it off.
EPISODE_EXPRESSIONS = [
    (r".*(\\|\/)(?<seriesname>((?![Ss]([0-9]+)[\]\[ ._-]*[Ee]([0-9]+))[^\\\/])*)?[Ss](?<seasonnumber>[0-9]+)[\]\[ ._-]*[Ee](?<epnumber>[0-9]+)([^\\/]*)$", True, False, True, False),
    (r"[\._ -]()[Ee][Pp]_?([0-9]+)([^\\/]*)$", False, False, True, False),
    (r"[^\\/]*?()\.?[Ee]([0-9]+)\.([^\\/]*)$", False, False, True, False),
    (r"(?<year>[0-9]{4})[._ -](?<month>[0-9]{2})[._ -](?<day>[0-9]{2})", False, False, True, True),
    (r"(?<day>[0-9]{2})[._ -](?<month>[0-9]{2})[._ -](?<year>[0-9]{4})", False, False, True, True),
    (r".*[\\\/]((?<seriesname>[^\\/]+?)\s)?[Ss](?:eason)?\s*(?<seasonnumber>[0-9]+)\s+[Ee](?:pisode)?\s*(?<epnumber>[0-9]+).*$", True, False, True, False),
    (r".*[\\\/](?![Ee]pisode)(?![^\\\/]*[Ss][0-9]+[\]\[ ._-]*[Ee][0-9]+)(?<seriesname>[\w\s]+?)\s(?<epnumber>[0-9]{1,4})(-(?<endingepnumber>[0-9]{2,4}))*[^\\\/x]*$", True, False, True, False),
    (r"[\\\/\._ \[\(-]([0-9]+)x([0-9]+(?:(?:[a-i]|\.[1-9])(?![0-9]))?)([^\\\/]*)$", False, False, True, False),
    (r".*[\\\/]?.*?(\[.*?\])+.*?(?<seriesname>[-\w\s]+?)[\s_]*-[\s_]*(?<epnumber>[0-9]+).*$", True, False, True, False),
    (r".*[\\\/](?<seriesname>[^\\\/]+?)[\s_]+-[\s_]+(?<epnumber>[0-9]+)[\s_]*(?:\[.*?\]|\(.*?\))*[\s_]*(?:\.\w+)?$", True, False, True, False),
    (r"[\\/._ -](?<seriesname>(?![0-9]+[0-9][0-9])([^\\\/_])*)[\\\/._ -](?<seasonnumber>[0-9]+)(?<epnumber>[0-9][0-9](?:(?:[a-i]|\.[1-9])(?![0-9]))?)([._ -][^\\\/]*)$", True, True, False, False),
    (r"[\/._ -]p(?:ar)?t[_. -]()([ivx]+|[0-9]+)([._ -][^\/]*)$", False, False, True, False),
    (r"[Ee]pisode (?<epnumber>[0-9]+)(-(?<endingepnumber>[0-9]+))?[^\\\/]*$", True, False, True, False),
    (r".*(\\|\/)[sS]?(?<seasonnumber>[0-9]+)[xX](?<epnumber>[0-9]+)[^\\\/]*$", True, False, True, False),
    (r".*(\\|\/)[sS](?<seasonnumber>[0-9]+)[x,X]?[eE](?<epnumber>[0-9]+)[^\\\/]*$", True, False, True, False),
    (r".*(\\|\/)(?<seriesname>((?![sS]?[0-9]{1,4}[xX][0-9]{1,3})[^\\\/])*)?([sS]?(?<seasonnumber>[0-9]{1,4})[xX](?<epnumber>[0-9]+))[^\\\/]*$", True, False, True, False),
    (r".*(\\|\/)(?<seriesname>[^\\\/]*)[sS](?<seasonnumber>[0-9]{1,4})[xX\.]?[eE](?<epnumber>[0-9]+)[^\\\/]*$", True, False, True, False),
    (r".*[\\\/](?<epnumber>[0-9]+)(-(?<endingepnumber>[0-9]+))*\.\w+$", True, True, True, False),
    (r"([0-9]+)-([0-9]+)", False, False, True, False),
    (r".*(\\|\/)(?<epnumber>[0-9]{1,3})(-(?<endingepnumber>[0-9]{2,3}))*\s?-\s?[^\\\/]*$", True, True, True, False),
    (r".*(\\|\/)(?<epnumber>[0-9]{1,3})(-(?<endingepnumber>[0-9]{2,3}))*\.[^\\\/]+$", True, True, True, False),
    (r".*[\\\/][^\\\/]* - (?<epnumber>[0-9]{1,3})(-(?<endingepnumber>[0-9]{2,3}))*[^\\\/]*$", True, True, True, False),
    (r"[Ss]eason[\._ ](?<seasonnumber>[0-9]+)[\\\/](?<epnumber>[0-9]{1,3})([^\\\/]*)$", True, True, True, False),
    (r"(.*(\\|\/))*(?<seriesname>.+)\/[Ss](eason)?[\. _\-]*(?<seasonnumber>[0-9]+)", True, False, True, False),
    (r"(.*(\\|\/))*(?<seriesname>.+)[\. _\-]+[sS](eason)?[\. _\-]*(?<seasonnumber>[0-9]+)", True, False, True, False),
    (r"(?:\[(?:[^\]]+)\]\s*)?(?<seriesname>\[[^\]]+\]|[^[\]]+)\s*\[(?<epnumber>[0-9]+)\]", True, False, True, False),
]

# What each expression is for, by index, so a failure names the rule.
EXPRESSION_NAMES = {
    0: "Kodi SxxEyy", 1: "Kodi ep01", 2: "Kodi E01.", 3: "date y-m-d",
    4: "date d-m-y", 5: "Season X Episode Y", 6: "Foo Bar 889",
    7: "NxM", 8: "[group] Show - 01", 9: "Show - 101", 10: "optimistic 102",
    11: "part", 12: "Episode 16", 25: "anime [Show][21]",
}

MULTIPLE_EPISODE_EXPRESSIONS = [
    r".*(\\|\/)[sS]?(?<seasonnumber>[0-9]{1,4})[xX](?<epnumber>[0-9]{1,3})((-| - )[0-9]{1,4}[eExX](?<endingepnumber>[0-9]{1,3}))+[^\\\/]*$",
    r".*(\\|\/)[sS]?(?<seasonnumber>[0-9]{1,4})[xX](?<epnumber>[0-9]{1,3})((-| - )[0-9]{1,4}[xX][eE](?<endingepnumber>[0-9]{1,3}))+[^\\\/]*$",
    r".*(\\|\/)[sS]?(?<seasonnumber>[0-9]{1,4})[xX](?<epnumber>[0-9]{1,3})((-| - )?[xXeE](?<endingepnumber>[0-9]{1,3}))+[^\\\/]*$",
    r".*(\\|\/)[sS]?(?<seasonnumber>[0-9]{1,4})[xX](?<epnumber>[0-9]{1,3})(-[xE]?[eE]?(?<endingepnumber>[0-9]{1,3}))+[^\\\/]*$",
    r".*(\\|\/)(?<seriesname>((?![sS]?[0-9]{1,4}[xX][0-9]{1,3})[^\\\/])*)?([sS]?(?<seasonnumber>[0-9]{1,4})[xX](?<epnumber>[0-9]{1,3}))((-| - )[0-9]{1,4}[xXeE](?<endingepnumber>[0-9]{1,3}))+[^\\\/]*$",
    r".*(\\|\/)(?<seriesname>((?![sS]?[0-9]{1,4}[xX][0-9]{1,3})[^\\\/])*)?([sS]?(?<seasonnumber>[0-9]{1,4})[xX](?<epnumber>[0-9]{1,3}))((-| - )[0-9]{1,4}[xX][eE](?<endingepnumber>[0-9]{1,3}))+[^\\\/]*$",
    r".*(\\|\/)(?<seriesname>((?![sS]?[0-9]{1,4}[xX][0-9]{1,3})[^\\\/])*)?([sS]?(?<seasonnumber>[0-9]{1,4})[xX](?<epnumber>[0-9]{1,3}))((-| - )?[xXeE](?<endingepnumber>[0-9]{1,3}))+[^\\\/]*$",
    r".*(\\|\/)(?<seriesname>((?![sS]?[0-9]{1,4}[xX][0-9]{1,3})[^\\\/])*)?([sS]?(?<seasonnumber>[0-9]{1,4})[xX](?<epnumber>[0-9]{1,3}))(-[xX]?[eE]?(?<endingepnumber>[0-9]{1,3}))+[^\\\/]*$",
    r".*(\\|\/)(?<seriesname>[^\\\/]*)[sS](?<seasonnumber>[0-9]{1,4})[xX\.]?[eE](?<epnumber>[0-9]{1,3})((-| - )?[xXeE](?<endingepnumber>[0-9]{1,3}))+[^\\\/]*$",
    r".*(\\|\/)(?<seriesname>[^\\\/]*)[sS](?<seasonnumber>[0-9]{1,4})[xX\.]?[eE](?<epnumber>[0-9]{1,3})(-[xX]?[eE]?(?<endingepnumber>[0-9]{1,3}))+[^\\\/]*$",
]

# Every EpisodeExpression is compiled with RegexOptions.IgnoreCase.
_EPISODE = [(re.compile(_net(p), _I), named, opt, absolute, by_date)
            for p, named, opt, absolute, by_date in EPISODE_EXPRESSIONS]
_MULTIPLE = [(re.compile(_net(p), _I), True, False, True, False)
             for p in MULTIPLE_EPISODE_EXPRESSIONS]


def _int(text):
    try:
        return int(text)
    except (TypeError, ValueError):
        return None


def _parse_one(name: str, expression) -> dict:
    """`EpisodePathParser.Parse(string, EpisodeExpression)`."""
    return dict(_parse_one_cached(name, expression))


@functools.lru_cache(maxsize=None)
def _parse_one_cached(name: str, expression) -> dict:
    rx, named, _opt, _absolute, by_date = expression
    if by_date:
        name = name.replace("_", "-")
    result = {"success": False, "season": None, "episode": None,
              "end": None, "series": None, "by_date": False}
    match = rx.search(name)
    # `match.Groups.Count >= 3`; .NET counts group 0, Python does not.
    if not match or len(match.groups()) + 1 < 3:
        return result
    if by_date:
        # Success whether or not the date parses ("TODO: Only consider
        # success if date successfully parsed?").
        result["success"] = True
    elif named:
        groups = match.groupdict()
        result["season"] = _int(groups.get("seasonnumber"))
        result["episode"] = _int(groups.get("epnumber"))
        if groups.get("endingepnumber") is not None:
            after = match.end("endingepnumber")
            if after >= len(name) or name[after] not in "0123456789iIpP":
                end = _int(groups["endingepnumber"])
                if (end is not None and result["episode"] is not None
                        and end >= result["episode"]):
                    result["end"] = end
        result["series"] = groups.get("seriesname") or ""
        result["success"] = result["episode"] is not None
    else:
        result["season"] = _int(match.group(1))
        result["episode"] = _int(match.group(2))
        result["success"] = result["episode"] is not None
    season = result["season"]
    if season is not None and (200 <= season < 1928 or season > 2500):
        result["success"] = False
    result["by_date"] = by_date
    return result


def parse_episode(path: str, absolute: bool | None = None,
                  optimistic: bool | None = None) -> dict | None:
    """`EpisodePathParser.Parse(path, isDirectory: false, ...)`, with the
    index of the expression that answered. None where nothing parses.

    Cached, and a copy returned: the `[group] Show - 01` expression
    backtracks for about a second on a bracketed name it does not match,
    in .NET as well as here, and the tests ask about the same paths often.
    """
    got = _parse_episode(path, absolute, optimistic)
    return dict(got) if got is not None else None


@functools.lru_cache(maxsize=None)
def _parse_episode(path, absolute, optimistic):
    found = None
    for index, expression in enumerate(_EPISODE):
        if absolute is not None and expression[3] != absolute:
            continue
        if optimistic is not None and expression[2] != optimistic:
            continue
        got = _parse_one(path, expression)
        if got["success"]:
            found = dict(got, expression=index)
            break
    if found is None:
        return None
    # FillAdditional.
    extra = list(_MULTIPLE)
    if not found["series"]:
        extra = [e for e in _EPISODE if e[1]] + extra
    for expression in extra:
        got = _parse_one(path, expression)
        if not got["success"]:
            continue
        if not found["series"]:
            found["series"] = got["series"]
        if (found["end"] is None and got["end"] is not None
                and found["episode"] is not None
                and got["end"] >= found["episode"]):
            found["end"] = got["end"]
        if found["series"] and (found["episode"] is None
                                or found["end"] is not None):
            break
    return found


def version_key(path: str) -> str | None:
    """`VideoListResolver.GetEpisodeVersionKey`: optimistic expressions are
    not consulted, and an episode with no season has no key."""
    got = parse_episode(path, optimistic=False)
    if got is None or got["by_date"]:
        return None
    if got["season"] is None or got["episode"] is None:
        return None
    return f"S{got['season']}E{got['episode']}"


# --------------------------------------------------------------------------
# SeasonPathParser
# --------------------------------------------------------------------------

_SEASON_KEYWORDS = (
    "시즌|シーズン|сезон"
    "|season|sæson|saison|staffel|series|stagione|säsong|seizoen|seasong"
    "|sezon|sezona|sezóna|sezonul|série|séria|serie|seria|temporada|kausi")
_SEASON_PREFIX = re.compile(r"[sS](\d{1,4})(?!\d|[eE]\d)(?=\.|_|-|\[|\]|\s|$)")
_SEASON_CLEAN = re.compile(r"[ ._\-\[\]]")
_SEASON_PRE = re.compile(
    r"^\s*((?P<seasonnumber>(?>\d+))(?:st|nd|rd|th|\.)*(?!\s*[Ee]\d+))\s*(?:"
    + _SEASON_KEYWORDS + r")\s*(?P<rightpart>.*)$", _I)
_SEASON_POST = re.compile(
    r"^\s*(?:" + _SEASON_KEYWORDS
    + r")\s*(?P<seasonnumber>\d+?)(?=\d{3,4}p|[^\d]|$)(?!\s*[Ee]\d)(?P<rightpart>.*)$",
    _I)


def season_of_folder(folder: str, series_folder: str) -> int | None:
    """`SeasonPathParser.Parse(path, parent, supportSpecialAliases: true,
    supportNumericSeasonFolders: true)` — what `SeasonResolver` calls."""
    match = _SEASON_PREFIX.search(folder)
    if match:
        return int(match.group(1))
    name = _SEASON_CLEAN.sub("", folder)
    parent = _SEASON_CLEAN.sub("", series_folder)
    if parent:
        name = re.sub(re.escape(parent), "", name, flags=_I)
    if name.lower() in ("specials", "extras"):
        return 0
    if re.fullmatch(r"\s*[+-]?\d+\s*", name):
        return int(name)
    match = _SEASON_PRE.match(name) or _SEASON_POST.match(name)
    if match and match.group("seasonnumber"):
        return int(match.group("seasonnumber"))
    return None


# --------------------------------------------------------------------------
# VideoResolver: CleanDateTimes, then CleanStrings
# --------------------------------------------------------------------------

CLEAN_DATE_TIMES = [
    r"(.+[^_\,\.\(\)\[\]\-])[_\.\(\)\[\]\-](19[0-9]{2}|20[0-9]{2})(?![0-9]+|\W[0-9]{2}\W[0-9]{2})([ _\,\.\(\)\[\]\-][^0-9]|).*(19[0-9]{2}|20[0-9]{2})*",
    r"(.+[^_\,\.\(\)\[\]\-])[ _\.\(\)\[\]\-]+(19[0-9]{2}|20[0-9]{2})(?![0-9]+|\W[0-9]{2}\W[0-9]{2})([ _\,\.\(\)\[\]\-][^0-9]|).*(19[0-9]{2}|20[0-9]{2})*",
]
CLEAN_STRINGS = [
    r"^\s*(?<cleaned>.+?)[ _\,\.\(\)\[\]\-](3d|sbs|tab|hsbs|htab|mvc|HDR|HDC|UHD|UltraHD|4k|ac3|dts|custom|dc|divx|divx5|dsr|dsrip|dutch|dvd|dvdrip|dvdscr|dvdscreener|screener|dvdivx|cam|fragment|fs|hdtv|hdrip|hdtvrip|internal|limited|multi|subs|ntsc|ogg|ogm|pal|pdtv|proper|repack|rerip|retail|cd[1-9]|r5|bd5|bd|se|svcd|swedish|german|read.nfo|nfofix|unrated|ws|web-dl|telesync|ts|telecine|tc|brrip|bdrip|480p|480i|576p|576i|720p|720i|1080p|1080i|2160p|hrhd|hrhdtv|hddvd|bluray|blu-ray|x264|x265|h264|h265|xvid|xvidvd|xxx|www.www|AAC|DTS)(?=[ _\,\.\(\)\[\]\-]|$)",
    r"^\s*(?<cleaned>.+?)((\s*\[[^\]]+\]\s*)+)(\.[^\s]+)?$",
    r"^\s*(?<cleaned>.+?)\WE[0-9]+(-|~)E?[0-9]+(\W|$)",
    r"^\s*\[[^\]]+\](?!\.\w+$)\s*(?<cleaned>.+)",
    r"^\s*(?<cleaned>.+?)\s+-\s+[0-9]+\s*$",
    r"^\s*(?<cleaned>.+?)(([-._ ](trailer|sample))|-(scene|clip|behindthescenes|deleted|deletedscene|featurette|short|interview|other|extra))$",
]
_DATES = [re.compile(p, _I) for p in CLEAN_DATE_TIMES]
_CLEANS = [re.compile(_net(p), _I) for p in CLEAN_STRINGS]


def clean_name(stem: str) -> tuple[str, int | None]:
    """`VideoResolver.Resolve(..., parseName: true)`'s name and year."""
    name, year = stem, None
    for rx in _DATES:
        match = rx.search(name)
        # `Groups.Count == 5 && Groups[1].Success && Groups[2].Success`.
        if (match and len(match.groups()) + 1 == 5
                and match.group(1) is not None and match.group(2) is not None):
            name, year = match.group(1).rstrip(), int(match.group(2))
            break
    # Every CleanStrings expression in turn, each on the last one's output.
    for rx in _CLEANS:
        match = rx.search(name)
        if match and match.group("cleaned") is not None:
            name = match.group("cleaned").strip()
    return name, year


# --------------------------------------------------------------------------
# Format3DParser, StubResolver, StackResolver
# --------------------------------------------------------------------------

# VideoFlagDelimiters, plus the space `Format3DParser.Parse` adds. Not `/`:
# the whole path is one string to it.
_FLAG_DELIMITERS = "()-._[] "
# (preceding token, token), in NamingOptions order.
FORMAT_3D_RULES = [
    ("3d", "hsbs"), ("3d", "sbs"), ("3d", "htab"), ("3d", "tab"),
    (None, "fsbs"), (None, "hsbs"), (None, "sbs"), (None, "ftab"),
    (None, "htab"), (None, "tab"), (None, "sbs3d"), (None, "mvc"),
]
# BaseVideoResolver.Set3DFormat.
VIDEO_3D_FORMAT = {
    "fsbs": "FullSideBySide", "ftab": "FullTopAndBottom",
    "hsbs": "HalfSideBySide", "htab": "HalfTopAndBottom",
    "sbs": "HalfSideBySide", "sbs3d": "HalfSideBySide",
    "tab": "HalfTopAndBottom", "mvc": "MVC",
}


def format_3d(path: str) -> str | None:
    tokens = re.split("[" + re.escape(_FLAG_DELIMITERS) + "]", path)
    for before, token in FORMAT_3D_RULES:
        found_prefix = before is None
        for piece in tokens:
            if not found_prefix:
                found_prefix = piece.lower() == before
                continue
            if piece.lower() == token:
                return VIDEO_3D_FORMAT[token]
    return None


# NamingOptions.StubTypes: (stub type, token).
STUB_TYPES = [
    ("dvd", "dvd"), ("hddvd", "hddvd"), ("bluray", "bluray"),
    ("bluray", "brrip"), ("bluray", "bd25"), ("bluray", "bd50"),
    ("vhs", "vhs"), ("tv", "HDTV"), ("tv", "PDTV"), ("tv", "DSR"),
]


def stub_type(path: str) -> tuple[bool, str | None]:
    """`StubResolver.TryResolveFile`: (is a stub, its type)."""
    stem, ext = os.path.splitext(path)
    if ext.lower() != ".disc":
        return False, None
    token = os.path.splitext(stem)[1].lstrip(".")
    for kind, rule in STUB_TYPES:
        if token.lower() == rule.lower():
            return True, kind
    return True, None


def video_type_of_stub(kind: str | None) -> str:
    """`BaseVideoResolver.SetVideoType` for a stub."""
    return {"dvd": "Dvd", "bluray": "BluRay"}.get(kind, "VideoFile")


_STACK = re.compile(
    r"^(?P<filename>.*?)(?:(?<=[\]\)\}])|[ _.-]+)[\(\[]?(?P<parttype>cd|dvd|part|pt|dis[ck])[ _.-]*(?P<number>[0-9]+)[\)\]]?(?:\.[^.]+)?$",
    _I)


def stacks(names: list[str]) -> dict:
    """`StackResolver.Resolve` with the numeric rule: stack name -> parts,
    only where two or more parts of one type agree."""
    found: dict = {}
    for name in names:
        match = _STACK.match(name)
        if not match:
            continue
        entry = found.setdefault(match.group("filename"),
                                 {"type": match.group("parttype").lower(),
                                  "parts": []})
        if entry["parts"] and entry["type"] != match.group("parttype").lower():
            continue
        entry["parts"].append(name)
    return {k: v["parts"] for k, v in found.items() if len(v["parts"]) > 1}


# --------------------------------------------------------------------------
# The fixtures
# --------------------------------------------------------------------------

ROOTS = ("/media/Shows", "/srv/library/Shows")


def _show(key: str) -> dict:
    return next(s for s in libraries.SHOWS if s["key"] == key)


def _show_dir(root: str, key: str) -> str:
    show = _show(key)
    return f"{root}/{show['title']} ({show['year']})"


class TheRestatementIsHonest(unittest.TestCase):
    """The restated parsers against answers from the server's own test suite
    (`tests/Jellyfin.Naming.Tests/`), so a mistake in restating them shows up
    here rather than as a fixture that looks wrong."""

    def test_known_episode_answers(self):
        cases = [
            ("/server/anything_s01e02.mp4", 1, 2, None),
            ("/server/anything_1x02.mp4", 1, 2, None),
            ("/server/The Walking Dead 4x01.mp4", 4, 1, None),
            ("/server/Foo - S04E011-E012.mp4", 4, 11, 12),
            ("/server/[HorribleSubs] Hunter X Hunter - 136 [720p].mkv",
             None, 136, None),
        ]
        for path, season, episode, end in cases:
            got = parse_episode(path)
            self.assertIsNotNone(got, path)
            self.assertEqual((season, episode, end),
                             (got["season"], got["episode"], got["end"]), path)

    def test_known_season_folders(self):
        for folder, want in [("Season 1", 1), ("Season 02", 2), ("S3", 3),
                             ("Specials", 0), ("2", 2), ("Staffel 4", 4)]:
            self.assertEqual(want, season_of_folder(folder, "Show"), folder)

    def test_known_movie_names(self):
        for stem, want in [
            ("Super movie 480p", ("Super movie", None)),
            ("Super movie(2009)", ("Super movie", 2009)),
            ("Super movie.2009.1080p", ("Super movie", 2009)),
        ]:
            self.assertEqual(want, clean_name(stem), stem)


class EpisodeSpellingsTest(unittest.TestCase):
    """`Many Spellings Show`: one season folder, every episode a different
    spelling, and the NFOs carrying no numbers."""

    def _path(self, root, stem):
        title = _show("spellings-show")["title"]
        return (f"{_show_dir(root, 'spellings-show')}/Season 01/"
                f"{stem.format(show=title)}.mkv")

    def test_every_spelling_parses_as_its_row_says(self):
        for root in ROOTS:
            for stem, season, first, last in libraries.EPISODE_SPELLINGS:
                with self.subTest(stem=stem, root=root):
                    got = parse_episode(self._path(root, stem))
                    self.assertIsNotNone(got, "parses as nothing at all")
                    self.assertFalse(got["by_date"])
                    self.assertEqual((season, first, last),
                                     (got["season"], got["episode"],
                                      got["end"]))

    def test_the_folder_fills_in_every_missing_season(self):
        """`FillMissingEpisodeNumbersFromPath` falls back to the season
        folder's number only when the parse left the season empty; the folder
        is `Season 01`, so every episode is in season 1 (measured, all sixteen)."""
        show = _show("spellings-show")
        self.assertEqual(1, season_of_folder(
            "Season 01", f"{show['title']} ({show['year']})"))
        for stem, season, _first, _last in libraries.EPISODE_SPELLINGS:
            self.assertIn(season, (None, 1), stem)

    def test_the_season_has_no_holes_and_no_duplicates(self):
        covered = []
        for _stem, _season, first, last in libraries.EPISODE_SPELLINGS:
            covered += range(first, (last or first) + 1)
        self.assertEqual(list(range(1, len(covered) + 1)), sorted(covered))

    def test_the_spellings_reach_many_different_expressions(self):
        """The point of the show. Fourteen rows answered by two expressions
        would be fourteen copies of one test."""
        used = {parse_episode(self._path(ROOTS[0], stem))["expression"]
                for stem, *_ in libraries.EPISODE_SPELLINGS}
        self.assertGreaterEqual(len(used), 9,
                                [EXPRESSION_NAMES.get(i, i) for i in used])

    def test_nothing_in_the_folder_stacks(self):
        """`StackResolver` runs before any episode parsing, and two `part`
        files of one name would become one item with two parts. One `part`
        and one `pt` is safe because the part *types* differ."""
        title = _show("spellings-show")["title"]
        names = [stem.format(show=title) + ".mkv"
                 for stem, *_ in libraries.EPISODE_SPELLINGS]
        self.assertEqual({}, stacks(names))

    def test_two_parts_of_one_type_would_stack(self):
        title = _show("spellings-show")["title"]
        self.assertTrue(stacks([f"{title}.part.1.mkv", f"{title}.part.2.mkv"]))

    def test_no_two_files_are_grouped_as_versions(self):
        """`GetEpisodesGroupedByVersion` merges files that share a season and
        episode key; a collision would delete an episode."""
        keys = [version_key(self._path(ROOTS[0], stem))
                for stem, *_ in libraries.EPISODE_SPELLINGS]
        real = [k for k in keys if k]
        self.assertEqual(len(real), len(set(real)), keys)

    def test_the_spellings_that_were_dropped_still_fail(self):
        """Why the table does not have them. If one starts parsing, the
        server changed and the show can take it back."""
        title = _show("spellings-show")["title"]
        base = f"{_show_dir(ROOTS[0], 'spellings-show')}/Season 01/"
        # `pt1`: the part expression wants a delimiter between `pt` and the
        # number, and nothing else reads it.
        self.assertIsNone(parse_episode(f"{base}{title} pt1.mkv"))
        # A Roman part matches the part expression and then fails its
        # integer parse, so nothing numbers it.
        self.assertIsNone(parse_episode(f"{base}{title}.part.ii.mkv"))

    def test_a_show_named_episode_switches_off_an_expression(self):
        """Why the show is not called "Episode Spellings Show": the
        `Foo Bar 889` expression refuses any name starting with "Episode",
        so the title alone would change which rule answers."""
        self.assertEqual(10, parse_episode(
            "/media/Shows/x/Season 01/Episode Spellings Show 118.mkv")
            ["expression"])
        self.assertEqual(6, parse_episode(
            "/media/Shows/x/Season 01/Spellings Show 118.mkv")["expression"])


class SeasonFolderSpellingsTest(unittest.TestCase):

    def test_every_folder_parses_to_its_season(self):
        series = os.path.basename(_show_dir("", "season-folders-show"))
        for folder, want in libraries.SEASON_FOLDER_SPELLINGS:
            with self.subTest(folder=folder):
                self.assertEqual(want, season_of_folder(folder, series))

    def test_the_folders_are_all_different_spellings(self):
        folders = [f for f, _ in libraries.SEASON_FOLDER_SPELLINGS]
        self.assertEqual(len(folders), len({f.lower() for f in folders}))
        self.assertTrue(any(f.islower() for f in folders))
        self.assertTrue(any(re.fullmatch(r"S\d+", f) for f in folders))

    def test_the_episode_names_carry_no_season(self):
        """Or the file would answer for the folder."""
        show = _show("season-folders-show")
        for root in ROOTS:
            for folder, _season in libraries.SEASON_FOLDER_SPELLINGS:
                for ep in range(1, libraries.SEASON_FOLDER_EPISODES + 1):
                    title = libraries.EPISODE_TITLES[ep - 1]
                    path = (f"{_show_dir(root, 'season-folders-show')}/"
                            f"{folder}/{show['title']} - Episode {ep} - "
                            f"{title}.mkv")
                    got = parse_episode(path)
                    self.assertIsNotNone(got, path)
                    self.assertEqual((None, ep, None),
                                     (got["season"], got["episode"],
                                      got["end"]), path)


class AnimeShowTest(unittest.TestCase):

    def test_every_name_parses_to_its_absolute_number(self):
        title = _show("anime-show")["title"]
        for root in ROOTS:
            for stem, ep in libraries.ANIME_EPISODES:
                path = (f"{_show_dir(root, 'anime-show')}/"
                        f"{stem.format(show=title)}.mkv")
                with self.subTest(path=path):
                    got = parse_episode(path)
                    self.assertIsNotNone(got)
                    self.assertEqual((None, ep, None),
                                     (got["season"], got["episode"],
                                      got["end"]))

    def test_both_bracket_spellings_are_present(self):
        title = _show("anime-show")["title"]
        used = {parse_episode(f"/media/Shows/x/{stem.format(show=title)}.mkv")
                ["expression"] for stem, _ in libraries.ANIME_EPISODES}
        self.assertEqual({8, 25}, used)

    def test_numbers_run_straight_through(self):
        numbers = [ep for _, ep in libraries.ANIME_EPISODES]
        self.assertEqual(list(range(1, len(numbers) + 1)), numbers)


class ReleaseNamesTest(unittest.TestCase):

    def test_every_loose_name_parses_as_its_row_says(self):
        for row in libraries.RELEASE_NAMES:
            if row["folder"]:
                continue
            with self.subTest(file=row["file"]):
                stem = os.path.splitext(row["file"])[0]
                self.assertEqual((row["name"], row["year"]), clean_name(stem))

    def test_a_movie_in_its_own_folder_is_named_after_the_folder(self):
        """`MovieResolver.FindMovie`: `movie.Name = Path.GetFileName(
        ContainingFolderPath)`, uncleaned. The year is still the file's."""
        rows = [r for r in libraries.RELEASE_NAMES if r["folder"]]
        self.assertTrue(rows)
        for row in rows:
            self.assertEqual(row["folder"], row["name"])
            self.assertEqual(row["year"],
                             clean_name(os.path.splitext(row["file"])[0])[1])

    def test_the_trap_is_cut_at_the_junk_token_in_its_title(self):
        row = next(r for r in libraries.RELEASE_NAMES
                   if r["key"] == "release-junk-in-title")
        self.assertIn("DVD", row["file"])
        self.assertEqual("The", clean_name(os.path.splitext(row["file"])[0])[0])

    def test_the_plans_proper_example_is_the_same_trap(self):
        """Why the no-year row is not the plan's `A.Proper.Movie.2019...`:
        the year cuts every tag after it, and `proper` in the *title* is a
        junk token, so it comes back as "A" — a second copy of the trap."""
        self.assertEqual(("A", 2019),
                         clean_name("A.Proper.Movie.2019.PROPER.REPACK.WEB-DL"))

    def test_the_no_year_row_is_cleaned_by_clean_strings_alone(self):
        row = next(r for r in libraries.RELEASE_NAMES
                   if r["key"] == "release-no-year")
        stem = os.path.splitext(row["file"])[0]
        self.assertFalse(any(rx.search(stem) for rx in _DATES))
        self.assertNotEqual(stem, clean_name(stem)[0])

    def test_nothing_in_the_movies_root_stacks(self):
        names = [r["file"] for r in libraries.RELEASE_NAMES if not r["folder"]]
        names += [r["file"] for r in libraries.STEREO_MOVIES]
        names += [libraries.disc_stub_name(t, n)
                  for t, n, *_ in libraries.DISC_STUBS]
        self.assertEqual({}, stacks(names))


class StereoTest(unittest.TestCase):

    def test_every_file_parses_to_its_format(self):
        for row in libraries.STEREO_MOVIES:
            with self.subTest(file=row["file"]):
                self.assertEqual(row["format3d"],
                                 format_3d(f"/media/Movies/{row['file']}"))

    def test_the_tokens_do_not_leak_into_the_name(self):
        for row in libraries.STEREO_MOVIES:
            stem = os.path.splitext(row["file"])[0]
            self.assertEqual((row["file"].split(" (")[0], 2020),
                             clean_name(stem), row["file"])

    def test_both_spellings_and_all_four_layouts_are_covered(self):
        formats = {r["format3d"] for r in libraries.STEREO_MOVIES}
        self.assertTrue({"HalfSideBySide", "FullSideBySide",
                         "HalfTopAndBottom", "FullTopAndBottom"} <= formats)
        tagged = [r["file"] for r in libraries.STEREO_MOVIES if r["format3d"]]
        self.assertTrue(any(".3d." in f for f in tagged))
        self.assertTrue(any(".3d." not in f for f in tagged))

    def test_mk3d_is_not_a_3d_token(self):
        self.assertIsNone(format_3d("/media/Movies/Anything (2020).mk3d"))

    def test_the_reported_format_is_the_filenames_then_the_probes(self):
        """`FFProbeVideoInfo`: `Video3DFormat ??= mediaInfo.Video3DFormat`,
        and `ProbeResultNormalizer` sets that to FullSideBySide for a
        `stereo_mode` of exactly `left_right` and for nothing else. Measured:
        the hsbs file, tagged left_right, stays HalfSideBySide; the tokenless
        `.mk3d`, packed half-width, comes back FullSideBySide."""
        for row in libraries.STEREO_MOVIES:
            with self.subTest(file=row["file"]):
                probe = ("FullSideBySide"
                         if generate.STEREO_MODES[row["layout"]] == "left_right"
                         else None)
                self.assertEqual(row["format3d"] or probe,
                                 row.get("reported", row["format3d"]))
        mk3d = next(r for r in libraries.STEREO_MOVIES
                    if r["file"].endswith(".mk3d"))
        self.assertEqual("hsbs", mk3d["layout"],
                         "the .mk3d is the case where the probe's label is "
                         "wrong; packed full-width it would be right and "
                         "test nothing")

    def test_the_packed_frame_is_the_layouts_shape(self):
        w, h = libraries.STEREO_EYE
        self.assertEqual((2 * w, h), libraries.stereo_frame("fsbs"))
        self.assertEqual((w, 2 * h), libraries.stereo_frame("ftab"))
        self.assertEqual((w, h), libraries.stereo_frame("hsbs"))


class DiscStubTest(unittest.TestCase):

    def test_every_stub_type_entry_has_a_stub(self):
        tokens = {t.lower() for t, *_ in libraries.DISC_STUBS if t}
        self.assertEqual({rule.lower() for _, rule in STUB_TYPES}, tokens)

    def test_every_stub_resolves_as_its_row_says(self):
        for token, title, kind, video_type in libraries.DISC_STUBS:
            name = libraries.disc_stub_name(token, title)
            with self.subTest(name=name):
                self.assertEqual((True, kind), stub_type(name))
                self.assertEqual(video_type, video_type_of_stub(kind))
                self.assertEqual((title, 2020),
                                 clean_name(os.path.splitext(name)[0]))

    def test_the_contents_are_a_discstub(self):
        root = ET.fromstring(libraries.disc_stub_xml("A Title", "dvd"))
        self.assertEqual("discstub", root.tag)
        self.assertEqual("A Title", root.findtext("title"))


# --------------------------------------------------------------------------
# The NFOs must not answer for the path
# --------------------------------------------------------------------------

# Every `case` in `BaseNfoParser` that sets Name or ProductionYear, plus the
# two a client shows in the name's place.
NAME_AND_YEAR_CASES = {"name", "title", "localtitle", "originaltitle",
                       "sorttitle", "year", "aired", "formed", "premiered",
                       "releasedate"}
# `EpisodeNfoParser`'s cases for IndexNumber, ParentIndexNumber and
# IndexNumberEnd.
EPISODE_NUMBER_CASES = {"season", "episode", "episodenumberend"}
# `SeasonNfoParser`'s IndexNumber, and the two names.
SEASON_NUMBER_CASES = {"seasonnumber", "title", "seasonname"}


class NfoMaskingTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def _read(self, name):
        return ET.parse(os.path.join(self.dir, name)).getroot()

    def test_a_path_named_movie_sets_neither_name_nor_year(self):
        nfo.movie(os.path.join(self.dir, "m.nfo"), key="k", title="T",
                  plot="P.", year=2020, runtime_minutes=1, sort_title="S",
                  path_named=True)
        root = self._read("m.nfo")
        self.assertEqual(set(), {c.tag for c in root} & NAME_AND_YEAR_CASES)
        self.assertEqual("true", root.findtext("lockdata"))

    def test_an_ordinary_movie_still_does(self):
        nfo.movie(os.path.join(self.dir, "m.nfo"), key="k", title="T",
                  plot="P.", year=2020, runtime_minutes=1)
        self.assertEqual("T", self._read("m.nfo").findtext("title"))

    def test_a_path_numbered_episode_carries_no_numbers(self):
        nfo.episode(os.path.join(self.dir, "e.nfo"), key="k", title="T",
                    plot="P.", season_no=1, episode_no=9, end_episode=10,
                    aired="2020-01-01", runtime_minutes=1, numbers=False)
        root = self._read("e.nfo")
        self.assertEqual(set(), {c.tag for c in root} & EPISODE_NUMBER_CASES)
        self.assertEqual("true", root.findtext("lockdata"))

    def test_a_path_numbered_season_carries_no_number_or_name(self):
        nfo.season(os.path.join(self.dir, "s.nfo"), key="k", title=None,
                   plot="P.", number=None, year=2020)
        root = self._read("s.nfo")
        self.assertEqual(set(), {c.tag for c in root} & SEASON_NUMBER_CASES)
        self.assertEqual("true", root.findtext("lockdata"))

    def test_the_writers_lists_cover_the_parsers_cases(self):
        """The writer's lists are what the manifest hands to `verify`."""
        self.assertTrue({"title", "originaltitle", "sorttitle", "year",
                         "premiered"} <= set(nfo.PATH_NAMED_MOVIE_FIELDS))
        self.assertEqual(EPISODE_NUMBER_CASES,
                         set(nfo.PATH_NUMBERED_EPISODE_FIELDS))
        self.assertEqual(SEASON_NUMBER_CASES,
                         set(nfo.PATH_NUMBERED_SEASON_FIELDS))


class VerifyNamingTest(unittest.TestCase):
    """`verify.check_naming` must notice an NFO that answers for the path,
    and a stub that is not one."""

    class _Report:
        def __init__(self):
            self.problems, self.notes = [], []

    class _Cfg:
        ffprobe = "ffprobe"

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def _check(self, items):
        report = self._Report()
        verify.check_naming({"items": items}, self._Cfg(), report)
        return report.problems

    def _movie_nfo(self, path_named):
        path = os.path.join(self.dir, "m.nfo")
        nfo.movie(path, key="k", title="T", plot="P.", year=2020,
                  runtime_minutes=1, path_named=path_named)
        return {"key": "k", "path": path, "nfo": path,
                "nfo_omits": list(nfo.PATH_NAMED_MOVIE_FIELDS)}

    def test_a_clean_nfo_passes(self):
        self.assertEqual([], self._check([self._movie_nfo(True)]))

    def test_a_title_creeping_back_is_caught(self):
        problems = self._check([self._movie_nfo(False)])
        self.assertEqual(1, len(problems))
        self.assertIn("title", problems[0])

    def test_a_stub_with_the_wrong_token_is_caught(self):
        path = os.path.join(self.dir, libraries.disc_stub_name("vhs", "X"))
        with open(path, "wb") as fh:
            fh.write(libraries.disc_stub_xml("X", "vhs"))
        self.assertEqual([], self._check(
            [{"key": "s", "path": path, "stub": {"token": "vhs"}}]))
        self.assertEqual(1, len(self._check(
            [{"key": "s", "path": path, "stub": {"token": "dvd"}}])))


if __name__ == "__main__":
    unittest.main()

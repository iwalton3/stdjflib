"""Check a built library against what it claims to be.

This is the part that makes the library trustworthy rather than merely present.
ffmpeg exits 0 on a surprising number of partial failures, so "the build
succeeded" is not evidence that a file has the streams its recipe describes.
Every generated file is probed and compared against its recipe: codec,
resolution, pixel format, channel counts, track counts and chapter counts.

A mismatch here means the library is lying about itself, which is worse than a
missing file — a client tested against it would be tested against the wrong
thing.
"""

from __future__ import annotations

import concurrent.futures as futures
import dataclasses
import json
import math
import os

from . import artwork, config, ff, origin, recipes, strm

# Beyond this many artwork files in one library, only a sample is probed. A
# bulk library is thousands of images of half a dozen shapes, and probing all
# of them costs minutes to learn what the first hundred already said. What
# was skipped is printed rather than passed over in silence.
ARTWORK_SAMPLE = 120

# ffmpeg names encoders and codecs differently; probing reports the codec.
CODEC_OF = {
    "libx264": "h264", "libx265": "hevc", "libsvtav1": "av1",
    "libvpx-vp9": "vp9", "libtheora": "theora", "libxvid": "mpeg4",
    "flv": "flv1", "prores_ks": "prores", "libmp3lame": "mp3",
    "libopus": "opus", "libvorbis": "vorbis", "dca": "dts",
    "libfdk_aac": "aac",
}


def codec_of(encoder: str) -> str:
    return CODEC_OF.get(encoder, encoder)


def _check_recipe(rec, path: str, cfg) -> list[str]:
    if rec.broken == "zero":
        if not os.path.exists(path):
            return [f"{rec.key}: missing"]
        if os.path.getsize(path) != 0:
            return [f"{rec.key}: expected a zero-byte file"]
        return []
    if rec.broken == "truncate":
        # Deliberately damaged; existence is all that can be asserted.
        return [] if os.path.exists(path) else [f"{rec.key}: missing"]

    if not os.path.exists(path):
        return [f"{rec.key}: missing ({path})"]

    data = ff.probe(path, cfg.ffprobe)
    if not data:
        return [f"{rec.key}: unreadable by ffprobe"]

    issues = []
    streams = data.get("streams", [])
    video = [s for s in streams if s.get("codec_type") == "video"
             and s.get("disposition", {}).get("attached_pic") != 1]
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    subs = [s for s in streams if s.get("codec_type") == "subtitle"]

    if rec.video:
        if not video:
            issues.append(f"{rec.key}: no video stream")
        else:
            v = video[0]
            want = codec_of(rec.video.encoder)
            # A hardware encode is a different encoder for the same codec, so
            # the codec still has to match even when the build used NVENC.
            if v.get("codec_name") != want:
                issues.append(f"{rec.key}: video is {v.get('codec_name')}, "
                              f"expected {want}")
            if (v.get("width"), v.get("height")) != (rec.video.width,
                                                     rec.video.height):
                issues.append(
                    f"{rec.key}: {v.get('width')}x{v.get('height')}, "
                    f"expected {rec.video.width}x{rec.video.height}")
            if rec.video.sar and v.get("sample_aspect_ratio") not in (
                    rec.video.sar, rec.video.sar.replace(":", "/")):
                issues.append(f"{rec.key}: SAR is {v.get('sample_aspect_ratio')}, "
                              f"expected {rec.video.sar}")
    elif video:
        issues.append(f"{rec.key}: has a video stream but should not")

    from .generate import embedded_audios, sidecar_expectations

    muxed = embedded_audios(rec)
    if len(audio) != len(muxed):
        issues.append(f"{rec.key}: {len(audio)} audio tracks, "
                      f"expected {len(muxed)}")
    for i, want in enumerate(muxed):
        if i >= len(audio):
            break
        got = audio[i]
        if got.get("codec_name") != codec_of(want.encoder):
            issues.append(f"{rec.key}: audio {i} is {got.get('codec_name')}, "
                          f"expected {codec_of(want.encoder)}")
        if got.get("channels") != want.channels:
            issues.append(f"{rec.key}: audio {i} has {got.get('channels')} "
                          f"channels, expected {want.channels}")

    embedded = [s for s in rec.subs if not s.external]
    if len(subs) != len(embedded):
        issues.append(f"{rec.key}: {len(subs)} subtitle tracks, "
                      f"expected {len(embedded)}")

    if rec.chapters and len(data.get("chapters", [])) != rec.chapters:
        issues.append(f"{rec.key}: {len(data.get('chapters', []))} chapters, "
                      f"expected {rec.chapters}")

    for side, kind, want_codecs in sidecar_expectations(rec, path):
        name = os.path.basename(side)
        if not os.path.exists(side):
            issues.append(f"{rec.key}: sidecar {name} missing")
            continue
        got = [s.get("codec_name")
               for s in ff.probe(side, cfg.ffprobe).get("streams", [])
               if s.get("codec_type") == kind]
        if tuple(got) != want_codecs:
            issues.append(f"{rec.key}: sidecar {name} has {got}, "
                          f"expected {list(want_codecs)}")

    return issues


def _artwork_kind(name: str) -> str | None:
    """Which image type a filename claims to be, or None if it is not artwork.

    Names, not folders: the same `poster.jpg` rule has to work for an item in
    its own folder, for `<film>-poster.jpg` beside a loose file and for
    `season01-poster.jpg` up in the series folder.
    """
    stem, ext = os.path.splitext(name.lower())
    if ext not in (".jpg", ".png"):
        return None
    for kind, spelling in _ARTWORK_STEMS:
        if stem == spelling or stem.endswith("-" + spelling):
            return kind
    return None


# Every spelling `artwork.py` writes, mapped back to the shape it should be.
# Spelled out rather than derived from that module's three naming tables,
# because those are keyed the other way and collide when inverted — and a
# check that inherits its expectations from the thing it is checking is not a
# check. Longest first: `clearart` must not be read as `art`.
_ARTWORK_STEMS = (
    ("art", "clearart"),
    ("thumb", "landscape"),
    ("backdrop", "backdrop"),
    ("backdrop", "fanart"),
    ("banner", "banner"),
    ("poster", "poster"),
    ("square", "folder"),
    ("square", "cover"),
    ("thumb", "thumb"),
    ("logo", "logo"),
    ("disc", "disc"),
)


def _check_artwork(path: str, kind: str, cfg) -> list[str]:
    """Probe one image and compare its shape against the type it claims to be.

    The shape is the whole point. A client rounds a row's median aspect ratio
    onto 2:3, 16:9 or 1:1 and lays every card in the row out from it, so a
    poster that is secretly 16:9 does not look wrong on its own — it quietly
    reshapes the row it is in, and the layout bug you were hunting hides
    behind it.
    """
    data = ff.probe(path, cfg.ffprobe)
    if not data:
        return [f"{path}: unreadable"]
    streams = [s for s in data.get("streams", []) if s.get("width")]
    if not streams:
        return [f"{path}: no image stream"]
    width, height = streams[0]["width"], streams[0]["height"]
    if not height:
        return [f"{path}: zero height"]
    want = artwork.SPECS[kind].aspect
    got = width / height
    # 1% — enough for rounding at these sizes, nowhere near the tolerance
    # jellyfin-web snaps with, which would let a 4:3 pass as 16:9.
    if abs(got - want) > want * 0.01:
        return [f"{path}: {width}x{height} is {got:.2f}:1, but a "
                f"{kind} is {artwork.SPECS[kind].ratio} ({want:.2f}:1)"]
    return []


def check_artwork(cfg, libraries, report) -> int:
    """Probe the artwork under each library folder. Returns how many it read."""
    targets: list[tuple[str, str]] = []
    for library in libraries:
        found = []
        for folder, _dirs, files in os.walk(cfg.path(library)):
            for name in files:
                kind = _artwork_kind(name)
                if kind:
                    found.append((os.path.join(folder, name), kind))
        found.sort()
        if len(found) > ARTWORK_SAMPLE:
            step = len(found) // ARTWORK_SAMPLE
            report.notes.append(
                f"{library}: {ARTWORK_SAMPLE} of {len(found)} images probed, "
                f"1 in {step}")
            found = found[::step][:ARTWORK_SAMPLE]
        targets += found

    if not targets:
        return 0
    with futures.ThreadPoolExecutor(cfg.workers * 2) as pool:
        for issues in pool.map(lambda t: _check_artwork(t[0], t[1], cfg),
                               targets):
            report.problems.extend(issues)
    return len(targets)


def check_streams(root: str, manifest, report) -> int:
    """Re-read every `.strm` and compare it against the URL the build recorded.

    Not a tautology, because the two ends do different work: the build writes
    a whole file — comment header, blank lines, an indented URL, decoy lines
    below it — and `strm.first_line` is an independent restatement of
    `ProbeProvider.FetchShortcutInfo` that has to pick the same one line back
    out of it. A stream file that got truncated, re-encoded or edited into
    something Jellyfin would read differently fails here.
    """
    base = manifest.get("stream_origin") or ""
    served = set(origin.Origin(root).files()) if base else set()
    wanted = set()

    checked = 0
    rejected = []
    for item in manifest.get("items", []):
        want = item.get("stream")
        if not want:
            continue
        checked += 1
        got = strm.first_line(item["path"])
        if got is None:
            report.problems.append(
                f"{item['key']}: .strm holds no URL line ({item['path']})")
        elif got != want:
            report.problems.append(
                f"{item['key']}: .strm points at {got!r}, expected {want!r}")
        elif not strm.is_remote(got):
            rejected.append(item["key"])
        elif base and got.startswith(base + "/"):
            # A local-origin fixture. Unlike the archive.org ones, whether it
            # would 404 is knowable without the network, so it is checked
            # rather than assumed.
            name = got[len(base) + 1:]
            wanted.add(name)
            if name not in served:
                report.problems.append(
                    f"{item['key']}: names {name} on the local origin, but "
                    f"no such file is there to serve")

    # And the other way. An origin clip nobody points at is build time spent
    # on something no fixture can reach, which nothing else would notice.
    for extra in sorted(served - wanted):
        report.notes.append(
            f"the local origin serves {extra}, which no stream file names")
    if rejected:
        # These are the fixtures Jellyfin is supposed to refuse. Named rather
        # than passed over, so "the library contains a stream file the server
        # will not play" reads as intended rather than as a fault nobody
        # noticed.
        report.notes.append(
            f"{len(rejected)} stream file(s) deliberately name something "
            f"Jellyfin refuses: " + ", ".join(sorted(rejected)))
    return checked


def check_box_sets(manifest, report) -> int:
    """Re-read every `collection.xml` and resolve its members the way the
    server would.

    A collection is the one fixture here whose content is entirely references,
    so nothing else notices when it breaks. Every failure mode is silent on
    the server: a member path that resolves nowhere is dropped by
    `BaseItem.GetLinkedChild` with a log line nobody reads, and the item still
    resolves, still has a name and still draws its artwork — it is simply one
    row short, which looks exactly like a collection that was meant to be that
    size.

    Checking it here is the only place it *is* noticed, because the server
    never persists these members at all: they live on the in-memory item until
    the next restart, and `ChildCount` reports 0 even while they are there.
    See `boxsets.py` for the measurement.

    The paths are resolved here exactly as `FileSystem.MakeAbsolutePath` does
    it — joined onto the collection's own folder — which is also what proves
    they stayed relative. An absolute path would still verify on this machine
    and be empty inside a container.
    """
    from . import boxsets

    checked = 0
    for item in manifest.get("items", []):
        want = item.get("members")
        if want is None:
            continue
        checked += 1
        path = os.path.join(item["path"], boxsets.FILENAME)
        if not os.path.exists(path):
            report.problems.append(
                f"{item['key']}: no {boxsets.FILENAME} ({item['path']})")
            continue

        broken = item.get("unresolvable") or []
        got = boxsets.read_members(path)
        if got != want + broken:
            report.problems.append(
                f"{item['key']}: {boxsets.FILENAME} lists {got}, the manifest "
                f"recorded {want + broken}")
            continue

        for member in got:
            resolves = os.path.exists(os.path.join(item["path"], member))
            if os.path.isabs(member):
                report.problems.append(
                    f"{item['key']}: member {member!r} is an absolute path — "
                    f"it resolves here and nowhere the library is mounted "
                    f"somewhere else, and an unresolved member is dropped "
                    f"silently")
            elif member in broken:
                # The one member that is *meant* to name nothing. Checked in
                # the other direction: a file appearing at that path would
                # quietly convert the fixture into an ordinary collection and
                # the version difference it exists to show would go with it.
                if resolves:
                    report.problems.append(
                        f"{item['key']}: member {member!r} is supposed to "
                        f"resolve to nothing and something is there")
            elif not resolves:
                report.problems.append(
                    f"{item['key']}: member {member!r} resolves to nothing, "
                    f"so the collection is short an item on 12.0 and "
                    f"eventually right on 10.11")

        if broken:
            report.notes.append(
                f"{item['key']}: {len(broken)} member(s) deliberately name a "
                f"file that does not exist, so this collection is one short "
                f"of its list on purpose")
    return checked


def check_books(manifest, report) -> int:
    """Re-read the books whose whole point is a number the server will report.

    None of them is checkable by probing with ffmpeg — a PDF, an EPUB and a
    comic archive are not media. So the files are re-read here:

    * a PDF's **page count**, because Jellyfin stores `pageCount * 10000` as
      `RunTimeTicks` and that number is the only thing a client can read back
      off a book. Counted by walking the page objects in the file, which is a
      second statement of the format rather than a call back into the writer —
      a check that inherits its expectations from the thing it checks is not a
      check.
    * a comic archive's **entry count and cover**, because the server counts
      every non-directory entry as a page (so a `ComicInfo.xml` inside one
      inflates it, deliberately) and picks the cover by two rules that a
      renamed or reordered entry silently changes. An archive whose pages
      sorted differently after a rebuild would still open, still show a cover,
      and no longer be testing what it says it tests.
    * a long EPUB's **spine length and navigation document**, because that is
      the whole of what makes it a reader fixture rather than another
      resolver one. An EPUB 3 must declare a manifest item with
      `properties="nav"`; Jellyfin does not care — `EpubProvider` reads
      `dc:title` and stops — so an invalid file resolves, displays and passes
      every other check here while giving a client nothing to page through.
      Nothing but this notices.
    """
    from . import books

    checked = 0
    for item in manifest.get("items", []):
        path = item["path"]
        want_pages = item.get("pages")
        if want_pages is not None:
            checked += 1
            got = books.pdf_page_count(path)
            if got is None:
                report.problems.append(
                    f"{item['key']}: not a readable PDF ({path})")
            elif got != want_pages:
                report.problems.append(
                    f"{item['key']}: PDF has {got} pages, expected "
                    f"{want_pages} — a server would report "
                    f"RunTimeTicks {got * 10000}")

        archive = item.get("archive")
        if archive:
            checked += 1
            names = books.archive_entries(path)
            if names is None:
                report.problems.append(
                    f"{item['key']}: unreadable archive ({path})")
                continue
            if len(names) != archive["entries"]:
                report.problems.append(
                    f"{item['key']}: {len(names)} archive entries, expected "
                    f"{archive['entries']} — the server counts every one of "
                    f"them as a page")
            cover = books.archive_cover(names)
            if cover != archive["cover"]:
                report.problems.append(
                    f"{item['key']}: the server would take {cover!r} as the "
                    f"cover, expected {archive['cover']!r}")

        epub = item.get("epub")
        if epub:
            checked += 1
            got = books.epub_structure(path)
            if got is None:
                report.problems.append(
                    f"{item['key']}: unreadable EPUB ({path})")
                continue
            if got["title"] != epub["title"]:
                report.problems.append(
                    f"{item['key']}: EPUB dc:title is {got['title']!r}, "
                    f"expected {epub['title']!r} — this is the name the "
                    f"server will show, whatever the filename parses to")
            if got["spine"] != epub["spine"]:
                report.problems.append(
                    f"{item['key']}: EPUB spine has {got['spine']} items, "
                    f"expected {epub['spine']} — a reader can only page "
                    f"through what is in the spine")
            if got["version"] != epub["version"]:
                report.problems.append(
                    f"{item['key']}: EPUB package version is "
                    f"{got['version']!r}, expected {epub['version']!r} — "
                    f"which dialect this file is in decides which half of "
                    f"OpfReader it can reach")
            # Which table of contents a file must carry is the dialect's, not
            # a preference: EPUB 3 wants a nav document, EPUB 2 an NCX, and
            # epub.js has a separate parser for each.
            wanted = epub["contents"]
            if not got[wanted]:
                report.problems.append(
                    f"{item['key']}: EPUB declares no {wanted}, so it has no "
                    f"table of contents a client can draw"
                    + (" and is not a valid EPUB 3" if wanted == "nav" else ""))
            if epub["version"] == "3.0" and not got["modified"]:
                report.problems.append(
                    f"{item['key']}: EPUB has no dcterms:modified, which "
                    f"EPUB 3 requires")
            if bool(got["cover"]) != bool(epub["cover"]):
                report.problems.append(
                    f"{item['key']}: EPUB cover is {got['cover']!r}, expected "
                    f"{'one' if epub['cover'] else 'none'} — no artwork is "
                    f"drawn beside a book, so what the OPF declares is the "
                    f"only image the item can ever have")
    return checked


# --------------------------------------------------------------------------
# Music
# --------------------------------------------------------------------------

# The server's rules for music folders, restated from Emby.Naming rather than
# imported from the builder that laid the folders out. NamingOptions'
# `ArtistSubfolders` and `AlbumStackingPrefixes`, verbatim.
_ARTIST_SUBFOLDERS = frozenset((
    "albums", "broadcasts", "bootlegs", "compilations", "dj-mixes", "eps",
    "live", "mixtapes", "others", "remixes", "singles", "soundtracks",
    "spokenwords", "streets"))
_ALBUM_STACKING_PREFIXES = ("cd", "digital media", "disc", "disk", "vol",
                            "volume", "part", "act")

# The part of `AudioFileExtensions` this library ever writes. `.cue` is on the
# server's list — which is why a folder holding nothing but a cue sheet is
# music to it — and `.tta` is not.
_AUDIO_EXTENSIONS = frozenset((
    ".flac", ".mp3", ".opus", ".m4a", ".wav", ".aiff", ".wma", ".wv", ".ogg",
    ".mka", ".cue", ".strm"))


def is_multipart_folder(name: str) -> bool:
    """`AlbumParser.IsMultiPart`: does this folder name read as one disc?

    Runs of `-`, `.`, `(`, `)` and whitespace become one space; then, for
    each prefix, the rest after it is trimmed and its first space-separated
    word must parse as an integer. So `Vol. 1` is `Vol 1` and matches, `CD1`
    matches with nothing between, and `Disc One` does not.
    """
    import re

    text = re.sub(r"[-.()\s]+", " ", name).lstrip()
    for prefix in _ALBUM_STACKING_PREFIXES:
        if not text.lower().startswith(prefix):
            continue
        word = text[len(prefix):].strip().split(" ")[0]
        # .NET int.TryParse with InvariantCulture: optional sign, digits.
        if re.fullmatch(r"[+-]?\d+", word):
            return True
    return False


def _has_audio(folder: str) -> bool:
    try:
        return any(os.path.splitext(n)[1].lower() in _AUDIO_EXTENSIONS
                   for n in os.listdir(folder)
                   if os.path.isfile(os.path.join(folder, n)))
    except OSError:
        return False


def _subdirs(folder: str) -> list[str]:
    try:
        return sorted(n for n in os.listdir(folder)
                      if os.path.isdir(os.path.join(folder, n)))
    except OSError:
        return []


def _shape_problems(key: str, folder: str, shape: str) -> list[str]:
    """Does this folder still have the shape its fixture depends on?"""
    subs = _subdirs(folder)
    with_music = [d for d in subs if _has_audio(os.path.join(folder, d))]
    files = [n for n in os.listdir(folder)
             if os.path.isfile(os.path.join(folder, n))]
    audio = [n for n in files
             if os.path.splitext(n)[1].lower() in _AUDIO_EXTENSIONS]
    if shape == "discs":
        if audio:
            return [f"{key}: audio loose in a multi-disc album folder, so "
                    f"its disc folders are never looked at"]
        if not with_music:
            return [f"{key}: no disc folders holding music"]
        bad = [d for d in with_music if not is_multipart_folder(d)]
        if bad:
            return [f"{key}: {bad} is not a disc folder to the server, so "
                    f"this album splits in two"]
    elif shape == "split":
        if not any(not is_multipart_folder(d) for d in with_music):
            return [f"{key}: every subfolder reads as a disc, so the control "
                    f"would resolve as one album and control nothing"]
    elif shape == "artist-subfolders":
        bad = [d for d in subs if d.lower() not in _ARTIST_SUBFOLDERS]
        if bad or not subs:
            return [f"{key}: {bad or 'nothing'} is not in ArtistSubfolders"]
    elif shape == "unlisted-subfolder":
        if not subs or any(d.lower() in _ARTIST_SUBFOLDERS for d in subs):
            return [f"{key}: the control's subfolder is in ArtistSubfolders"]
    elif shape == "one-file-with-cue":
        cues = [n for n in audio if n.lower().endswith(".cue")]
        rest = [n for n in audio if not n.lower().endswith(".cue")]
        if len(cues) != 1 or len(rest) != 1:
            return [f"{key}: expected one audio file and one cue sheet, "
                    f"found {sorted(audio)}"]
    elif shape == "cue-only":
        if not audio or any(not n.lower().endswith(".cue") for n in audio):
            return [f"{key}: expected a cue sheet and no audio, found "
                    f"{sorted(audio)}"]
    else:
        return [f"{key}: unknown shape {shape!r}"]
    return []


def replaygain_value(tag: str | None) -> float | None:
    """`AudioFileProber`'s reading of a REPLAYGAIN_*_GAIN value.

    A trailing `dB` is removed in any case, the rest is parsed as an
    invariant-culture float, and a non-finite result is thrown away.
    """
    if tag is None:
        return None
    text = tag.strip()
    if text.lower().endswith("db"):
        text = text[:-2].strip()
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def measure_loudness(path: str, cfg) -> float | None:
    """Integrated loudness by ffmpeg's ebur128 filter, in LUFS."""
    import re

    try:
        err = ff.run([cfg.ffmpeg, "-hide_banner", "-nostdin", "-i", path,
                      "-map", "0:a:0", "-af", "ebur128=framelog=quiet",
                      "-f", "null", "-"], timeout=120)
    except (ff.FFmpegError, OSError):
        return None
    found = re.findall(r"I:\s+(-?[\d.]+) LUFS", err)
    return float(found[-1]) if found else None


# How far a re-measured tone may sit from where the tags assume it is. Lossy
# MP3 and Opus move a pure tone by a tenth of a dB or two; ebur128 reports to
# a tenth.
LOUDNESS_TOLERANCE = 0.5
REPLAYGAIN_REFERENCE_LUFS = -18.0


def _check_track(item: dict, cfg) -> list[str]:
    key, path, want = item["key"], item["path"], item["audio"]
    if not os.path.exists(path):
        return []    # reported as missing by the general pass
    data = ff.probe(path, cfg.ffprobe)
    streams = [s for s in data.get("streams", [])
               if s.get("codec_type") == "audio"]
    if not streams:
        return [f"{key}: no audio stream ({path})"]
    s = streams[0]
    issues = []
    if want.get("codec") and s.get("codec_name") != codec_of(want["codec"]):
        issues.append(f"{key}: codec is {s.get('codec_name')}, expected "
                      f"{codec_of(want['codec'])}")
    if "sample_rate" in want and int(s.get("sample_rate") or 0) != want["sample_rate"]:
        issues.append(f"{key}: {s.get('sample_rate')} Hz, expected "
                      f"{want['sample_rate']}")
    if "bits" in want:
        got = int(s.get("bits_per_raw_sample") or 0) or int(
            s.get("bits_per_sample") or 0)
        if got != want["bits"]:
            issues.append(f"{key}: {got}-bit, expected {want['bits']}")

    tags = {}
    tags.update(data.get("format", {}).get("tags", {}))
    tags.update(s.get("tags", {}))
    for name, value in (want.get("tags") or {}).items():
        # The key exactly as spelled: the server looks it up case-sensitively.
        if tags.get(name) != value:
            issues.append(f"{key}: tag {name} is {tags.get(name)!r}, "
                          f"expected {value!r}")
    lowered = {k.lower() for k in tags}
    for name in want.get("absent") or []:
        if name.lower() in lowered:
            issues.append(f"{key}: carries {name}, which this fixture exists "
                          f"to leave out")

    if "lufs" in want:
        got = measure_loudness(path, cfg)
        if got is None:
            issues.append(f"{key}: ebur128 measured nothing")
        elif abs(got - want["lufs"]) > LOUDNESS_TOLERANCE:
            issues.append(f"{key}: measures {got} LUFS, expected "
                          f"{want['lufs']} — its gain tags no longer level it")
        else:
            gain = replaygain_value(tags.get("REPLAYGAIN_TRACK_GAIN"))
            if gain is not None and abs(got + gain - REPLAYGAIN_REFERENCE_LUFS) \
                    > LOUDNESS_TOLERANCE:
                issues.append(
                    f"{key}: {got} LUFS with a {gain:+.2f} dB gain plays at "
                    f"{got + gain:.1f}, not {REPLAYGAIN_REFERENCE_LUFS}")
    return issues


def check_music(cfg, manifest, report) -> int:
    """Re-probe the music fixtures, and re-walk the folders whose layout is
    the fixture.

    A track is checked for what the build declared about it: codec, sample
    rate, bit depth, the tags a parser has to find and the ones it must not,
    and — for the levelled ReplayGain tones — the loudness, measured, so a
    gain tag that no longer levels its track is caught here rather than by
    ear. A folder is checked against the server's own folder rules, restated
    above, because a renamed disc folder still resolves; it just resolves as
    something else.
    """
    items = manifest.get("items", [])
    tracks = [i for i in items if i.get("audio")]
    checked = 0
    with futures.ThreadPoolExecutor(cfg.workers) as pool:
        for issues in pool.map(lambda i: _check_track(i, cfg), tracks):
            checked += 1
            report.problems.extend(issues)
    for item in items:
        if item.get("shape") and os.path.isdir(item["path"]):
            checked += 1
            report.problems.extend(
                _shape_problems(item["key"], item["path"], item["shape"]))
    return checked


@dataclasses.dataclass
class Report:
    """What a verify run found.

    Notes are kept apart from problems because they decide the exit code, and
    a sampled bulk library or a hardware-encoded build is not a fault — a
    `build && verify` that failed on either would be a broken gate, not a
    strict one.
    """

    files: int = 0
    images: int = 0
    streams: int = 0
    books: int = 0
    box_sets: int = 0
    music: int = 0
    problems: list = dataclasses.field(default_factory=list)
    notes: list = dataclasses.field(default_factory=list)


def run(cfg) -> Report:
    """Verify the library at cfg.root."""
    report = Report()
    manifest_path = cfg.path(config.MANIFEST)
    if not os.path.exists(manifest_path):
        report.problems.append(
            f"no manifest at {manifest_path} — was this built by stdjflib?")
        return report
    with open(manifest_path, encoding="utf-8") as fh:
        manifest = json.load(fh)

    problems = report.problems
    if manifest.get("build_version") != config.BUILD_VERSION:
        problems.append(
            f"manifest was written by build version "
            f"{manifest.get('build_version')}, this is {config.BUILD_VERSION} "
            f"— rebuild before trusting the result")
    if manifest.get("hwaccel"):
        report.notes.append(
            f"built with {manifest['hwaccel']} hardware encoding, so it is "
            f"not byte-identical to a software build")

    by_key = {r.key: r for r in recipes.all_recipes()}
    paths = {i["key"]: i["path"] for i in manifest.get("items", [])}

    targets = [(by_key[k], p) for k, p in paths.items() if k in by_key]
    checked = 0
    with futures.ThreadPoolExecutor(cfg.workers) as pool:
        for issues in pool.map(lambda t: _check_recipe(t[0], t[1], cfg), targets):
            checked += 1
            problems.extend(issues)

    # Everything the manifest lists should still be on disk, recipe or not.
    # Pooled because a bulk build puts thousands of entries here and these are
    # latency-bound stat calls, usually over a network filesystem.
    listed = manifest.get("items", [])
    with futures.ThreadPoolExecutor(cfg.workers * 4) as pool:
        present = list(pool.map(lambda i: os.path.exists(i["path"]), listed))
    problems += [f"{item['key']}: missing ({item['path']})"
                 for item, ok in zip(listed, present) if not ok]

    # The artwork is checked against the manifest's library list rather than
    # this invocation's: `verify` is usually run without the --bulk the build
    # had, and a library that is on disk should be checked whether or not
    # today's arguments would have produced it.
    report.images = check_artwork(
        cfg, manifest.get("libraries") or cfg.libraries(), report)
    report.streams = check_streams(cfg.root, manifest, report)
    report.books = check_books(manifest, report)
    report.box_sets = check_box_sets(manifest, report)
    report.music = check_music(cfg, manifest, report)
    report.files = checked
    return report

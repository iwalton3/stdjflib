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


def check_naming(manifest, cfg, report) -> int:
    """Re-check the fixtures whose subject is a *filename*.

    Nothing about a naming fixture can be probed, and the server's parse is
    not something a file can be checked against offline. What can go wrong on
    this side, silently, is three things:

    * **The NFO answers for the path.** A `<title>`, `<year>`, `<season>` or
      `<episode>` that creeps back into one of these NFOs makes the fixture
      pass whatever the filename says — an EPUB's `dc:title` once hid a whole
      filename fixture exactly that way. So every NFO the manifest marks with
      `nfo_omits` is re-read, must still say `lockdata`, and must carry none
      of the fields it promised to leave out.
    * **A 3D frame that is not packed as named.** Re-probed for the packed
      frame size, and for Matroska's StereoMode where the container has one.
    * **A disc stub that is not one.** It must still be a `.disc` with the
      token the manifest recorded, and must not have become media.
    """
    import xml.etree.ElementTree as ET

    checked = 0
    for item in manifest.get("items", []):
        omits = item.get("nfo_omits")
        if omits:
            checked += 1
            path = item.get("nfo") or ""
            try:
                root = ET.parse(path).getroot()
            except (OSError, ET.ParseError):
                report.problems.append(
                    f"{item['key']}: no readable NFO at {path}")
                continue
            if (root.findtext("lockdata") or "").strip() != "true":
                report.problems.append(
                    f"{item['key']}: NFO does not set lockdata — the server "
                    f"would look this item up on the internet by whatever "
                    f"name it parsed")
            present = [tag for tag in omits if root.find(tag) is not None]
            if present:
                report.problems.append(
                    f"{item['key']}: NFO carries {present}, which answer what "
                    f"the filename is supposed to — the fixture would pass "
                    f"whatever the name parsed to")

        stereo = item.get("stereo")
        if stereo:
            checked += 1
            data = ff.probe(item["path"], cfg.ffprobe)
            video = [s for s in data.get("streams", [])
                     if s.get("codec_type") == "video"]
            if not video:
                report.problems.append(f"{item['key']}: no video stream")
                continue
            v = video[0]
            if (v.get("width"), v.get("height")) != (stereo["width"],
                                                     stereo["height"]):
                report.problems.append(
                    f"{item['key']}: frame is {v.get('width')}x"
                    f"{v.get('height')}, a {stereo['layout']} packing of this "
                    f"library's eye is {stereo['width']}x{stereo['height']}")
            fmt = (data.get("format") or {}).get("format_name") or ""
            if "matroska" in fmt:
                mode = (v.get("tags") or {}).get("stereo_mode")
                if mode != stereo["mode"]:
                    report.problems.append(
                        f"{item['key']}: StereoMode is {mode!r}, expected "
                        f"{stereo['mode']!r} for {stereo['layout']}")

        stub = item.get("stub")
        if stub is not None:
            checked += 1
            path = item["path"]
            stem, ext = os.path.splitext(path)
            # `StubResolver`'s token: the extension of the name without
            # `.disc`, restated rather than imported.
            token = os.path.splitext(stem)[1].lstrip(".") or None
            if ext.lower() != ".disc":
                report.problems.append(
                    f"{item['key']}: a stub must end in .disc ({path})")
            elif token != stub["token"]:
                report.problems.append(
                    f"{item['key']}: stub token is {token!r}, expected "
                    f"{stub['token']!r}")
            else:
                try:
                    with open(path, "rb") as fh:
                        head = fh.read(256)
                except OSError:
                    head = b""
                if b"<discstub>" not in head:
                    report.problems.append(
                        f"{item['key']}: not a <discstub> — a stub is a "
                        f"placeholder, and media under that name is a "
                        f"different fixture")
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
    naming: int = 0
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
    report.naming = check_naming(manifest, cfg, report)
    report.files = checked
    return report

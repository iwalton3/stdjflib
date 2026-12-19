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
import subprocess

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
    # A size is a claim the probe cannot see, and for these the size is the
    # fixture: one byte short and the server takes a different branch.
    if rec.min_bytes and os.path.getsize(path) < rec.min_bytes:
        return [f"{rec.key}: {os.path.getsize(path)} bytes, expected at least "
                f"{rec.min_bytes}"]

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
            issues += [f"{rec.key}: {msg}"
                       for msg in check_video_stream(rec, v, path, cfg)]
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


# --------------------------------------------------------------------------
# Video stream properties
# --------------------------------------------------------------------------

#: The display matrix ffmpeg writes for each (rotation, mirrored) a recipe
#: can ask for, as the four 16.16 entries of the 2x2 part (a, b, c, d) in
#: units. Measured, not derived: written down here rather than computed from
#: the angle, because "the angle" is exactly what loses the mirror. ffprobe's
#: own `rotation` reduces a pure mirror to -180, the same number as a
#: 180-degree turn; only the matrix tells them apart.
_DISPLAY_MATRICES = {
    (90, False): (0, -1, 1, 0),
    (180, False): (-1, 0, 0, -1),
    (270, False): (0, 1, -1, 0),
    (0, True): (-1, 0, 0, 1),
}

#: And the `rotation` ffprobe — and so the server's `MediaStream.Rotation` —
#: reports for each. Note the mirror.
_PROBED_ROTATION = {(90, False): 90, (180, False): -180, (270, False): -90,
                    (0, True): -180}

_MP4_FAMILY = {"mp4", "mov", "m4v", "3gp"}


def _side(stream: dict, kind: str) -> dict | None:
    for d in stream.get("side_data_list", []) or []:
        if d.get("side_data_type") == kind:
            return d
    return None


def _matrix(text: str) -> tuple[int, ...]:
    """ffprobe's hexdump-style display matrix, as its 2x2 part, in units."""
    nums = []
    for line in text.strip().splitlines():
        nums += [int(x) for x in line.split(":", 1)[1].split()]
    if len(nums) < 5:
        return ()
    return tuple(round(n / 65536) for n in (nums[0], nums[1], nums[3], nums[4]))


def _tag(stream: dict, field: str) -> str | None:
    value = stream.get(field)
    return None if value in (None, "", "unknown") else value


def check_video_stream(rec, v: dict, path: str, cfg) -> list[str]:
    """Everything a `Video` claims about its stream beyond codec and size.

    Each property is read back off the file, because each was learned the
    hard way to be something ffmpeg can silently not do: the ProRes recipe
    asked for yuv420p and got yuv422p10le, `-color_primaries` from a
    filtergraph is dropped without a word, autorotate bakes a display matrix
    into the pixels and deletes it, and `testsrc2` rounds an odd size down.
    """
    want = rec.video
    out = []
    if v.get("pix_fmt") != want.expected_pix_fmt:
        out.append(f"pix_fmt is {v.get('pix_fmt')}, expected "
                   f"{want.expected_pix_fmt}")
    if want.probed_profile and v.get("profile") != want.probed_profile:
        out.append(f"profile is {v.get('profile')!r}, expected "
                   f"{want.probed_profile!r}")
    if want.pix_fmt.startswith("yuva") and not (
            v.get("pix_fmt") or "").startswith("yuva"):
        # WebM keeps VP9's alpha outside the pixel format; the track tag is
        # the only trace of it a demuxer exposes.
        if (v.get("tags") or {}).get("alpha_mode") != "1":
            out.append("alpha was asked for and the stream carries none")

    if want.color_range and v.get("color_range") != want.color_range:
        out.append(f"color_range is {v.get('color_range')}, expected "
                   f"{want.color_range}")
    color = want.expected_color
    if color is not None:
        got = (_tag(v, "color_primaries"), _tag(v, "color_transfer"),
               _tag(v, "color_space"))
        expected = (color.primaries, color.transfer, color.matrix)
        if got != expected:
            out.append(f"colour (primaries, transfer, matrix) is {got}, "
                       f"expected {expected}")

    dm = _side(v, "Display Matrix")
    turn = (want.rotation % 360, want.hflip)
    if turn == (0, False):
        if dm:
            out.append(f"has a display matrix (rotation {dm.get('rotation')}) "
                       f"and should not")
    elif not dm:
        out.append("no display matrix — autorotate baked it into the "
                   "pixels, or it was never written")
    else:
        got = _matrix(dm.get("displaymatrix", ""))
        if got != _DISPLAY_MATRICES[turn]:
            out.append(f"display matrix is {got}, expected "
                       f"{_DISPLAY_MATRICES[turn]}")
        if dm.get("rotation") != _PROBED_ROTATION[turn]:
            out.append(f"probed rotation is {dm.get('rotation')}, expected "
                       f"{_PROBED_ROTATION[turn]}")

    if want.vfr:
        out += _check_vfr(rec, v, path, cfg)
    if want.gop:
        keys = [i for i, (_pts, key) in enumerate(_packets(path, cfg)) if key]
        gaps = [b - a for a, b in zip(keys, keys[1:])]
        if not gaps or any(g != want.gop for g in gaps):
            out.append(f"keyframe intervals are {gaps}, expected every "
                       f"{want.gop} frames")
    if want.open_gop is not None:
        # HEVC nal_unit_type 21 is CRA, the open-GOP random access point.
        nals = {val for name, val in _trace(path, cfg, 150)
                if name == "nal_unit_type"}
        if want.open_gop and "21" not in nals:
            out.append(f"open GOP asked for and no CRA picture found "
                       f"(NAL types {sorted(nals)})")
        if not want.open_gop and "21" in nals:
            out.append("closed GOP asked for and a CRA picture is present")
    if want.monochrome:
        idc = [val for name, val in _trace(path, cfg, 1)
               if name == "chroma_format_idc"]
        if idc[:1] != ["0"]:
            out.append(f"chroma_format_idc is {idc[:1]}, expected 0 (4:0:0)")
    if not want.cues:
        ids = mkv_segment_children(path)
        if ids is None:
            out.append("not a readable Matroska file")
        elif _CUES in ids:
            out.append("still has a Cues element")
        elif _CLUSTER not in ids:
            out.append("no clusters found — the EBML walk went wrong")
    if want.hdr in ("hdr10", "hdr10-bare"):
        kinds = _first_frame_side_data(path, cfg)
        static = {"Mastering display metadata", "Content light level metadata"}
        if want.hdr == "hdr10" and not static <= kinds:
            out.append(f"HDR10 without its static metadata: {sorted(kinds)}")
        if want.hdr == "hdr10-bare" and static & kinds:
            out.append(f"bare HDR10 carries {sorted(static & kinds)}")
    return out


def _check_vfr(rec, v: dict, path: str, cfg) -> list[str]:
    """Count the frames in each segment's window against that segment's rate.

    Not a header comparison alone, because the header is the thing that can
    lie: Matroska reports this file as constant 24 fps.
    """
    out = []
    rates = rec.video.vfr
    seg = rec.duration / len(rates)
    pts = sorted(p for p, _key in _packets(path, cfg))
    for n, rate in enumerate(rates):
        got = sum(1 for p in pts if n * seg - 1e-3 <= p < (n + 1) * seg - 1e-3)
        num, _, den = rate.partition("/")
        wanted = seg * float(num) / float(den or 1)
        if abs(got - wanted) > 2:
            out.append(f"segment {n + 1} holds {got} frames, expected "
                       f"{wanted:g} at {rate} fps")
    if rec.container in _MP4_FAMILY and (
            v.get("r_frame_rate") == v.get("avg_frame_rate")):
        out.append(f"r_frame_rate and avg_frame_rate agree "
                   f"({v.get('r_frame_rate')}), so it reads as constant")
    return out


def _packets(path: str, cfg) -> list[tuple[float, bool]]:
    """(pts seconds, is keyframe) for each video packet, in file order."""
    argv = [cfg.ffprobe, "-v", "error", "-select_streams", "v:0",
            "-show_entries", "packet=pts_time,flags", "-of", "csv=p=0", path]
    try:
        text = subprocess.run(argv, capture_output=True, text=True,
                              timeout=300).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    out = []
    for line in text.splitlines():
        pts, _, flags = line.partition(",")
        if pts and pts != "N/A":
            out.append((float(pts), "K" in flags))
    return out


def _trace(path: str, cfg, packets: int) -> list[tuple[str, str]]:
    """(syntax element, value) pairs from the first video packets' headers.

    ffprobe has no field for `chroma_format_idc` or a NAL unit's type, so the
    bitstream is read with `trace_headers`, which logs every syntax element
    the parser decodes.
    """
    argv = [cfg.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "trace",
            "-i", path, "-map", "0:v:0", "-c", "copy", "-frames:v",
            str(packets), "-bsf:v", "trace_headers", "-f", "null", "-"]
    try:
        text = subprocess.run(argv, capture_output=True, text=True,
                              timeout=300).stderr
    except (OSError, subprocess.SubprocessError):
        return []
    return parse_trace(text)


def parse_trace(text: str) -> list[tuple[str, str]]:
    """`[trace_headers @ 0x..] 33   chroma_format_idc   1 = 0` -> (name, "0")."""
    out = []
    for line in text.splitlines():
        if "[trace_headers" not in line or " = " not in line:
            continue
        left, _, value = line.rpartition(" = ")
        fields = left.split("]", 1)[-1].split()
        if len(fields) >= 3:
            out.append((fields[1], value.strip()))
    return out


def _first_frame_side_data(path: str, cfg) -> set[str]:
    argv = [cfg.ffprobe, "-v", "error", "-select_streams", "v:0",
            "-read_intervals", "%+#1", "-show_entries",
            "frame_side_data=side_data_type", "-of", "json", path]
    try:
        data = json.loads(subprocess.run(argv, capture_output=True, text=True,
                                         timeout=120).stdout or "{}")
    except (OSError, ValueError, subprocess.SubprocessError):
        return set()
    return {d.get("side_data_type") for f in data.get("frames", [])
            for d in f.get("side_data_list", [])}


_SEGMENT = 0x18538067
_CLUSTER = 0x1F43B675
_CUES = 0x1C53BB6B


def mkv_segment_children(path: str) -> list[int] | None:
    """The element ids directly inside a Matroska Segment, in order.

    A second EBML reader rather than a call into `generate.strip_cues`, for
    the usual reason: a check that shares the code it checks shares its
    bugs. This one walks by size alone and never interprets a payload.
    """
    try:
        with open(path, "rb") as fh:
            buf = fh.read()
    except OSError:
        return None

    def vint(pos: int, keep_marker: bool) -> tuple[int, int, bool]:
        first = buf[pos]
        width = 1
        while width <= 8 and not first & (0x80 >> (width - 1)):
            width += 1
        value = first if keep_marker else first & (0xFF >> width)
        for b in buf[pos + 1:pos + width]:
            value = (value << 8) | b
        unknown = not keep_marker and value == (1 << (7 * width)) - 1
        return value, width, unknown

    pos = 0
    try:
        while pos < len(buf):
            eid, n, _ = vint(pos, True)
            size, m, unknown = vint(pos + n, False)
            body = pos + n + m
            if eid != _SEGMENT:
                pos = body + size
                continue
            end = len(buf) if unknown else body + size
            ids = []
            while body < end:
                cid, n, _ = vint(body, True)
                size, m, unknown = vint(body + n, False)
                ids.append(cid)
                if unknown:
                    break
                body += n + m + size
            return ids
    except IndexError:
        return None
    return None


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
    report.files = checked
    return report

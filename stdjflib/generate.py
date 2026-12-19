"""Turn a Recipe into a media file.

Everything is synthesised from lavfi sources, so a build needs no network and
no source material. Two decisions shape this module:

**The clip describes itself.** Each file burns its title, its stream layout and
a running timecode into the picture. When a client plays the wrong file, or
picks the wrong media source out of several, you can see it without going back
to the manifest.

**Each audio channel gets its own pitch.** `aevalsrc` generates one sine per
channel rather than upmixing a mono tone, so a 5.1 file is six distinguishable
notes. That turns "is the centre channel actually on the centre speaker" and
"did the downmix drop the surrounds" into things you can hear.
"""

from __future__ import annotations

import dataclasses
import os
import shutil
import tempfile

from . import ff, pgs, recipes, subs, vobsub
from .recipes import Recipe, Sub

# Distinct pitch per channel, in the order ffmpeg lays each layout out.
# A major scale, so a missing channel is audible as a gap rather than a
# subtly different chord.
CHANNEL_TONES = {
    1: [440],
    2: [440, 554],
    6: [440, 554, 659, 110, 784, 880],       # FL FR FC LFE BL BR
    8: [440, 554, 659, 110, 784, 880, 988, 1047],
}
CHANNEL_LAYOUTS = {1: "mono", 2: "stereo", 6: "5.1", 8: "7.1"}
CHANNEL_NAMES = {
    1: ["C"],
    2: ["L", "R"],
    6: ["FL", "FR", "FC", "LFE", "BL", "BR"],
    8: ["FL", "FR", "FC", "LFE", "BL", "BR", "SL", "SR"],
}

# Containers whose ffmpeg muxer name differs from the extension we want on disk.
# `.mkv` is the one that bites: the muxer is `matroska`, and `-f mkv` fails with
# "Requested output format 'mkv' is not known" rather than anything about muxers.
MUXERS = {
    "mkv": "matroska",
    "ts": "mpegts",
    "m2ts": "mpegts",
    "wmv": "asf",
    "ogv": "ogg",
    "3gp": "3gp",
    # An audiobook. `-f m4b` fails the same way `-f mkv` does — "Error
    # initializing the muxer for x.m4b: Invalid argument", which says nothing
    # about muxers — and `ipod` is what ffmpeg picks for the extension when
    # `-f` is absent. `mp4` also works and writes the same chapters; `ipod` is
    # here because it stamps the MPEG-4 audio brand rather than `isom`, which
    # is what a real `.m4b` carries.
    "m4b": "ipod",
    "m4a": "ipod",
    # `ipod` again, for the same reason: it is ffmpeg's own pick for `.m4v`
    # and stamps the `M4V ` brand a real one carries.
    "m4v": "ipod",
    "mts": "mpegts",
    # A program stream. `mpeg` is MPEG-1 Systems; `vob` is the MPEG-2 PS
    # flavour DVDs use, and the one that will carry a dvd_subtitle stream.
    "mpg": "mpeg",
    "vob": "vob",
}

#: Containers that are Matroska underneath, so the Cues-stripping applies.
MATROSKA = {"mkv", "webm", "mka", "mks"}

# Codecs that ffmpeg refuses without an explicit opt-in.
EXPERIMENTAL = {"dca", "truehd", "opus"}

# Highest channel count each encoder will actually accept. ffmpeg reports the
# refusal as "Specified channel layout '7.1' is not supported", then fails the
# whole conversion with a generic -22 several lines later — so without this
# table an over-wide recipe looks like a build bug rather than a codec limit.
MAX_CHANNELS = {
    "ac3": 6,
    "eac3": 6,
    "truehd": 6,
    "dca": 6,
    "mp2": 2,
    "libmp3lame": 2,
    "wmav2": 2,
    "libvorbis": 8,
    "libopus": 8,
    "aac": 8,
    "libfdk_aac": 8,
    "flac": 8,
    "alac": 8,
}


def channel_limit(recipe) -> str | None:
    """Why this recipe cannot be built, if an audio track is too wide."""
    for a in recipe.audios:
        cap = MAX_CHANNELS.get(a.encoder)
        if cap is not None and a.channels > cap:
            return (f"{a.encoder} accepts at most {cap} channels, "
                    f"recipe asks for {a.channels}")
    return None


@dataclasses.dataclass
class Result:
    recipe: Recipe
    path: str | None
    skipped: str | None = None
    sidecars: tuple[str, ...] = ()
    bytes: int = 0

    @property
    def ok(self) -> bool:
        return self.path is not None and self.skipped is None


def muxer_for(container: str) -> str:
    return MUXERS.get(container, container)


def _fps_float(fps: str) -> float:
    if "/" in fps:
        num, den = fps.split("/")
        return float(num) / float(den)
    return float(fps)


# --------------------------------------------------------------------------
# Filter graph
# --------------------------------------------------------------------------

def _video_filters(rec: Recipe, label_file: str | None,
                   font_file: str | None = None) -> list[str]:
    """The chain applied to the synthetic video source."""
    v = rec.video
    assert v is not None
    chain: list[str] = []

    if _source_size(v) != v.display_size:
        # `testsrc2` rounds an odd size down to even without a word, so an
        # odd frame is drawn one pixel larger and scaled to the exact size.
        # `setsar=1` because scale would otherwise keep the picture's shape
        # by giving it a 11504:11511 sample aspect, which is a different
        # fixture.
        chain.append("scale={}:{},setsar=1".format(*v.display_size))

    if v.telecine:
        # Source runs at film rate; telecine takes it to 29.97 with 3:2 pulldown.
        chain.append("telecine=pattern=23")
    elif v.interlace:
        mode = "interleave_top" if v.interlace == "tff" else "interleave_bottom"
        chain.append(f"tinterlace=mode={mode}")

    if label_file:
        # Static description, read from a file so a title containing ':' or '%'
        # cannot corrupt the graph. Sized relative to the frame so it stays
        # legible from 240p to 8K.
        size = max(14, v.display_size[1] // 22)
        # An explicit fontfile is not optional. Without it drawtext falls back
        # to whatever freetype picks, which on most systems has no CJK — and
        # these labels name audio tracks in their own language, so the
        # Japanese one comes out as tofu boxes while everything else looks fine.
        font = f":fontfile='{font_file}'" if font_file else ""
        # Offset below testsrc2's own burned-in counter, which sits in the
        # top-left corner and is worth keeping legible rather than covering.
        chain.append(
            f"drawtext=textfile='{label_file}'{font}:fontcolor=white"
            f":fontsize={size}"
            f":box=1:boxcolor=black@0.55:boxborderw={max(4, size // 4)}"
            f":x={size // 2}:y={size * 2}:line_spacing={max(2, size // 6)}"
        )
        # Running timecode and frame number. Written here rather than in the
        # label file because it has to be re-evaluated per frame.
        chain.append(
            f"drawtext=text='%{{pts\\:hms}}  frame %{{n}}'{font}"
            f":fontcolor=yellow"
            f":fontsize={size}:box=1:boxcolor=black@0.55"
            f":boxborderw={max(4, size // 4)}:x={size // 2}:y=h-{size * 2}"
        )

    if v.sar:
        chain.append(f"setsar={v.sar.replace(':', '/')}")

    # The picture is drawn upright, then turned the *opposite* way to the
    # display matrix, so a player that honours the matrix shows it upright
    # and one that ignores it shows it turned. ffmpeg's rotation is
    # anticlockwise, so undoing 90 is a clockwise transpose.
    chain += _UNDO_ROTATION[v.rotation % 360]
    if v.hflip:
        chain.append("hflip")

    if v.color_range == "pc":
        # A real level conversion, not just a label: limited-range pixels
        # tagged full range would be a different (and wrong) fixture.
        chain.append("scale=out_range=pc")
    if v.color_tags and any(dataclasses.astuple(v.color_tags)):
        tags = v.color_tags
        params = [f"{name}={value}" for name, value in (
            ("color_primaries", tags.primaries), ("color_trc", tags.transfer),
            ("colorspace", tags.matrix)) if value]
        chain.append("setparams=" + ":".join(params))

    chain.append(f"format={v.pix_fmt}")
    return chain


_UNDO_ROTATION = {
    0: [],
    90: ["transpose=clock"],
    180: ["hflip", "vflip"],
    270: ["transpose=cclock"],
}


def _source_size(v) -> tuple[int, int]:
    """What `testsrc2` is asked for: the display size, rounded up to even."""
    w, h = v.display_size
    return w + (w % 2), h + (h % 2)


def _audio_source(a, duration: int) -> tuple[str, str]:
    """An `aevalsrc` giving each channel its own pitch. Returns (spec, layout)."""
    layout = CHANNEL_LAYOUTS.get(a.channels, "stereo")
    tones = CHANNEL_TONES.get(a.channels, CHANNEL_TONES[2])
    # Offset every track's pitches so two tracks are never the same note.
    shift = a.tone / 440.0
    exprs = "|".join(
        f"0.25*sin(2*PI*{int(t * shift)}*t)" for t in tones[: a.channels]
    )
    return (f"aevalsrc=exprs={exprs}:c={layout}:s={a.rate}:d={duration}", layout)


# --------------------------------------------------------------------------
# Label text
# --------------------------------------------------------------------------

def describe(rec: Recipe) -> str:
    """The block burned into the picture and written beside the file."""
    lines = [rec.title]
    if rec.video:
        v = rec.video
        bits = [v.encoder, f"{v.width}x{v.height}", f"{_fps_float(v.fps):g}fps",
                v.pix_fmt]
        if v.sar:
            bits.append(f"SAR {v.sar}")
        if v.interlace:
            bits.append(f"interlaced {v.interlace.upper()}")
        if v.telecine:
            bits.append("3:2 pulldown")
        if v.hdr:
            bits.append(v.hdr.upper())
        if v.vfr:
            bits[2] = "VFR " + "/".join(f"{_fps_float(f):g}" for f in v.vfr)
        lines.append("  ".join(bits))
        extra = []
        if v.rotation or v.hflip:
            extra.append(f"display matrix: rotate {v.rotation}"
                         + (" + mirror" if v.hflip else ""))
        if v.color_range:
            extra.append(f"range {v.color_range}")
        if v.color_tags is not None:
            t = v.color_tags
            extra.append("colour " + "/".join(
                x or "untagged" for x in (t.primaries, t.transfer, t.matrix)))
        if v.gop:
            extra.append(f"GOP {v.gop}")
        if v.open_gop is not None:
            extra.append("open GOP" if v.open_gop else "closed GOP")
        if not v.cues:
            extra.append("no Cues")
        if extra:
            lines.append("  ".join(extra))
    else:
        lines.append("no video stream")

    for i, a in enumerate(rec.audios):
        names = CHANNEL_NAMES.get(a.channels, [])
        chans = CHANNEL_LAYOUTS.get(a.channels, f"{a.channels}ch")
        tag = f"A{i}: {a.encoder} {chans} {a.lang}"
        if a.title:
            tag += f" ({a.title})"
        if a.external:
            tag += " (external)"
        if a.default:
            tag += " [default]"
        if names:
            tag += "  " + " ".join(names)
        lines.append(tag)
    if not rec.audios:
        lines.append("no audio stream")

    for i, s in enumerate(rec.subs):
        tag = f"S{i}: {s.codec} {s.lang}"
        if s.external:
            tag += " (external)"
        if s.forced:
            tag += " [forced]"
        if s.default:
            tag += " [default]"
        lines.append(tag)

    lines.append(f"container: {rec.container}   key: {rec.key}")
    return "\n".join(lines)


def _ffmetadata_escape(value: str) -> str:
    """FFMETADATA treats `= ; # \\` and a newline as syntax.

    Nothing here contains any of them today, and a title that did would not
    fail — it would produce a file tagged with something subtly different from
    what the recipe asked for, which is the failure this whole module is
    written to avoid.
    """
    for ch in ("\\", "=", ";", "#", "\n"):
        value = value.replace(ch, "\\" + ch)
    return value


def _chapter_metadata(rec: Recipe) -> str:
    out = [";FFMETADATA1", f"title={_ffmetadata_escape(rec.title)}"]
    # Global container tags. The same file carries these and the chapters
    # because `-map_metadata` takes one input, and a second metadata input
    # would replace the first rather than merge with it.
    for name, value in rec.container_tags:
        if name == "title":
            out[1] = f"title={_ffmetadata_escape(value)}"
        else:
            out.append(f"{name}={_ffmetadata_escape(str(value))}")
    if not rec.chapters:
        return "\n".join(out) + "\n"
    per = (rec.duration * 1000) // rec.chapters
    for i in range(rec.chapters):
        start = i * per
        end = (i + 1) * per - 1 if i < rec.chapters - 1 else rec.duration * 1000
        out += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={start}", f"END={end}",
                f"title=Chapter {i + 1}"]
    return "\n".join(out) + "\n"


# --------------------------------------------------------------------------
# Subtitle handling
# --------------------------------------------------------------------------

def sidecar_name(base: str, s: Sub, ext: str) -> str:
    """Jellyfin reads language and flags out of the sidecar filename.

    `Movie.eng.forced.srt` — the tokens between the stem and the extension are
    the language and any of default/forced/sdh/cc. Getting this shape right is
    the whole point of the external-subtitle cases.
    """
    parts = [base, s.lang]
    if s.forced:
        parts.append("forced")
    if s.default:
        parts.append("default")
    return ".".join(parts) + "." + ext


BITMAP_SUBS = {"dvdsub", "dvbsub", "xsub", "pgssub"}

#: Recipe codec -> the codec_name ffprobe reports, for the sidecars `verify`
#: re-probes.
PROBED_SUB_CODEC = {"pgssub": "hdmv_pgs_subtitle", "dvdsub": "dvd_subtitle"}


def embedded_audios(rec: Recipe) -> tuple:
    """The audio tracks muxed into the file itself, in order."""
    return tuple(a for a in rec.audios if not a.external)


def _mks_name(base: str, tracks: list[Sub]) -> str:
    """One stream is named like any sidecar; several share `<base>.mks`.

    The bare name is what lets several languages live in one file: Jellyfin
    reads flags off the filename only when the file holds a single stream
    (MediaInfoResolver.GetExternalStreamsAsync), and otherwise takes each
    stream's language from inside it.
    """
    if len(tracks) == 1:
        return sidecar_name(base, tracks[0], "mks")
    return base + ".mks"


def audio_sidecar_name(base: str, a) -> str:
    parts = [base, a.lang]
    if a.default:
        parts.append("default")
    return ".".join(parts) + ".mka"


def sidecar_expectations(rec: Recipe, out_path: str
                         ) -> list[tuple[str, str, tuple[str, ...]]]:
    """``(path, codec_type, codec names in order)`` for each sidecar `verify`
    re-probes: the .sup, .mks and .mka ones. The older text and .idx/.sub
    sidecars are not in this list and are not re-probed."""
    from .verify import codec_of

    outdir = os.path.dirname(out_path)
    base = os.path.splitext(os.path.basename(out_path))[0]
    out = []
    for s in rec.subs:
        if s.external and not s.mks and s.codec == "pgssub":
            out.append((os.path.join(outdir, sidecar_name(base, s, "sup")),
                        "subtitle", (PROBED_SUB_CODEC["pgssub"],)))
    mks = [s for s in rec.subs if s.external and s.mks]
    if mks:
        out.append((os.path.join(outdir, _mks_name(base, mks)), "subtitle",
                    tuple(PROBED_SUB_CODEC.get(s.codec, s.codec) for s in mks)))
    for a in rec.audios:
        if a.external:
            out.append((os.path.join(outdir, audio_sidecar_name(base, a)),
                        "audio", (codec_of(a.encoder),)))
    return out


def _write_subs(rec: Recipe, workdir: str, base: str, outdir: str, cfg
                ) -> tuple[list[tuple[Sub, str]], list[str]]:
    """Write every subtitle track. Embedded ones go to workdir, sidecars to outdir.

    Bitmap tracks go through `vobsub`, because ffmpeg cannot encode text into
    an image format at all. Once a VobSub exists it *is* a bitmap source, so
    dvbsub and xsub are reachable from it by ordinary transcoding.
    """
    embedded: list[tuple[Sub, str]] = []
    sidecars: list[str] = []
    mks: list[tuple[Sub, str]] = []
    for i, s in enumerate(rec.subs):
        label = s.title or s.lang

        if s.codec in BITMAP_SUBS:
            if not cfg.font_file:
                continue  # nothing to rasterise with; skip rather than fail
            cues = subs.cues(rec.duration, s.script, s.lang, label,
                             forced=s.forced)
            width = rec.video.width if rec.video else 1280
            height = rec.video.height if rec.video else 720
            # The track is in one known language, so ask for a font that
            # covers that script rather than hoping the general one does.
            from .config import font_for_lang

            font = font_for_lang(s.lang) or cfg.font_file
            native = s.external and not s.mks
            if s.codec == "pgssub":
                path = (os.path.join(outdir, sidecar_name(base, s, "sup"))
                        if native else os.path.join(workdir, f"sub{i}.sup"))
                pgs.write(cues, path, width, height, font, ffmpeg=cfg.ffmpeg,
                          fontsize=max(20, height // 26))
                if native:
                    sidecars.append(path)
                elif s.mks:
                    mks.append((s, path))
                else:
                    embedded.append((s, path))
                continue
            target = (os.path.join(outdir, f"{base}.{s.lang}")
                      if native else os.path.join(workdir, f"sub{i}"))
            idx, sub_file = vobsub.write(
                cues, target, width, height, font,
                lang=s.lang[:2], ffmpeg=cfg.ffmpeg,
                fontsize=max(20, height // 26),
            )
            if native:
                sidecars += [idx, sub_file]
            elif s.mks:
                mks.append((s, idx))
            else:
                embedded.append((s, idx))
            continue

        text, ext = subs.render(s.codec, rec.duration, s.script, s.lang, label,
                                forced=s.forced)
        if s.mks:
            path = os.path.join(workdir, f"sub{i}.{ext}")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
            mks.append((s, path))
        elif s.external:
            path = os.path.join(outdir, sidecar_name(base, s, ext))
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
            sidecars.append(path)
        else:
            path = os.path.join(workdir, f"sub{i}.{ext}")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
            embedded.append((s, path))
    if mks:
        path = os.path.join(outdir, _mks_name(base, [s for s, _ in mks]))
        if not cfg.dry_run:
            ff.run([cfg.ffmpeg] + mks_command(mks, path), verbose=cfg.verbose)
        sidecars.append(path)
    return embedded, sidecars


def _sub_codec_args(n: int, s: Sub) -> list[str]:
    """Codec, language, title and disposition for output subtitle stream `n`."""
    # A bitmap source already *is* its codec, so copy rather than
    # re-encode; a round trip through the encoder gains nothing, and PGS
    # has no encoder to round-trip through.
    codec = "copy" if s.codec in ("dvdsub", "pgssub") else s.codec
    args = [f"-c:s:{n}", codec, f"-metadata:s:s:{n}", f"language={s.lang}"]
    if s.title:
        args += [f"-metadata:s:s:{n}", f"title={s.title}"]
    flags = []
    if s.default:
        flags.append("default")
    if s.forced:
        flags.append("forced")
    args += [f"-disposition:s:{n}", "+".join(flags) if flags else "0"]
    return args


def mks_command(tracks: list[tuple[Sub, str]], out_path: str) -> list[str]:
    """ffmpeg arguments muxing subtitle sources into one Matroska subtitle file.

    `-f matroska` because `.mks` is not an extension ffmpeg maps to a muxer.
    """
    argv = ["-hide_banner", "-nostdin", "-y"]
    for _s, path in tracks:
        argv += ["-i", path]
    for n in range(len(tracks)):
        argv += ["-map", f"{n}:s"]
    for n, (s, _path) in enumerate(tracks):
        argv += _sub_codec_args(n, s)
    return argv + ["-f", "matroska", out_path]


def audio_sidecar_command(rec: Recipe, a, out_path: str) -> list[str]:
    """ffmpeg arguments for one external audio track, as a lone `.mka`."""
    spec, _layout = _audio_source(a, rec.duration)
    argv = ["-hide_banner", "-nostdin", "-y", "-f", "lavfi", "-i", spec,
            "-c:a", a.encoder, "-ac", str(a.channels), "-ar", str(a.rate)]
    if a.bitrate:
        argv += ["-b:a", a.bitrate]
    elif a.encoder in ("aac", "ac3", "eac3", "libopus", "libvorbis",
                       "libmp3lame", "mp2", "wmav2"):
        argv += ["-b:a", _default_audio_bitrate(a)]
    argv += ["-metadata:s:a:0", f"language={a.lang}"]
    if a.title:
        argv += ["-metadata:s:a:0", f"title={a.title}"]
    if a.encoder in EXPERIMENTAL:
        argv += ["-strict", "-2"]
    return argv + ["-t", str(rec.duration), "-f", "matroska", out_path]


def _write_audio_sidecars(rec: Recipe, base: str, outdir: str, cfg) -> list[str]:
    out = []
    for a in rec.audios:
        if not a.external:
            continue
        path = os.path.join(outdir, audio_sidecar_name(base, a))
        if not cfg.dry_run:
            ff.run([cfg.ffmpeg] + audio_sidecar_command(rec, a, path),
                   verbose=cfg.verbose)
        out.append(path)
    return out


# --------------------------------------------------------------------------
# Command assembly
# --------------------------------------------------------------------------

def build_command(rec: Recipe, out_path: str, workdir: str, *,
                  font_file: str | None = None,
                  video_encoder: str | None = None) -> list[str]:
    """Assemble the whole ffmpeg invocation for one recipe.

    `video_encoder` overrides the recipe's choice, which is how the optional
    NVENC path gets in without the recipes knowing anything about it.
    """
    argv = ["-hide_banner", "-nostdin", "-y"]
    filter_parts: list[str] = []
    maps: list[str] = []
    codec_args: list[str] = []
    idx = 0
    v = rec.video

    # --- video input ---
    if v is not None:
        src_fps = v.fps
        if v.telecine:
            src_fps = "24000/1001"
        elif v.interlace:
            # tinterlace consumes two frames per output frame.
            src_fps = f"2*({v.fps})" if "/" not in v.fps else \
                f"{int(v.fps.split('/')[0]) * 2}/{v.fps.split('/')[1]}"
        label_file = None
        if font_file:
            label_file = os.path.join(workdir, "label.txt").replace("\\", "/")
            with open(label_file, "w", encoding="utf-8") as fh:
                fh.write(describe(rec) + "\n")
        sw, sh = _source_size(v)
        chain = _video_filters(rec, label_file, font_file)
        if v.vfr:
            # One source per segment, joined by `concat`, which keeps each
            # segment's own timestamps. A millisecond timebase holds 24, 30
            # and 60 fps intervals alike, to the nearest millisecond.
            seg = rec.duration / len(v.vfr)
            heads = []
            for n, rate in enumerate(v.vfr):
                argv += ["-f", "lavfi", "-i",
                         f"testsrc2=size={sw}x{sh}:rate={rate}:duration={seg:g}"]
                filter_parts.append(f"[{idx}:v]settb=1/1000[seg{n}]")
                heads.append(f"[seg{n}]")
                idx += 1
            filter_parts.append(
                f"{''.join(heads)}concat=n={len(v.vfr)}:v=1:a=0,"
                f"{','.join(chain)}[vout]")
        else:
            if v.rotation or v.hflip:
                # Input options, so they belong to this `-i`. `-noautorotate`
                # is what stops ffmpeg baking the matrix into the pixels and
                # dropping it, which it otherwise does silently on any encode.
                argv += ["-noautorotate", "-display_rotation", str(v.rotation)]
                if v.hflip:
                    argv += ["-display_hflip"]
            argv += ["-f", "lavfi", "-i",
                     f"testsrc2=size={sw}x{sh}:rate={src_fps}"]
            filter_parts.append(f"[{idx}:v]{','.join(chain)}[vout]")
            idx += 1
        maps += ["-map", "[vout]"]

    # --- audio inputs ---
    audio_idx = []
    for a in embedded_audios(rec):
        spec, _layout = _audio_source(a, rec.duration)
        argv += ["-f", "lavfi", "-i", spec]
        audio_idx.append(idx)
        maps += ["-map", f"{idx}:a"]
        idx += 1

    # --- subtitle inputs ---
    # `build` has already written these and parked them on the recipe; this
    # function only maps them, so it stays a pure function of (recipe, paths)
    # and the tests can call it without touching the filesystem.
    for s, path in getattr(rec, "_embedded", []):
        argv += ["-i", path]
        maps += ["-map", f"{idx}:s"]
        idx += 1

    # --- chapters / global metadata ---
    meta_path = os.path.join(workdir, "meta.ini")
    with open(meta_path, "w", encoding="utf-8") as fh:
        fh.write(_chapter_metadata(rec))
    argv += ["-i", meta_path]
    meta_idx = idx
    idx += 1

    # --- attachment ---
    # `-attach` has to come after every `-i`. Put an input after it and ffmpeg
    # fails with "Error opening input files: Invalid argument", which points at
    # the input rather than at the ordering.
    if rec.attach_font and font_file and os.path.exists(font_file):
        argv += ["-attach", font_file]
        codec_args += ["-metadata:s:t:0", "mimetype=application/x-truetype-font",
                       "-metadata:s:t:0",
                       f"filename={os.path.basename(font_file)}"]

    if filter_parts:
        script = os.path.join(workdir, "filter.txt")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write(";".join(filter_parts))
        argv += ["-filter_complex_script", script]

    argv += maps
    argv += ["-map_metadata", str(meta_idx)]
    argv += ["-t", str(rec.duration)]

    # --- video codec ---
    if v is not None:
        encoder = video_encoder or v.encoder
        codec_args += ["-c:v", encoder, "-b:v", v.bitrate]
        if v.vfr:
            # No `-r`: that would resample onto one rate and undo the point.
            codec_args += ["-fps_mode", "passthrough"]
        else:
            codec_args += ["-r", v.fps]
        # Encoder-specific args (x265-params, profiles) only make sense for the
        # encoder they were written for.
        extra_x265 = []
        if encoder == v.encoder:
            vargs = list(v.args)
            if v.hdr:
                vargs += _hdr_args(v)
            if encoder == "libx265":
                if v.open_gop is not None:
                    extra_x265.append(f"open-gop={int(v.open_gop)}")
                if v.gop:
                    extra_x265.append("scenecut=0")
                vargs = _merge_x265_params(vargs, extra_x265)
            codec_args += vargs
        elif v.hdr:
            tags = recipes.HDR_TAGS[v.hdr]
            codec_args += ["-color_primaries", tags.primaries,
                           "-colorspace", tags.matrix,
                           "-color_trc", tags.transfer]
        if v.color_range:
            codec_args += ["-color_range", v.color_range]
        if v.interlace:
            codec_args += ["-flags", "+ilme+ildct",
                           "-top", "1" if v.interlace == "tff" else "0"]
            if encoder == "libx264":
                codec_args += ["-x264opts",
                               "tff=1" if v.interlace == "tff" else "bff=1"]
        if v.gop:
            # Exactly `gop` frames apart: scene-cut detection would otherwise
            # add keyframes wherever it liked and shorten the gaps.
            codec_args += ["-g", str(v.gop), "-keyint_min", str(v.gop)]
            if encoder == "libx264":
                codec_args += ["-sc_threshold", "0"]
        elif encoder in ("libx264", "libx265"):
            # Short GOPs keep seeking honest on files this small.
            top = max(_fps_float(f) for f in (v.vfr or (v.fps,)))
            codec_args += ["-g", str(max(12, int(top * 2)))]

    # --- audio codecs ---
    for n, a in enumerate(embedded_audios(rec)):
        codec_args += [f"-c:a:{n}", a.encoder, f"-ac:a:{n}", str(a.channels),
                       f"-ar:a:{n}", str(a.rate)]
        if a.bitrate:
            codec_args += [f"-b:a:{n}", a.bitrate]
        elif a.encoder in ("aac", "ac3", "eac3", "libopus", "libvorbis",
                           "libmp3lame", "mp2", "wmav2"):
            codec_args += [f"-b:a:{n}", _default_audio_bitrate(a)]
        codec_args += [f"-metadata:s:a:{n}", f"language={a.lang}"]
        if a.title:
            codec_args += [f"-metadata:s:a:{n}", f"title={a.title}"]
        codec_args += [f"-disposition:a:{n}", "default" if a.default else "0"]

    # --- subtitle codecs ---
    for n, (s, _path) in enumerate(getattr(rec, "_embedded", [])):
        codec_args += _sub_codec_args(n, s)

    argv += codec_args

    if any(a.encoder in EXPERIMENTAL for a in embedded_audios(rec)):
        argv += ["-strict", "-2"]

    muxer = muxer_for(rec.container)
    argv += ["-f", muxer]
    if muxer in ("mp4", "mov", "3gp", "ipod"):
        # Put the index at the front so the file is seekable without a range
        # request for the tail.
        argv += ["-movflags", "+faststart"]
    if muxer == "mpegts":
        argv += ["-mpegts_flags", "+resend_headers"]

    argv += [out_path]
    return argv


def _default_audio_bitrate(a) -> str:
    per_channel = {"aac": 64, "libopus": 48, "libvorbis": 64, "libmp3lame": 96,
                   "mp2": 96, "wmav2": 96, "ac3": 96, "eac3": 96}
    kb = per_channel.get(a.encoder, 64) * max(1, a.channels)
    return f"{min(kb, 1536)}k"


def _merge_x265_params(args: list[str], extra: list[str]) -> list[str]:
    """Fold `extra` into the last `-x265-params`, or add one.

    The option does not accumulate: a second `-x265-params` replaces the
    first, so a recipe's `log-level=error` and an `open-gop=0` added here
    would otherwise cost each other.
    """
    if not extra:
        return args
    args = list(args)
    for i in range(len(args) - 2, -1, -1):
        if args[i] == "-x265-params":
            args[i + 1] = args[i + 1] + ":" + ":".join(extra)
            return args
    return args + ["-x265-params", ":".join(extra)]


def _hdr_args(v) -> list[str]:
    if v.hdr == "hdr10-bare":
        # PQ and BT.2020 in the VUI, and nothing else: no `hdr10=1`, which
        # would emit a content-light SEI even with no `max-cll` given.
        return ["-x265-params", ("log-level=error:repeat-headers=1"
                                 ":colorprim=bt2020:transfer=smpte2084"
                                 ":colormatrix=bt2020nc")]
    if v.hdr == "hdr10":
        params = (
            "log-level=error:hdr10=1:hdr10-opt=1:repeat-headers=1"
            ":colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc"
            ":master-display=G(13250,34500)B(7500,3000)R(34000,16000)"
            "WP(15635,16450)L(10000000,1):max-cll=1000,400"
        )
        return ["-color_primaries", "bt2020", "-color_trc", "smpte2084",
                "-colorspace", "bt2020nc", "-x265-params", params]
    if v.hdr == "hlg":
        return ["-color_primaries", "bt2020", "-color_trc", "arib-std-b67",
                "-colorspace", "bt2020nc",
                "-x265-params", ("log-level=error:colorprim=bt2020"
                                 ":transfer=arib-std-b67:colormatrix=bt2020nc")]
    return []


# --------------------------------------------------------------------------
# Matroska without an index
# --------------------------------------------------------------------------

_SEGMENT = 0x18538067
_SEEKHEAD = 0x114D9B74
_SEEK = 0x4DBB
_SEEK_ID = 0x53AB
_CUES = 0x1C53BB6B
_VOID = 0xEC


def _ebml_id(buf: bytes, pos: int) -> tuple[int, int]:
    """An element id, marker bits kept, and its length in bytes."""
    first = buf[pos]
    length = 1
    while length <= 4 and not first & (0x80 >> (length - 1)):
        length += 1
    return int.from_bytes(buf[pos:pos + length], "big"), length


def _ebml_size(buf: bytes, pos: int) -> tuple[int | None, int]:
    """A data size with its marker stripped (None if 'unknown'), and its length."""
    first = buf[pos]
    length = 1
    while length <= 8 and not first & (0x80 >> (length - 1)):
        length += 1
    value = first & ((0x80 >> (length - 1)) - 1)
    for b in buf[pos + 1:pos + length]:
        value = (value << 8) | b
    if value == (1 << (7 * length)) - 1:
        return None, length
    return value, length


def _void(buf: bytearray, start: int, end: int) -> None:
    """Overwrite `buf[start:end]` with one EBML Void element of exactly that size.

    The shortest size field that can describe the rest is used, so an element
    as small as two bytes can be voided; the payload is left as it was, since
    a Void's contents are by definition ignored.
    """
    total = end - start
    for width in range(1, 9):
        payload = total - 1 - width
        if 0 <= payload < (1 << (7 * width)) - 1:
            break
    else:  # pragma: no cover - a top-level element this large is not ours
        raise ValueError("element too large to void")
    buf[start] = _VOID
    buf[start + 1:start + 1 + width] = (
        payload | (1 << (7 * width))).to_bytes(width, "big")


def strip_cues(path: str) -> bool:
    """Turn a Matroska file's Cues, and the SeekHead entry naming them, into Void.

    ffmpeg has no switch for this: its two ways of writing no index —
    `-live 1` and a non-seekable output — also drop the segment duration, so
    a file made either way is missing two things and tests neither cleanly.
    Voiding in place keeps every byte offset, so the SeekHead's other entries
    and the clusters stay exactly where they were. Returns whether there was
    anything to strip.
    """
    with open(path, "rb") as fh:
        buf = bytearray(fh.read())
    pos = 0
    found = False
    while pos < len(buf):
        eid, n = _ebml_id(buf, pos)
        size, m = _ebml_size(buf, pos + n)
        body = pos + n + m
        if eid != _SEGMENT:
            pos = body + (size or 0)
            continue
        end = len(buf) if size is None else body + size
        child = body
        while child < end:
            cid, cn = _ebml_id(buf, child)
            csize, cm = _ebml_size(buf, child + cn)
            cbody = child + cn + cm
            if csize is None:
                break  # an unknown-size cluster runs to the end
            if cid == _CUES:
                _void(buf, child, cbody + csize)
                found = True
            elif cid == _SEEKHEAD:
                seek = cbody
                while seek < cbody + csize:
                    sid, sn = _ebml_id(buf, seek)
                    ssize, sm = _ebml_size(buf, seek + sn)
                    sbody = seek + sn + sm
                    if sid == _SEEK and _seek_names(buf, sbody, sbody + ssize) == _CUES:
                        _void(buf, seek, sbody + ssize)
                    seek = sbody + ssize
            child = cbody + csize
        break
    if found:
        with open(path, "wb") as fh:
            fh.write(buf)
    return found


def _seek_names(buf: bytes, start: int, end: int) -> int | None:
    pos = start
    while pos < end:
        eid, n = _ebml_id(buf, pos)
        size, m = _ebml_size(buf, pos + n)
        body = pos + n + m
        if eid == _SEEK_ID:
            return int.from_bytes(buf[body:body + size], "big")
        pos = body + size
    return None


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

def build(rec: Recipe, out_path: str, cfg, *, allow_hw: bool = False) -> Result:
    """Produce one file. Missing encoders skip rather than fail the build.

    `allow_hw` is opt-in per file rather than global: the codec-matrix entries
    must come out of the software encoder they name, because *which encoder
    produced them* is part of what they test.
    """
    gaps = ff.missing(cfg.ffmpeg, *rec.encoders)
    if gaps:
        return Result(rec, None, skipped=f"ffmpeg lacks {', '.join(gaps)}")

    limit = channel_limit(rec)
    if limit:
        raise ValueError(f"{rec.key}: {limit}")

    hw_encoder = None
    if allow_hw and rec.video:
        candidate = cfg.hw_encoder(rec.video.encoder)
        if candidate and ff.have(cfg.ffmpeg, candidate):
            hw_encoder = candidate

    if rec.broken == "zero":
        if not cfg.dry_run:
            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            open(out_path, "wb").close()
        return Result(rec, out_path, bytes=0)

    outdir = os.path.dirname(out_path)
    base = os.path.splitext(os.path.basename(out_path))[0]
    workdir = tempfile.mkdtemp(prefix="stdjflib-")
    try:
        if not cfg.dry_run:
            os.makedirs(outdir, exist_ok=True)
        embedded, sidecars = _write_subs(rec, workdir, base,
                                         outdir if not cfg.dry_run else workdir,
                                         cfg)
        sidecars += _write_audio_sidecars(
            rec, base, outdir if not cfg.dry_run else workdir, cfg)
        # build_command reads the written paths off the recipe; a frozen
        # dataclass will not take an attribute, so pass it through object.
        object.__setattr__(rec, "_embedded", embedded)

        tmp = ff.temp_path(out_path)
        argv = [cfg.ffmpeg] + build_command(rec, tmp, workdir,
                                            font_file=cfg.font_file,
                                            video_encoder=hw_encoder)
        if cfg.dry_run:
            return Result(rec, out_path, sidecars=tuple(sidecars))

        ff.run(argv, verbose=cfg.verbose)

        if rec.video and not rec.video.cues:
            strip_cues(tmp)

        if rec.broken == "truncate":
            size = os.path.getsize(tmp)
            with open(tmp, "r+b") as fh:
                fh.truncate(int(size * 0.4))

        os.replace(tmp, out_path)
        return Result(rec, out_path, sidecars=tuple(sidecars),
                      bytes=os.path.getsize(out_path))
    finally:
        object.__setattr__(rec, "_embedded", [])
        shutil.rmtree(workdir, ignore_errors=True)

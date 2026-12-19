"""Subtitle sample text and the SRT / ASS / SSA / VTT / SAMI / MicroDVD writers.

The point of the multi-script samples is font fallback and bidirectional
layout, so each script gets real sentences in that script rather than
transliterated Latin. A client that renders the Hebrew and Arabic cues
left-to-right, or draws tofu boxes for the CJK ones, fails visibly.
"""

from __future__ import annotations

# Four cues per script. Kept short so they fit one line at 720p, and written so
# that a wrong-direction render of the RTL ones is obvious rather than subtle
# (the punctuation lands on the wrong end).
SCRIPTS = {
    "latin": [
        "This is a subtitle cue.",
        "The quick brown fox jumps over the lazy dog.",
        "Line one of two.\nLine two of two.",
        "Punctuation: commas, colons; and — dashes.",
    ],
    "cyrillic": [
        "Это строка субтитров.",
        "Съешь же ещё этих мягких французских булок.",
        "Первая строка.\nВторая строка.",
        "Пунктуация: запятые, двоеточия; и — тире.",
    ],
    "greek": [
        "Αυτός είναι ένας υπότιτλος.",
        "Ξεσκεπάζω την ψυχοφθόρα βδελυγμία.",
        "Πρώτη γραμμή.\nΔεύτερη γραμμή.",
        "Στίξη: κόμματα, άνω τελείες· και — παύλες.",
    ],
    "cjk": [
        "これは字幕の行です。",
        "色は匂へど散りぬるを。",
        "一行目。\n二行目。",
        "句読点：読点、句点。そしてダッシュ —",
    ],
    "rtl": [
        "זוהי שורת כתוביות.",
        "הנה משפט נוסף בעברית, עם פסיק.",
        "שורה ראשונה.\nשורה שנייה.",
        "‏מספרים בתוך טקסט: 1234 ואחריהם עוד מילים.",
    ],
    "arabic": [
        "هذا سطر من الترجمة.",
        "جملة أخرى بالعربية، مع فاصلة.",
        "السطر الأول.\nالسطر الثاني.",
        "‏أرقام داخل النص: 1234 ثم كلمات أخرى.",
    ],
}

# The Arabic entries live under their own key but "rtl" is what recipes ask for;
# pick per language so heb and ara do not get identical text.
_BY_LANG = {"heb": "rtl", "ara": "arabic", "ar": "arabic", "he": "rtl"}


def sample_lines(script: str, lang: str = "eng") -> list[str]:
    key = _BY_LANG.get(lang, script)
    return SCRIPTS.get(key, SCRIPTS["latin"])


def _ts(seconds: float, sep: str = ",") -> str:
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def cues(duration: int, script: str, lang: str, label: str,
         *, forced: bool = False) -> list[tuple[float, float, str]]:
    """Evenly spaced cues across the clip.

    A forced track gets only two cues, near the start and near the end — that
    asymmetry is what makes "did the client honour the forced flag" answerable
    by looking at the screen.
    """
    lines = sample_lines(script, lang)
    if forced:
        return [
            (2.0, 6.0, f"[{label} FORCED] {lines[0]}"),
            (max(8.0, duration - 6.0), max(11.0, duration - 2.0),
             f"[{label} FORCED] {lines[1]}"),
        ]
    out = []
    # Leave a second of lead-in, and one cue per slot with a short gap between.
    n = min(len(lines) * 2, max(2, duration // 4))
    slot = (duration - 2.0) / n
    for i in range(n):
        start = 1.0 + i * slot
        end = start + slot * 0.75
        text = lines[i % len(lines)]
        out.append((start, end, f"[{label} {i + 1}/{n}] {text}"))
    return out


def srt(duration: int, script: str, lang: str, label: str,
        *, forced: bool = False) -> str:
    parts = []
    for i, (start, end, text) in enumerate(cues(duration, script, lang, label,
                                                forced=forced), 1):
        parts.append(f"{i}\n{_ts(start)} --> {_ts(end)}\n{text}\n")
    return "\n".join(parts)


def vtt(duration: int, script: str, lang: str, label: str,
        *, forced: bool = False) -> str:
    parts = ["WEBVTT", ""]
    for i, (start, end, text) in enumerate(cues(duration, script, lang, label,
                                                forced=forced), 1):
        parts.append(f"{i}")
        parts.append(f"{_ts(start, '.')} --> {_ts(end, '.')}")
        parts.append(text)
        parts.append("")
    return "\n".join(parts)


# The styled ASS uses three named styles and one positioned + one karaoke cue,
# because those are the four things a "renders ASS as plain text" client loses.
_ASS_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1280
PlayResY: 720
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font},48,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,2,1,2,20,20,30,1
Style: Sign,{font},40,&H0000D7FF,&H000000FF,&H00202020,&H00000000,1,0,0,0,100,100,0,0,1,3,0,8,20,20,20,1
Style: Alt,{font},44,&H00A0FF80,&H000000FF,&H00000000,&H80000000,0,1,0,0,100,100,0,0,1,2,1,2,20,20,30,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def ass(duration: int, script: str, lang: str, label: str,
        *, forced: bool = False, font: str = "DejaVu Sans") -> str:
    body = [_ASS_HEADER.format(font=font)]
    items = cues(duration, script, lang, label, forced=forced)
    for i, (start, end, text) in enumerate(items):
        text = text.replace("\n", "\\N")
        style = "Default"
        prefix = ""
        if i == 1 and not forced:
            # A positioned sign in the top-right, which plain-text rendering
            # drops to the bottom centre with everything else.
            style = "Sign"
            prefix = "{\\pos(1140,60)\\fad(200,200)}"
        elif i == 2 and not forced:
            style = "Alt"
            # Karaoke timing: each word highlights in turn.
            words = text.split(" ")
            per = max(10, int((end - start) * 100 / max(1, len(words))))
            text = "".join(f"{{\\k{per}}}{w} " for w in words).strip()
        body.append(
            f"Dialogue: 0,{_ts(start, '.')[:-1]},{_ts(end, '.')[:-1]},"
            f"{style},,0,0,0,,{prefix}{text}"
        )
    return "\n".join(body) + "\n"


# SubStation Alpha v4 -- the format ASS replaced, and not a subset of it.
# Three things differ and each is a way to misread the file as ASS: the
# section is `[V4 Styles]`, colours are *decimal* BGR, and `Alignment` is the
# legacy scheme (1-3 bottom, +4 top, +8 middle) rather than a numpad. So the
# `Top` style's 6 is top centre here and would be middle *right* read as ASS;
# the second cue uses it, and where it lands says which reading the client did.
_SSA_HEADER = """[Script Info]
ScriptType: v4.00
PlayResX: 1280
PlayResY: 720

[V4 Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, TertiaryColour, BackColour, Bold, Italic, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, AlphaLevel, Encoding
Style: Default,{font},48,16777215,255,0,0,0,0,1,2,1,2,20,20,30,0,1
Style: Top,{font},44,65535,255,0,0,-1,0,1,2,1,6,20,20,30,0,1

[Events]
Format: Marked, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def ssa(duration: int, script: str, lang: str, label: str,
        *, forced: bool = False, font: str = "DejaVu Sans") -> str:
    body = [_SSA_HEADER.format(font=font)]
    for i, (start, end, text) in enumerate(
            cues(duration, script, lang, label, forced=forced)):
        style = "Top" if i == 1 and not forced else "Default"
        if style == "Top":
            text += " (top centre)"
        text = text.replace("\n", "\\N")
        # SSA times are H:MM:SS.cc -- one hour digit, centiseconds.
        body.append(
            f"Dialogue: Marked=0,{_ts(start, '.')[1:-1]},{_ts(end, '.')[1:-1]},"
            f"{style},,0000,0000,0000,,{text}"
        )
    return "\n".join(body) + "\n"


def _html(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace("\n", "<br>"))


# SAMI's language lives in a CSS class. The server's `Language` agrees with the
# filename's (`fra`, measured), but the class says French too, so this file
# cannot tell whether the class is read. It is written because a SAMI file
# with no class is not one any real encoder writes.
_SAMI_CLASS = {"eng": ("ENUSCC", "en-US"), "fra": ("FRFRCC", "fr-FR"),
               "deu": ("DEDECC", "de-DE")}


def sami(duration: int, script: str, lang: str, label: str,
         *, forced: bool = False) -> str:
    """SAMI: HTML-ish markup timed in milliseconds.

    Each cue is cleared by an `&nbsp;` SYNC rather than by the next one,
    because without it a cue stays up across the gap until the next starts.
    Those clears are also what makes ffmpeg's `subtitles=` filter fail, so
    the server cannot burn this file in. Keep them: real SAMI has them.
    """
    cls, code = _SAMI_CLASS.get(lang, ("ENUSCC", "en-US"))
    out = ["<SAMI>", "<HEAD>", f"<TITLE>{_html(label)}</TITLE>",
           '<STYLE TYPE="text/css">', "<!--",
           "P { font-family: sans-serif; text-align: center; }",
           f".{cls} {{ Name: {label}; lang: {code}; }}", "-->", "</STYLE>",
           "</HEAD>", "<BODY>"]
    for start, end, text in cues(duration, script, lang, label, forced=forced):
        out.append(f"<SYNC Start={int(round(start * 1000))}>"
                   f"<P Class={cls}>{_html(text)}</P></SYNC>")
        out.append(f"<SYNC Start={int(round(end * 1000))}>"
                   f"<P Class={cls}>&nbsp;</P></SYNC>")
    out += ["</BODY>", "</SAMI>"]
    return "\n".join(out) + "\n"


def _frame_rate(fps: str) -> float:
    if "/" in fps:
        num, den = fps.split("/")
        return int(num) / int(den)
    return float(fps)


def microdvd(duration: int, script: str, lang: str, label: str,
             *, forced: bool = False, fps: str = "24") -> str:
    """MicroDVD: `{start}{end}text`, timed in *frames*, `|` between lines.

    The first line, `{1}{1}<fps>`, is the convention that says what a frame
    is; without it a reader has to guess the rate, and a guess of 23.976
    against a 25 fps video drifts by four per cent. It is the video's rate,
    because that is what the frames are counted in.
    """
    rate = _frame_rate(fps)
    out = [f"{{1}}{{1}}{rate:.3f}"]
    for start, end, text in cues(duration, script, lang, label, forced=forced):
        out.append(f"{{{int(round(start * rate))}}}{{{int(round(end * rate))}}}"
                   + text.replace("\n", "|"))
    return "\n".join(out) + "\n"


WRITERS = {"subrip": srt, "srt": srt, "webvtt": vtt, "vtt": vtt, "ass": ass,
           "ssa": ssa, "sami": sami}

_EXTENSIONS = {"srt": "srt", "subrip": "srt", "webvtt": "vtt", "vtt": "vtt",
               "ass": "ass", "ssa": "ssa", "sami": "smi", "microdvd": "sub"}


def extension(codec: str) -> str:
    """The sidecar extension a text codec is written with."""
    return _EXTENSIONS.get(codec, "srt")


def render(codec: str, duration: int, script: str, lang: str, label: str,
           *, forced: bool = False, fps: str = "24") -> tuple[str, str]:
    """Return (text, extension) for a subtitle track.

    Bitmap codecs (dvdsub, dvbsub, xsub) have no text form — they are produced
    by transcoding an SRT through ffmpeg, so this still hands back SubRip and
    `generate.py` does the conversion. `fps` is only read by MicroDVD, the one
    format timed in frames.
    """
    if codec in ("dvdsub", "dvbsub", "xsub", "mov_text"):
        return srt(duration, script, lang, label, forced=forced), "srt"
    if codec == "microdvd":
        return (microdvd(duration, script, lang, label, forced=forced,
                         fps=fps), "sub")
    writer = WRITERS.get(codec, srt)
    return writer(duration, script, lang, label, forced=forced), extension(codec)

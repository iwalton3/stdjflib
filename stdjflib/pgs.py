"""A PGS (.sup) writer.

The Blu-ray subtitle format, and the one most bitmap subtitles in the wild are
now. ffmpeg can demux and mux it (`sup`, and Matroska's `S_HDMV/PGS`) but has
no encoder, so like `vobsub.py` this builds the format directly from the same
three-level raster `vobsub.rasterise` produces.

A `.sup` is a flat run of segments, each `"PG" | PTS | DTS | type | size`:
a cue is one display set (presentation composition, window, palette, object,
end) at its start time and a second, empty composition at its end time that
clears it. Every cue is its own epoch, which is valid and keeps each display
set self-contained.

Format reference: the segment layout and the RLE are as implemented by
ffmpeg's `pgssubdec.c` and documented in the Blu-ray BD-ROM "HDMV"
presentation graphics description; `tests/test_subs.py` round-trips both
against a decoder written in the test.
"""

from __future__ import annotations

from . import vobsub

PCS, WDS, PDS, ODS, END = 0x16, 0x17, 0x14, 0x15, 0x80

# Raster index -> (Y, Cr, Cb, alpha), BT.709 limited range. Index 0 is the
# background and must be transparent: a decoder paints the whole object
# rectangle, so an opaque 0 is a black bar across the bottom of the picture.
PALETTE = {
    0: (16, 128, 128, 0),
    1: (235, 128, 128, 255),   # fill: white
    2: (16, 128, 128, 255),    # outline: black
}

# A segment's size field is 16 bits, and the object data shares an ODS with
# its 11-byte header on the first fragment.
_MAX_SEGMENT = 0xFFFF


def _segment(kind: int, pts_90k: int, payload: bytes) -> bytes:
    return (b"PG" + (pts_90k & 0xFFFFFFFF).to_bytes(4, "big")
            + b"\x00\x00\x00\x00"           # DTS: zero, as most writers do
            + bytes([kind]) + len(payload).to_bytes(2, "big") + payload)


# --------------------------------------------------------------------------
# RLE
# --------------------------------------------------------------------------

def _run(out: bytearray, color: int, count: int) -> None:
    """Append one run. Lengths above 16383 are split by the caller's loop."""
    if color == 0:
        if count < 64:
            out += bytes([0, count])
        else:
            out += bytes([0, 0x40 | (count >> 8), count & 0xFF])
    elif count == 1:
        out.append(color)
    elif count == 2:
        out += bytes([color, color])
    elif count < 64:
        out += bytes([0, 0x80 | count, color])
    else:
        out += bytes([0, 0xC0 | (count >> 8), count & 0xFF, color])


def encode_rle(rows: list[list[int]]) -> bytes:
    """Run-length encode an object, one end-of-line marker per row.

    A single non-zero pixel is the colour byte alone, which is why colour
    indices must be non-zero to be written that way and why 0 always takes
    the escaped form.
    """
    out = bytearray()
    for row in rows:
        i = 0
        while i < len(row):
            color = row[i]
            j = i
            while j < len(row) and row[j] == color and j - i < 0x3FFF:
                j += 1
            _run(out, color, j - i)
            i = j
        out += b"\x00\x00"
    return bytes(out)


# --------------------------------------------------------------------------
# Display sets
# --------------------------------------------------------------------------

def _pcs(width: int, height: int, number: int, objects: list[tuple[int, int]],
         epoch_start: bool) -> bytes:
    body = (width.to_bytes(2, "big") + height.to_bytes(2, "big")
            + b"\x10"                                   # frame rate: unused
            + (number & 0xFFFF).to_bytes(2, "big")
            + (b"\x80" if epoch_start else b"\x00")     # composition state
            + b"\x00"                                   # palette update flag
            + b"\x00"                                   # palette id
            + bytes([len(objects)]))
    for x, y in objects:
        body += (b"\x00\x00" + b"\x00" + b"\x00"    # object 0, window 0, uncropped
                 + x.to_bytes(2, "big") + y.to_bytes(2, "big"))
    return body


def _wds(x: int, y: int, w: int, h: int) -> bytes:
    return (b"\x01" + b"\x00" + x.to_bytes(2, "big") + y.to_bytes(2, "big")
            + w.to_bytes(2, "big") + h.to_bytes(2, "big"))


def _pds() -> bytes:
    body = b"\x00\x00"                                  # palette id, version
    for idx, (y, cr, cb, a) in sorted(PALETTE.items()):
        body += bytes([idx, y, cr, cb, a])
    return body


def _ods_fragments(width: int, height: int, rle: bytes) -> list[bytes]:
    """The object, split across as many ODS segments as its size needs.

    The 24-bit length on the first fragment counts the width and height as
    well as the RLE, and the sequence flag marks first (0x80) and last (0x40).
    """
    data = width.to_bytes(2, "big") + height.to_bytes(2, "big") + rle
    first_cap = _MAX_SEGMENT - 7        # id(2) version(1) flag(1) length(3)
    rest_cap = _MAX_SEGMENT - 4         # id(2) version(1) flag(1)
    chunks = [data[:first_cap]]
    pos = first_cap
    while pos < len(data):
        chunks.append(data[pos:pos + rest_cap])
        pos += rest_cap
    out = []
    for n, chunk in enumerate(chunks):
        flag = (0x80 if n == 0 else 0) | (0x40 if n == len(chunks) - 1 else 0)
        head = b"\x00\x00" + b"\x00" + bytes([flag])
        if n == 0:
            head += len(data).to_bytes(3, "big")
        out.append(head + chunk)
    return out


def display_set(rows: list[list[int]], x: int, y: int, width: int,
                height: int, start: float, end: float, number: int) -> bytes:
    """Show `rows` at (x, y) from `start` to `end`. Two compositions."""
    obj_h = len(rows)
    obj_w = len(rows[0]) if rows else 0
    on = int(start * 90000)
    off = int(end * 90000)
    out = bytearray()
    out += _segment(PCS, on, _pcs(width, height, number, [(x, y)], True))
    out += _segment(WDS, on, _wds(x, y, obj_w, obj_h))
    out += _segment(PDS, on, _pds())
    for frag in _ods_fragments(obj_w, obj_h, encode_rle(rows)):
        out += _segment(ODS, on, frag)
    out += _segment(END, on, b"")
    # The clear: same window, no objects.
    out += _segment(PCS, off, _pcs(width, height, number + 1, [], False))
    out += _segment(WDS, off, _wds(x, y, obj_w, obj_h))
    out += _segment(END, off, b"")
    return bytes(out)


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

def write(cues, out_path: str, width: int, height: int, font_file: str,
          *, ffmpeg: str = "ffmpeg", fontsize: int = 28) -> str:
    """Write `out_path` (a `.sup`) from (start_seconds, end_seconds, text) cues.

    The strip sits where `vobsub.write` puts it, so the two bitmap formats
    look the same on screen and a side-by-side comparison is meaningful.
    """
    strip_h = max(72, height // 6)
    strip_y = height - strip_h - max(16, height // 24)
    number = 0
    with open(out_path, "wb") as fh:
        # An empty composition at 0, so the stream starts at 0. Without it
        # ffmpeg rebases the .sup by its first cue when muxing it (every
        # input is shifted to start at zero unless -copyts), and every cue
        # of an embedded or .mks track lands that much early.
        fh.write(_segment(PCS, 0, _pcs(width, height, number, [], True))
                 + _segment(END, 0, b""))
        number += 1
        for start, end, text in cues:
            rows = vobsub.rasterise(text, width, strip_h, font_file,
                                    ffmpeg=ffmpeg, fontsize=fontsize)
            fh.write(display_set(rows, 0, strip_y, width, height,
                                 start, max(start + 0.5, end), number))
            number += 2
    return out_path

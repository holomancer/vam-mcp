"""The capture sampler is a MEASURING TOOL, and it had no tests at all.

Measured 2026-07-28: three consecutive image diffs came back as EXACTLY 0.0 across a change that
had visibly altered the frame. The decode was correct -- an independent decoder (Pillow) agreed on
every pixel. What was wrong was the SAMPLE SET: the sampler stepped by a fixed BYTE stride
(997 columns x 3 channels = 2991 bytes), which on a 1280-wide frame lands on exactly two columns,
pixel 0 and pixel 997, and on the SAME two columns of every frame at that width. Both were
legitimately black, so 1600 samples all read 0.0 and the instrument reported silence.

A tool that returns a confident number over a degenerate sample is worse than one that fails, so
these tests pin the property that matters: the sample set must COVER the frame.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

from scripts.safety_model_live import SAMPLE_COLUMNS, SAMPLE_ROWS, _png_grey_samples


def _chunk(tag: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body))


def _write_png(path: Path, width: int, height: int, bright_columns: range) -> None:
    """An 8-bit truecolour PNG, filter type 0, white in `bright_columns` and black elsewhere."""
    raw = bytearray()
    for _y in range(height):
        raw.append(0)  # filter: none
        for x in range(width):
            v = 255 if x in bright_columns else 0
            raw += bytes((v, v, v))
    body = (
        _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + _chunk(b"IDAT", zlib.compress(bytes(raw)))
        + _chunk(b"IEND", b"")
    )
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + body)


def test_a_bright_band_the_OLD_stride_stepped_over_is_seen(tmp_path: Path) -> None:
    # Columns 0 and 997 stay black -- exactly the two the byte-stride sampler used to read -- while
    # a third of the frame is pure white. The old sampler scored this frame as perfectly black.
    png = tmp_path / "band.png"
    _write_png(png, 1280, 800, range(400, 800))
    samples = _png_grey_samples(str(png))
    assert samples
    assert max(samples) == 255.0
    assert sum(samples) / len(samples) > 50.0


def test_the_sample_set_spans_the_whole_frame(tmp_path: Path) -> None:
    png = tmp_path / "grid.png"
    _write_png(png, 1280, 800, range(0, 0))
    samples = _png_grey_samples(str(png))
    # A grid, not a stripe: enough columns per row that a localised change cannot hide between them.
    assert len(samples) == SAMPLE_COLUMNS * (800 // max(1, 800 // SAMPLE_ROWS))


def test_a_NARROW_frame_never_samples_past_the_row(tmp_path: Path) -> None:
    # Fewer pixels than requested columns: the sampler must clamp rather than read off the end.
    png = tmp_path / "narrow.png"
    _write_png(png, 8, 4, range(0, 8))
    samples = _png_grey_samples(str(png))
    assert samples and all(v == 255.0 for v in samples)


def test_an_undecodable_file_yields_NO_samples(tmp_path: Path) -> None:
    # Never a confident zero: the black-frame guard treats [] as a failure, not as a black render.
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"not a png")
    assert _png_grey_samples(str(bad)) == []

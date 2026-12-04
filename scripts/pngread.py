# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Minimal stdlib PNG reader -- RGB rows, no Pillow.

Extracted rather than copied a third time: phase1_exit.py and p3_camera_spikes.py each grew their
own greyscale decoder, and a third divergent copy for the P3-06 colour work would be the point at
which they start disagreeing about what a pixel is.

Handles the 8-bit truecolour form Unity writes (colour type 2 or 6). Returns None when the file
cannot be decoded, which callers MUST treat as "no evidence" rather than as a passing check.
"""

from __future__ import annotations

import struct
import zlib


def read_rgb(path: str) -> tuple[int, int, list[bytes]] | None:
    """Decode ``path`` to ``(width, height, rows)`` where each row is packed RGB bytes."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return None
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return None

    pos, width, height, depth, colour, idat = 8, 0, 0, 0, 0, bytearray()
    while pos + 8 <= len(data):
        (length,) = struct.unpack(">I", data[pos : pos + 4])
        ctype = data[pos + 4 : pos + 8]
        body = data[pos + 8 : pos + 8 + length]
        if ctype == b"IHDR":
            width, height, depth, colour = struct.unpack(">IIBB", body[:10])
        elif ctype == b"IDAT":
            idat += body
        elif ctype == b"IEND":
            break
        pos += 12 + length

    if depth != 8 or colour not in (2, 6) or not idat or width <= 0 or height <= 0:
        return None
    channels = 3 if colour == 2 else 4
    try:
        raw = zlib.decompress(bytes(idat))
    except zlib.error:
        return None

    stride = width * channels
    prev = bytearray(stride)
    rows: list[bytes] = []
    off = 0
    for _ in range(height):
        if off >= len(raw):
            break
        filt = raw[off]
        line = bytearray(raw[off + 1 : off + 1 + stride])
        off += 1 + stride
        if len(line) < stride:
            break
        for i in range(stride):  # un-filter (PNG filter types 0-4)
            a = line[i - channels] if i >= channels else 0
            b = prev[i]
            c = prev[i - channels] if i >= channels else 0
            if filt == 1:
                line[i] = (line[i] + a) & 0xFF
            elif filt == 2:
                line[i] = (line[i] + b) & 0xFF
            elif filt == 3:
                line[i] = (line[i] + (a + b) // 2) & 0xFF
            elif filt == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pred = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pred) & 0xFF
        prev = line
        if channels == 3:
            rows.append(bytes(line))
        else:  # drop alpha
            rows.append(bytes(b for i, b in enumerate(line) if i % 4 != 3))
    if len(rows) != height:
        return None
    return width, height, rows


def pixel(rows: list[bytes], x: int, y: int) -> tuple[int, int, int]:
    """RGB at (x, y). No bounds checking -- callers iterate within the decoded size."""
    row = rows[y]
    i = x * 3
    return row[i], row[i + 1], row[i + 2]

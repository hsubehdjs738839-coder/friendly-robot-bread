#!/usr/bin/env python3
"""make.fun entry: one image of a friendly robot baking bread.

The entry program runs offline in the grading sandbox (Python 3.12, stdlib
only) and must write exactly one image to /output/entry.png: a whole PNG,
1024 x 1024 pixels, at most 1 MiB.

It decodes the bundled artwork (a WebP file) with the system libwebp
through ctypes and re-encodes it as PNG. If no WebP decoder is available
in the sandbox, it renders a procedural drawing of the same scene instead
so the entry still produces a valid image.
"""

import ctypes
import ctypes.util
import math
import os
import random
import struct
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(
    HERE,
    "media-generation-a-small-cute-friendly-kitchen-0-f04bc8ec-cf85-435c-8928-a5563b653b6e.webp",
)
OUT = "/output/entry.png"
W = H = 1024
MAX_BYTES = 1000000  # stay safely under the 1 MiB gate


# ---------------------------------------------------------------- PNG writing

def _chunk(kind, data):
    out = struct.pack(">I", len(data)) + kind + data
    return out + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


def png_rgb(w, h, rgb, filter_type=0):
    raw = bytearray()
    stride = w * 3
    prev = bytes(stride)
    for y in range(h):
        row = rgb[y * stride:(y + 1) * stride]
        if filter_type == 0:
            raw.append(0)
            raw += row
        else:  # filter 2 (Up)
            raw.append(2)
            raw += bytes((b - p) & 0xFF for b, p in zip(row, prev))
            prev = row
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr)
            + _chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + _chunk(b"IEND", b""))


def png_palette(w, h, idx, palette):
    raw = bytearray()
    for y in range(h):
        raw.append(0)
        raw += idx[y * w:(y + 1) * w]
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 3, 0, 0, 0)
    plte = b"".join(bytes(c) for c in palette)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"PLTE", plte)
            + _chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + _chunk(b"IEND", b""))


# ---------------------------------------------------------------- WebP decode

def decode_webp(data):
    """Return (width, height, rgba bytes) or None if no decoder is present."""
    names = ["libwebp.so.7", "libwebp.so", "libwebp"]
    found = ctypes.util.find_library("webp")
    if found:
        names.append(found)
    for name in names:
        try:
            lib = ctypes.CDLL(name)
        except OSError:
            continue
        try:
            lib.WebPDecodeRGBA.restype = ctypes.c_void_p
            lib.WebPDecodeRGBA.argtypes = [
                ctypes.c_char_p, ctypes.c_size_t,
                ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
            ]
            lib.WebPFree.argtypes = [ctypes.c_void_p]
            lib.WebPFree.restype = None
        except AttributeError:
            continue
        w = ctypes.c_int(0)
        h = ctypes.c_int(0)
        ptr = lib.WebPDecodeRGBA(data, len(data), ctypes.byref(w), ctypes.byref(h))
        if not ptr:
            continue
        try:
            rgba = ctypes.string_at(ptr, w.value * h.value * 4)
        finally:
            lib.WebPFree(ptr)
        return w.value, h.value, rgba
    return None


def rgba_to_rgb(rgba, w, h):
    rgb = bytearray(w * h * 3)
    for i in range(w * h):
        r, g, b, a = rgba[4 * i], rgba[4 * i + 1], rgba[4 * i + 2], rgba[4 * i + 3]
        if a < 255:
            r = (r * a + 255 * (255 - a)) // 255
            g = (g * a + 255 * (255 - a)) // 255
            b = (b * a + 255 * (255 - a)) // 255
        o = 3 * i
        rgb[o] = r
        rgb[o + 1] = g
        rgb[o + 2] = b
    return bytes(rgb)


def resize_nearest(rgb, w, h, tw, th):
    out = bytearray(tw * th * 3)
    for y in range(th):
        sy = y * h // th
        for x in range(tw):
            sx = x * w // tw
            s = (sy * w + sx) * 3
            d = (y * tw + x) * 3
            out[d] = rgb[s]
            out[d + 1] = rgb[s + 1]
            out[d + 2] = rgb[s + 2]
    return bytes(out)


# ------------------------------------------------------- palette quantization

def _box_range(items):
    mins = [32, 32, 32]
    maxs = [-1, -1, -1]
    for key, _ in items:
        for ch in range(3):
            v = key[ch]
            if v < mins[ch]:
                mins[ch] = v
            if v > maxs[ch]:
                maxs[ch] = v
    return [maxs[ch] - mins[ch] for ch in range(3)]


def quantize(rgb, w, h, colors=256):
    hist = {}
    for i in range(0, len(rgb), 3):
        key = (rgb[i] >> 3, rgb[i + 1] >> 3, rgb[i + 2] >> 3)
        hist[key] = hist.get(key, 0) + 1
    boxes = [[list(hist.items()), None]]
    boxes[0][1] = _box_range(boxes[0][0])
    while len(boxes) < colors:
        best = -1
        best_range = 0
        for bi, (items, ranges) in enumerate(boxes):
            if len(items) < 2:
                continue
            r = max(ranges)
            if r > best_range:
                best_range = r
                best = bi
        if best < 0:
            break
        items, _ = boxes.pop(best)
        ch = max(range(3), key=lambda c: _box_range(items)[c])
        items.sort(key=lambda kc: kc[0][ch])
        total = sum(c for _, c in items)
        acc = 0
        cut = len(items) // 2
        for i, (_, c) in enumerate(items):
            acc += c
            if acc >= total // 2:
                cut = i + 1
                break
        cut = max(1, min(len(items) - 1, cut))
        for part in (items[:cut], items[cut:]):
            boxes.append([part, _box_range(part)])
    palette = []
    lookup = {}
    for pi, (items, _) in enumerate(boxes):
        total = sum(c for _, c in items)
        avg = tuple(sum(k[ch] * c for k, c in items) // total for ch in range(3))
        palette.append(tuple((v << 3) | 4 for v in avg))
        for key, _ in items:
            lookup[key] = pi
    idx = bytes(
        lookup[(rgb[i] >> 3, rgb[i + 1] >> 3, rgb[i + 2] >> 3)]
        for i in range(0, len(rgb), 3)
    )
    return idx, palette


# ------------------------------------------------------- procedural fallback

def _fill_rect(rgb, x0, y0, x1, y1, col):
    x0 = max(0, x0)
    y0 = max(0, y0)
    x1 = min(W, x1)
    y1 = min(H, y1)
    if x1 <= x0 or y1 <= y0:
        return
    row = bytes(col) * (x1 - x0)
    for y in range(y0, y1):
        o = y * W * 3 + x0 * 3
        rgb[o:o + (x1 - x0) * 3] = row


def _fill_ellipse(rgb, cx, cy, rx, ry, col):
    for y in range(max(0, cy - ry), min(H, cy + ry + 1)):
        dy = (y - cy) / ry
        dx = rx * math.sqrt(max(0.0, 1.0 - dy * dy))
        x0 = max(0, int(cx - dx))
        x1 = min(W, int(cx + dx) + 1)
        o = y * W * 3 + x0 * 3
        rgb[o:o + (x1 - x0) * 3] = bytes(col) * (x1 - x0)


def draw_robot():
    """A small cute kitchen robot, covered in flour, holding a lopsided loaf."""
    rgb = bytearray(W * H * 3)
    top = (255, 243, 220)
    bot = (248, 205, 158)
    for y in range(H):
        t = y / (H - 1)
        col = tuple(int(top[c] + (bot[c] - top[c]) * t) for c in range(3))
        o = y * W * 3
        rgb[o:o + W * 3] = bytes(col) * W
    _fill_rect(rgb, 0, 790, W, H, (198, 142, 92))
    _fill_rect(rgb, 0, 790, W, 800, (170, 116, 72))
    _fill_ellipse(rgb, 512, 235, 118, 58, (255, 255, 255))
    _fill_rect(rgb, 418, 205, 606, 262, (255, 255, 255))
    _fill_ellipse(rgb, 512, 262, 96, 26, (238, 238, 238))
    _fill_ellipse(rgb, 512, 360, 132, 128, (110, 205, 192))
    _fill_ellipse(rgb, 462, 348, 34, 42, (255, 255, 255))
    _fill_ellipse(rgb, 562, 348, 34, 42, (255, 255, 255))
    _fill_ellipse(rgb, 466, 354, 15, 20, (40, 48, 56))
    _fill_ellipse(rgb, 566, 354, 15, 20, (40, 48, 56))
    _fill_ellipse(rgb, 471, 346, 5, 7, (255, 255, 255))
    _fill_ellipse(rgb, 571, 346, 5, 7, (255, 255, 255))
    _fill_ellipse(rgb, 408, 408, 22, 16, (255, 150, 150))
    _fill_ellipse(rgb, 616, 408, 22, 16, (255, 150, 150))
    _fill_ellipse(rgb, 512, 420, 46, 20, (52, 58, 64))
    _fill_ellipse(rgb, 512, 412, 46, 20, (110, 205, 192))
    _fill_rect(rgb, 372, 480, 652, 800, (94, 196, 184))
    _fill_ellipse(rgb, 372, 480, 60, 60, (94, 196, 184))
    _fill_ellipse(rgb, 652, 480, 60, 60, (94, 196, 184))
    _fill_ellipse(rgb, 512, 640, 96, 118, (150, 220, 208))
    _fill_rect(rgb, 300, 580, 420, 626, (94, 196, 184))
    _fill_rect(rgb, 604, 580, 724, 626, (94, 196, 184))
    _fill_ellipse(rgb, 300, 603, 26, 26, (94, 196, 184))
    _fill_ellipse(rgb, 724, 603, 26, 26, (94, 196, 184))
    _fill_ellipse(rgb, 512, 668, 138, 84, (196, 134, 74))
    _fill_ellipse(rgb, 556, 640, 88, 58, (214, 158, 92))
    _fill_ellipse(rgb, 470, 636, 12, 5, (146, 96, 52))
    _fill_ellipse(rgb, 512, 626, 12, 5, (146, 96, 52))
    _fill_ellipse(rgb, 552, 638, 12, 5, (146, 96, 52))
    rnd = random.Random(20261217)
    for _ in range(160):
        x = rnd.randrange(0, W)
        y = rnd.randrange(120, 780)
        r = rnd.choice((1, 2, 2, 3))
        _fill_ellipse(rgb, x, y, r, r, (255, 255, 255))
    return bytes(rgb)


# --------------------------------------------------------------------- entry

def encode_entry(rgb):
    best = None
    for filter_type in (0, 2):
        data = png_rgb(W, H, rgb, filter_type)
        if best is None or len(data) < len(best):
            best = data
    if len(best) <= MAX_BYTES:
        return best, "rgb"
    for colors in (256, 128, 64):
        idx, palette = quantize(rgb, W, H, colors)
        data = png_palette(W, H, idx, palette)
        if len(data) < len(best):
            best = data
        if len(data) <= MAX_BYTES:
            return data, "palette-%d" % colors
    return best, "rgb-oversize"


def main():
    rgb = None
    try:
        with open(SRC, "rb") as f:
            data = f.read()
        decoded = decode_webp(data)
        if decoded is not None:
            w, h, rgba = decoded
            rgb = rgba_to_rgb(rgba, w, h)
            if (w, h) != (W, H):
                rgb = resize_nearest(rgb, w, h, W, H)
            print("decoded bundled webp: %dx%d" % (w, h))
        else:
            print("no webp decoder available in this sandbox")
    except Exception as exc:
        print("webp decode failed: %r" % (exc,))
    if rgb is None:
        print("rendering procedural fallback image")
        rgb = draw_robot()
    os.makedirs("/output", exist_ok=True)
    png, kind = encode_entry(rgb)
    with open(OUT, "wb") as f:
        f.write(png)
    print("wrote %s: %d bytes (%s)" % (OUT, len(png), kind))
    if len(png) > 1048576:
        print("WARNING: entry.png is larger than 1 MiB")


if __name__ == "__main__":
    main()

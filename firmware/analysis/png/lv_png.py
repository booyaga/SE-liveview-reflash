"""lv_png.py - PNG encoder for the Sony Ericsson LiveView MN800 stock firmware
(SWRV 1.0.A.0.16, reports 0.0.6).  Uses only zlib/struct.  Pure data generation: talks to no device.

Limits come from the firmware disassembly (see FINDINGS.md in this folder):

  * decoder 0x08014FD0 needs  width*height*channels <= outsize  (0x0801511E..0x08015124),
    and the inflated stream height*(width*channels+1) <= outsize (0x080153FC..0x08015400);
    outsize is 0x4C98 = 19608 for DISPLAYBITMAP (msg 19, 0x0800596E) and 0x1000 = 4096 for
    every other image path (panel, menu icons, status bar ...).
  * a whole LiveView message must be <= 10000 bytes (0x08005898..0x080058A0), so a msg-19
    PNG must be <= 9991 bytes.
  * only 8-bit samples render correctly; colour types 0 (grey), 2 (RGB), 3 (palette) are the
    useful ones.  128x128 RGB (49152 bytes) can never fit: that is what produces the "!" box.

So a full-screen image is sent either as ONE 128x128 8-bit palette/grey PNG (if it compresses
to <= 9991 bytes) or as several RGB strips drawn at (0, y) with separate DISPLAYBITMAP messages.

Pixel input everywhere: a bytes-like object of width*height*3 RGB bytes, row-major.
"""
import struct
import zlib

MSG_MAX = 10000                    # whole message, 6-byte header included
BITMAP_PNG_MAX = MSG_MAX - 6 - 3   # msg 19 payload = x, y, flag, PNG  -> 9991
BUF_BITMAP = 0x4C98                # 19608, decode buffer size passed for msg 19
BUF_ICON = 0x1000                  # 4096, decode buffer size for every other image
SIG = b"\x89PNG\r\n\x1a\n"
CHANNELS = {0: 1, 2: 3, 3: 1}


def _chunk(ctype, data):
    return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)


def _paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    return a if pa <= pb and pa <= pc else (b if pb <= pc else c)


def _filter_rows(raw, width, height, bpp, adaptive):
    """Prefix every scanline with a filter byte.  adaptive=False -> filter 0 everywhere (what the
    firmware's own palette resources use); True -> per-row best of 0/1/2/4 (min sum of abs)."""
    stride = width * bpp
    out = bytearray()
    prev = bytes(stride)
    for y in range(height):
        row = raw[y * stride:(y + 1) * stride]
        if not adaptive:
            out += b"\x00" + row
        else:
            cands = [
                (0, row),
                (1, bytes((row[i] - (row[i - bpp] if i >= bpp else 0)) & 255 for i in range(stride))),
                (2, bytes((row[i] - prev[i]) & 255 for i in range(stride))),
                (4, bytes((row[i] - _paeth(row[i - bpp] if i >= bpp else 0, prev[i],
                                           prev[i - bpp] if i >= bpp else 0)) & 255 for i in range(stride))),
            ]
            ftype, data = min(cands, key=lambda c: sum(min(v, 256 - v) for v in c[1]))
            out.append(ftype)
            out += data
        prev = row
    return bytes(out)


def encode_png(width, height, data, color_type=2, palette=None, adaptive=None, outsize=BUF_BITMAP,
               max_bytes=BITMAP_PNG_MAX):
    """Build a PNG the LiveView decoder accepts, or raise ValueError saying which limit it breaks.

    color_type 2: data = RGB888 bytes.   color_type 0: data = 8-bit grey bytes.
    color_type 3: data = 8-bit palette indices, palette = list of (r, g, b), 1..256 entries.
    Output: signature, IHDR (8-bit, non-interlaced), [PLTE], one IDAT (plain zlib stream, no
    preset dictionary), IEND.  Nothing else is needed; ancillary chunks are skipped by the watch.
    """
    if color_type not in CHANNELS:
        raise ValueError("use colour type 0, 2 or 3")
    ch = CHANNELS[color_type]
    data = bytes(data)
    if len(data) != width * height * ch:
        raise ValueError("pixel data length does not match width*height*channels")
    if width * ch > 512:
        raise ValueError("scanline longer than the 512-byte row buffer on the watch's stack")
    if width * height * ch > outsize:
        raise ValueError("width*height*channels = %d > %d: the watch would draw the '!' placeholder"
                         % (width * height * ch, outsize))
    if height * (width * ch + 1) > outsize:
        raise ValueError("inflated size %d > %d: the watch would abort the decode and draw nothing"
                         % (height * (width * ch + 1), outsize))
    if adaptive is None:
        adaptive = color_type != 3
    png = SIG + _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0))
    if color_type == 3:
        if not palette or len(palette) > 256:
            raise ValueError("palette must have 1..256 entries")
        if max(data) >= len(palette):
            raise ValueError("palette index out of range")
        png += _chunk(b"PLTE", b"".join(bytes(c[:3]) for c in palette))
    png += _chunk(b"IDAT", zlib.compress(_filter_rows(data, width, height, ch, adaptive), 9))
    png += _chunk(b"IEND", b"")
    if max_bytes is not None and len(png) > max_bytes:
        raise ValueError("PNG is %d bytes, limit %d (10000-byte message buffer)" % (len(png), max_bytes))
    return png


def rgb565_mask(rgb):
    """Drop the bits the display discards anyway (blit keeps R>>3, G>>2, B>>3): smaller files."""
    rgb = bytearray(rgb)
    for i in range(0, len(rgb), 3):
        rgb[i] &= 0xF8
        rgb[i + 1] &= 0xFC
        rgb[i + 2] &= 0xF8
    return bytes(rgb)


def to_palette(rgb, max_colors=256):
    """Exact palette if the image has <= max_colors distinct colours, else None."""
    index, pal, out = {}, [], bytearray()
    for i in range(0, len(rgb), 3):
        c = bytes(rgb[i:i + 3])
        k = index.get(c)
        if k is None:
            if len(pal) >= max_colors:
                return None
            k = index[c] = len(pal)
            pal.append(tuple(c))
        out.append(k)
    return bytes(out), pal


def encode_tiles(width, height, rgb, x0=0, y0=0, outsize=BUF_BITMAP, max_bytes=BITMAP_PNG_MAX):
    """Return [(x, y, png), ...] covering the image; each PNG is valid for one DISPLAYBITMAP.

    One palette PNG if the image has <= 256 colours and fits, otherwise horizontal RGB strips
    whose height is reduced until every strip satisfies both the buffer and the message limit.
    """
    rgb = rgb565_mask(rgb)
    pal = to_palette(rgb)
    if pal is not None:
        try:
            return [(x0, y0, encode_png(width, height, pal[0], 3, pal[1], outsize=outsize, max_bytes=max_bytes))]
        except ValueError:
            pass
    tiles, y = [], 0
    rows_max = max(1, min(outsize // (width * 3 + 1), height))
    while y < height:
        rows = min(rows_max, height - y)
        while True:
            try:
                png = encode_png(width, rows, rgb[y * width * 3:(y + rows) * width * 3], 2,
                                 outsize=outsize, max_bytes=max_bytes)
                break
            except ValueError:
                if rows == 1:
                    raise
                rows = max(1, rows * 3 // 4)
        tiles.append((x0, y0 + y, png))
        y += rows
    return tiles


def lv_message(msg_id, payload):
    """LiveView framing: id, header length (4), big-endian payload length, payload."""
    return struct.pack(">BBL", msg_id, 4, len(payload)) + payload


def display_bitmap_message(x, y, png):
    """Message 19.  Only drawn after SETMENUSIZE(0); the third byte must be exactly 1."""
    msg = lv_message(19, struct.pack(">BBB", x, y, 1) + png)
    if len(msg) > MSG_MAX:
        raise ValueError("message is %d bytes, the watch drops anything over %d" % (len(msg), MSG_MAX))
    return msg


if __name__ == "__main__":
    import random
    W = H = 128
    # 1. smooth gradient: needs RGB strips
    grad = bytes(v for yy in range(H) for xx in range(W) for v in (xx * 2, yy * 2, (xx + yy)))
    t = encode_tiles(W, H, grad)
    print("gradient 128x128 ->", [(x, y, len(p)) for x, y, p in t])
    # 2. few colours: one palette PNG
    flat = bytes(v for yy in range(H) for xx in range(W)
                 for v in ((255, 0, 0) if (xx // 16 + yy // 16) & 1 else (0, 0, 64)))
    t = encode_tiles(W, H, flat)
    print("checker 128x128  ->", [(x, y, len(p)) for x, y, p in t])
    # 3. worst case noise: many thin strips, still legal
    random.seed(1)
    noise = bytes(random.randrange(256) for _ in range(W * H * 3))
    t = encode_tiles(W, H, noise)
    print("noise 128x128    ->", len(t), "strips, largest", max(len(p) for _, _, p in t), "bytes")
    # 4. small icon for the 4096-byte paths (panel / menu / status bar)
    icon = bytes(v for yy in range(36) for xx in range(36) for v in (xx * 7, yy * 7, 128))
    print("icon 36x36 RGB   ->", len(encode_png(36, 36, rgb565_mask(icon), 2, outsize=BUF_ICON)), "bytes")
    try:
        encode_png(W, H, grad, 2)
    except ValueError as e:
        print("128x128 RGB in one PNG ->", e)

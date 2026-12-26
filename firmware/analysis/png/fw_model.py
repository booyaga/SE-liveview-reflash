"""fw_model.py - Python model of the LiveView stock PNG decoder (0x08014FD0) and blit (0x0801B694),
written from the disassembly.  It is a MODEL (my reading of the code), not an emulation: it is used
to cross-check the findings against the embedded resources, the two reference PNGs and lv_png.py.
Talks to no device.

  python fw_model.py            run the self-checks
  python fw_model.py FILE.png   say what the watch would do with FILE.png sent as DISPLAYBITMAP
"""
import glob, os, struct, sys, zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
IMG = sorted(glob.glob(os.path.join(ROOT, "firmware", "stock", "firmware_*_a.bin")))[-1]
BASE = 0x08003000
FW = open(IMG, "rb").read()
SIG = FW[0x08032C80 - BASE:0x08032C80 - BASE + 8]          # signature table the decoder compares with
PLACEHOLDER = FW[0x08032D40 - BASE:0x08032D40 - BASE + 0x81]  # 48x48 "!" PNG copied in at 0x08014FEA
CH = [1, 0, 3, 1, 2, 0, 4, 2]                               # tbb table 0x080150C6 (index 7 = odd RGB565 mode)
LB = [3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31, 35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195, 227, 258]
LE = [0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0]
DB = [1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193, 257, 385, 513, 769, 1025, 1537, 2049, 3073, 4097,
      6145, 8193, 12289, 16385, 24577]
DE = [0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13]
ORDER = [16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15]   # 0x0803585C


class Fail(Exception):
    pass


def be32(b, o):
    return struct.unpack_from(">I", b, o)[0]


class Bits:
    """Bit reader as in the firmware: past the end it silently returns zeros (0x080152DC)."""
    def __init__(s, data):
        s.d, s.pos, s.bit = data, 0, 0

    def get(s, n):
        v = 0
        for i in range(n):
            if s.pos <= len(s.d):
                b = s.d[s.pos] if s.pos < len(s.d) else 0
                v |= ((b >> s.bit) & 1) << i
                s.bit += 1
                if s.bit == 8:
                    s.bit, s.pos = 0, s.pos + 1
        return v


def tree(lengths, maxbits):
    count = [0] * (maxbits + 2)
    for l in lengths:
        if l > maxbits:
            raise Fail("code length too long")
        count[l] += 1
    count[0] = 0
    nxt, code = [0] * (maxbits + 2), 0
    for b in range(1, maxbits + 1):
        code = (code + count[b - 1]) << 1
        nxt[b] = code
    t = {}
    for sym, l in enumerate(lengths):
        if l:
            t[(l, nxt[l])] = sym
            nxt[l] += 1
    return t


def sym(br, t):
    code = 0
    for l in range(1, 17):
        code = (code << 1) | br.get(1)
        if (l, code) in t:
            return t[(l, code)]
    raise Fail("bad huffman code")


def inflate(data, outsize):
    """0x080152CC..0x08015662 for colour types other than 7."""
    br, out = Bits(data), bytearray()
    guard = 0
    while True:
        hdr = br.get(3)
        btype = hdr & 6
        if btype == 6:
            raise Fail("deflate block type 3")
        if btype == 0:                                   # stored, 0x0801533E
            if br.bit:
                br.bit, br.pos = 0, br.pos + 1
            n = data[br.pos] | (data[br.pos + 1] << 8)   # NLEN is skipped, not checked
            br.pos += 4
            if outsize < len(out) + n:
                raise Fail("stored block overflows the output buffer (return -2)")
            out += data[br.pos:br.pos + n]
            br.pos += n
        else:
            if btype == 2:                               # fixed, 0x08014A64
                lt = tree([8] * 144 + [9] * 112 + [7] * 24 + [8] * 8, 15)
                dt = tree([5] * 32, 15)
            else:                                        # dynamic, 0x080146D0
                hlit, hdist, hclen = br.get(5) + 257, br.get(5) + 1, br.get(4) + 4
                cl = [0] * 19
                for i in range(hclen):
                    cl[ORDER[i]] = br.get(3)
                ct, lens = tree(cl, 7), []
                while len(lens) < hlit + hdist:
                    s = sym(br, ct)
                    if s < 16:
                        lens.append(s)
                    elif s == 16:
                        lens += [lens[-1] if lens else 0] * (3 + br.get(2))
                    elif s == 17:
                        lens += [0] * (3 + br.get(3))
                    else:
                        lens += [0] * (11 + br.get(7))
                    if len(lens) > hlit + hdist:
                        raise Fail("code length repeat overruns")
                if hlit > 288 or lens[256] == 0:
                    raise Fail("bad literal tree")
                lt, dt = tree(lens[:hlit], 15), tree(lens[hlit:], 15)
            while True:
                guard += 1
                if guard > 4000000:
                    raise Fail("runaway stream (the watch would hang)")
                s = sym(br, lt)
                if s == 256:
                    break
                if s < 256:
                    if len(out) >= outsize:              # 0x080153FC
                        raise Fail("inflated data exceeds the output buffer")
                    out.append(s)
                elif s < 286:
                    n = LB[s - 257] + br.get(LE[s - 257])
                    d = sym(br, dt)
                    if d >= 30:
                        raise Fail("distance code >= 30")
                    dist = DB[d] + br.get(DE[d])
                    if dist > len(out):
                        raise Fail("distance before start of buffer (watch would copy stray RAM)")
                    for _ in range(n):                   # no bounds check in the copy loop, 0x0801564E
                        out.append(out[-dist])
        if hdr & 1:
            return bytes(out)


def unfilter(raw, w, h, ct, bd, interlace):
    """0x08014EC0 + 0x08014AEC."""
    bits = CH[ct] * bd & 0xFF
    if bits == 0:
        raise Fail("colour type/bit depth gives 0 bits per pixel")
    if interlace:
        raise Fail("interlaced")
    bw, stride = (bits + 7) // 8, (bits * w + 7) >> 3
    if stride > 512:
        raise Fail("row longer than 512 bytes: stack buffer overflow on the watch")
    out, prev = bytearray(), bytes(stride)
    if len(raw) < h * (stride + 1):
        raw = raw + bytes(h * (stride + 1) - len(raw))   # watch reads whatever was in the buffer
    for y in range(h):
        f = raw[y * (stride + 1)]
        line = raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)]
        rec = bytearray(stride)
        for i in range(stride):
            a = rec[i - bw] if i >= bw else 0
            b = prev[i]
            c = prev[i - bw] if i >= bw else 0
            if f == 0:
                p = 0
            elif f == 1:
                p = a
            elif f == 2:
                p = b
            elif f == 3:
                p = (a + b) >> 1
            elif f == 4:
                pp = a + b - c
                pa, pb, pc = abs(pp - a), abs(pp - b), abs(pp - c)
                p = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
            else:
                raise Fail("filter type %d" % f)
            rec[i] = (line[i] + p) & 255
        out += rec
        prev = rec
    return bytes(out)


def decode(png, outsize, length=None):
    """Returns dict(result=..., placeholder=bool, w,h,ct,bd,pixels,palette) or raises Fail.
    `length` is the length the caller passes; msg 19 passes the true PNG length minus 6 (0x08024488)."""
    buf = bytearray(png) + bytes(64)
    r5 = len(png) if length is None else length
    pos, placeholder = 0, False
    while True:
        if r5 < 0x10:
            raise Fail("shorter than 16 bytes")
        if buf[pos:pos + 8] != SIG:
            raise Fail("bad signature")
        p, r3 = pos + 8, r5 - 8
        if r3 < 8 or r3 < be32(buf, p) + 8:
            raise Fail("first chunk does not fit")
        clen, ctype = be32(buf, p), buf[p + 4:p + 8]
        p += 8
        r5 = r3 - 8
        if ctype != b"IHDR" or clen < 13:
            raise Fail("first chunk is not IHDR")
        ihdr = bytes(buf[p:p + 13])
        p += clen + 4                                     # CRC skipped, never checked
        w, h, bd, ct, comp, filt, il = struct.unpack(">IIBBBBB", ihdr)
        if filt != 0:
            raise Fail("IHDR filter method != 0")
        ch = CH[ct] if ct <= 7 else 0
        if outsize < w * h * ch:                          # 0x08015122
            if outsize <= 0x900:
                raise Fail("too big for a small buffer")
            p -= 8
            r5 += 8
            if r5 < 0x82:
                raise Fail("too big and no room for the placeholder")
            buf[p:p + 0x81] = PLACEHOLDER                 # 0x08014FEA
            pos, placeholder = p, True
            continue
        break
    start, idat, palette, bkgd = pos, 0, None, False
    if ct & 1:
        palette = []
    while True:                                           # chunk loop 0x08015150
        if r5 < 8 or r5 < be32(buf, p) + 8:
            raise Fail("chunk walk ran out of length (the watch would spin/hang here)")
        clen, ctype = be32(buf, p), bytes(buf[p + 4:p + 8])
        p += 8
        r5 -= 8                                           # only 8 per chunk: data length is not subtracted
        if ctype == b"IDAT":
            buf[start + idat:start + idat + clen] = buf[p:p + clen]   # concatenated in place over the PNG
            idat += clen
        elif ctype == b"IEND":
            break
        elif ctype == b"PLTE":
            n = clen // 3
            if n * 3 != clen or n > 256 or n == 0:
                raise Fail("bad PLTE length")
            palette = [tuple(buf[p + 3 * i:p + 3 * i + 3]) for i in range(n)]
        elif ctype == b"bKGD":
            bkgd = True
        p += clen + 4
    z = bytes(buf[start:start + idat])
    if (z[0] & 0x0F) != 8:
        raise Fail("zlib CM != 8")
    if z[1] & 0x20:
        raise Fail("FDICT set (the watch skips 8 bytes and has no dictionary: garbage)")
    raw = inflate(z[2:], outsize)
    if ct == 7:
        raise Fail("colour type 7 takes the unfinished RGB565 path; neither blit can draw it")
    pix = unfilter(raw, w, h, ct, bd, il)
    return dict(placeholder=placeholder, w=w, h=h, ct=ct, bd=bd, pixels=pix, palette=palette, bkgd=bkgd)


def blit565(d):
    """0x0801B694 at 1:1 scale: list of RGB565 values the SPI stream would carry."""
    bpp = (CH[d["ct"]] * d["bd"]) >> 3
    out, pix, pal = [], d["pixels"], d["palette"] or []
    for i in range(d["w"] * d["h"]):
        o = i * bpp
        ct = d["ct"]
        if ct == 0:
            r = g = b = pix[o]
        elif ct in (2, 6):
            r, g, b = pix[o], pix[o + 1], pix[o + 2]      # alpha byte of type 6 is never read here
        elif ct == 3:
            idx = pix[o]
            r, g, b = pal[idx] if idx < len(pal) else (0, 0, 0)
        elif ct == 4:
            v = pix[o]                                    # grey used as its own alpha: v*v/255
            r = g = b = 0 if v == 0 else (v if v >= 255 else v * v // 255)
        else:
            r = g = b = 0
        out.append(((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3))
    return out


def reference(png):
    """Plain standards-based decode for comparison (8-bit, non-interlaced only)."""
    p, idat, ihdr = 8, b"", None
    while p < len(png):
        n, t = be32(png, p), png[p + 4:p + 8]
        if t == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", png[p + 8:p + 21])
        elif t == b"IDAT":
            idat += png[p + 8:p + 8 + n]
        p += 12 + n
        if t == b"IEND":
            break
    w, h, bd, ct, _, _, il = ihdr
    return unfilter(zlib.decompress(idat), w, h, ct, bd, il)


def verdict(png, outsize=0x4C98, msg19=True):
    try:
        d = decode(png, outsize, len(png) - 6 if msg19 else None)
    except Fail as e:
        return "REJECTED, nothing drawn (%s)" % e
    if d["placeholder"]:
        return "PLACEHOLDER '!' %dx%d drawn instead" % (d["w"], d["h"])
    note = "" if d["bd"] == 8 and d["ct"] in (0, 2, 3) else "  [decodes, but blit mishandles this format]"
    return "OK %dx%d ct=%d bd=%d%s" % (d["w"], d["h"], d["ct"], d["bd"], note)


if __name__ == "__main__":
    if len(sys.argv) > 1:
        for f in sys.argv[1:]:
            b = open(f, "rb").read()
            print("%-28s %6d B  msg19: %s" % (os.path.basename(f), len(b), verdict(b)))
            print("%-28s %6s    4096-byte paths: %s" % ("", "", verdict(b, 0x1000, False)))
        sys.exit()
    # 1. every embedded PNG must decode in the model and match a standards decode
    n = bad = 0
    p = FW.find(SIG)
    while p >= 0:
        if FW[p + 12:p + 16] == b"IHDR":
            end = FW.find(b"IEND", p) + 8
            png = FW[p:end]
            n += 1
            try:
                d = decode(png, 0x4C98)
                ok = (not d["placeholder"]) and d["pixels"] == reference(png)
            except Fail as e:
                ok = False
                print("  %08x model failed: %s" % (BASE + p, e))
            bad += not ok
        p = FW.find(SIG, p + 1)
    print("embedded PNGs: %d checked, %d mismatching the standards decode" % (n, bad))
    # 2. the "!" placeholder itself
    d = decode(PLACEHOLDER, 0x900)
    print("placeholder resource 0x08032D40: %dx%d ct=%d, palette %s" % (d["w"], d["h"], d["ct"], d["palette"]))
    # 3. reference PNGs and synthetic cases
    import lv_png
    ref = os.path.join(ROOT, "reference", "adq", "liveview")
    cases = [("adq test36.png (36x36 RGB)", open(os.path.join(ref, "test36.png"), "rb").read()),
             ("adq test128.png (128x128 RGB)", open(os.path.join(ref, "test128.png"), "rb").read())]

    def raw_png(w, h, ct, ch, level=6):
        rows = b"".join(b"\x00" + bytes((x * 3 + y * 5 + c * 40) & 255 for x in range(w) for c in range(ch)) for y in range(h))
        return (lv_png.SIG + lv_png._chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, ct, 0, 0, 0))
                + lv_png._chunk(b"IDAT", zlib.compress(rows, level)) + lv_png._chunk(b"IEND", b""))
    cases += [("hand-made 128x128 RGB, filter 0", raw_png(128, 128, 2, 3)),
              ("hand-made 128x128 RGBA, filter 0", raw_png(128, 128, 6, 4)),
              ("hand-made 128x128 grey", raw_png(128, 128, 0, 1)),
              ("hand-made 128x50 RGB", raw_png(128, 50, 2, 3)),
              ("hand-made 128x51 RGB", raw_png(128, 51, 2, 3)),
              ("hand-made 80x80 RGB", raw_png(80, 80, 2, 3)),
              ("hand-made 80x80 RGB, stored blocks", raw_png(80, 80, 2, 3, 0)),
              ("hand-made 70x70 RGBA", raw_png(70, 70, 6, 4))]
    grad = bytes(v for yy in range(128) for xx in range(128) for v in (xx * 2, yy * 2, xx + yy))
    for x, y, png in lv_png.encode_tiles(128, 128, grad):
        cases.append(("lv_png strip at y=%d" % y, png))
    flat = bytes(v for yy in range(128) for xx in range(128) for v in ((255, 0, 0) if (xx // 16 + yy // 16) & 1 else (0, 0, 64)))
    cases.append(("lv_png 128x128 palette", lv_png.encode_tiles(128, 128, flat)[0][2]))
    for name, png in cases:
        print("%-36s %6d B  msg19: %-58s | 4096 paths: %s" % (name, len(png), verdict(png), verdict(png, 0x1000, False)))
    # 4. lv_png output must reproduce the input (RGB565 precision) through the model
    tiles = lv_png.encode_tiles(128, 128, grad)
    got = []
    for x, y, png in tiles:
        got += blit565(decode(png, 0x4C98, len(png) - 6))
    want = [((grad[i] >> 3) << 11) | ((grad[i + 1] >> 2) << 5) | (grad[i + 2] >> 3) for i in range(0, len(grad), 3)]
    print("lv_png strips -> model -> RGB565 equals source:", got == want)

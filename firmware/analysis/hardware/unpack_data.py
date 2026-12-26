"""Unpack the .data initialiser (PackBits-like, routine 0x080346DA; table 0x08035618) to data_init.bin.
src 0x08003130 len 0x269 -> RAM 0x2000F288 len 0xD24."""
import glob, sys, struct
import os
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
d = open(sorted(glob.glob(os.path.join(ROOT, "firmware", "stock", "firmware_*_a.bin")))[-1], "rb").read()
B = 0x08003000
src = d[0x08003130 - B:0x08003130 - B + 0x269]
out = bytearray(); i = 0
while i < len(src) and len(out) < 0xD24:
    n = src[i]; i += 1
    if n >= 0x80:
        out += bytes([src[i]]) * (256 - n); i += 1
    else:
        out += src[i:i + n + 1]; i += n + 1
out = out[:0xD24]
open(os.path.join(ROOT, "firmware", "analysis", "hardware", "data_init.bin"), "wb").write(out)
RAM = 0x2000F288
def dump(a, n):
    for o in range(a - RAM, a - RAM + n, 16):
        row = out[o:o+16]
        print(f"{RAM+o:08x}: {row.hex(' '):48s} {''.join(chr(c) if 32<=c<127 else '.' for c in row)}")
if len(sys.argv) > 2: dump(int(sys.argv[1], 16), int(sys.argv[2], 0))
else:
    print("consumed", i, "of", len(src), "produced", len(out))
    # print nonzero regions
    o = 0
    while o < len(out):
        if any(out[o:o+16]): dump(RAM + o, 16)
        o += 16

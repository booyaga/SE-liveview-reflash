"""Unpack the IAR packbits-compressed .data init image (src 0x08003130, 0x269 bytes -> RAM 0x2000f288, 0xd24 bytes).
Decompressor: 0x080346da; table: 0x0803561c.  Usage: python datainit.py [ADDR [N]]"""
import struct, glob, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
IMG = sorted(glob.glob(os.path.join(ROOT, "firmware", "stock", "firmware_*_a.bin")))[-1]
fw = open(IMG, "rb").read(); BASE = 0x08003000
SRC, SLEN, DST, DLEN = 0x08003130, 0x269, 0x2000f288, 0xd24
def unpack():
    s = fw[SRC-BASE:SRC-BASE+SLEN]; out = bytearray(); i = 0
    while i < len(s) and len(out) < DLEN:
        c = s[i]; i += 1
        if c >= 0x80:
            n = 256 - c; out += bytes([s[i]]) * n; i += 1
        else:
            out += s[i:i+c+1]; i += c+1
    return bytes(out[:DLEN]), i
data, used = unpack()
if __name__ == "__main__":
    print(f"unpacked {len(data):#x} bytes using {used:#x} of {SLEN:#x} source bytes")
    if len(sys.argv) > 1:
        a = int(sys.argv[1], 16); n = int(sys.argv[2], 0) if len(sys.argv) > 2 else 64
        for o in range(0, n, 16):
            b = data[a-DST+o:a-DST+o+16]
            print(f"{a+o:08x}: {b.hex(' ')}")

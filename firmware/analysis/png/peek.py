import sys, glob, os
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
IMG = sorted(glob.glob(os.path.join(ROOT, "firmware", "stock", "firmware_*_a.bin")))[-1]
fw = open(IMG, "rb").read(); BASE = 0x08003000
a = int(sys.argv[1], 16); n = int(sys.argv[2], 0) if len(sys.argv) > 2 else 16
for o in range(0, n, 16):
    b = fw[a-BASE+o:a-BASE+min(o+16, n)]
    print(f"{a+o:08x}: {b.hex(' ')}  {''.join(chr(c) if 32<=c<127 else '.' for c in b)}")

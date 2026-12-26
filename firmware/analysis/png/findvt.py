import struct, glob, os
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
IMG = sorted(glob.glob(os.path.join(ROOT, "firmware", "stock", "firmware_*_a.bin")))[-1]
fw = open(IMG, "rb").read(); BASE = 0x08003000
def isfn(v): return (v & 1) and 0x08003000 <= v < 0x08035B34
run = []
for o in range(0x150, len(fw)-4, 4):
    v = struct.unpack_from("<I", fw, o)[0]
    if isfn(v): run.append((o, v))
    else:
        if len(run) >= 5:
            print(f"{BASE+run[0][0]:08x}: " + " ".join(f"{v:08x}" for _, v in run))
        run = []
# also words equal to RAM pointer tables referencing 2000fe28 initial value
for o in range(0, len(fw)-4, 4):
    v = struct.unpack_from("<I", fw, o)[0]
    if v == 0x2000fe28: print("word 2000fe28 at", hex(BASE+o))

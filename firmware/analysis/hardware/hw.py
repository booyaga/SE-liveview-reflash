"""Static-analysis helper (no hardware access). Usage:
  hw.py app|boot words VALUE          all aligned-2 words equal VALUE (hex)
  hw.py app|boot range LO HI          words in [LO,HI] found at 4-aligned offsets
  hw.py boot dis ADDR [N]
  hw.py boot xref LO [HI]
  hw.py app|boot dump ADDR N          hex dump
"""
import glob, os, struct, sys, re
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
APP = open(sorted(glob.glob(ROOT + r"\firmware\stock\firmware_*_a.bin"))[-1], "rb").read()
BOOT = open(sorted(glob.glob(ROOT + r"\firmware\stock\boot_*_a.bin"))[-1], "rb").read()
which, cmd, args = sys.argv[1], sys.argv[2], sys.argv[3:]
img, base = (APP, 0x08003000) if which == "app" else (BOOT, 0x08000000)
def u32(a): return struct.unpack_from("<I", img, a - base)[0]
md = Cs(CS_ARCH_ARM, CS_MODE_THUMB); md.skipdata = True
PCREL = re.compile(r"\[pc(?:, #(-?(?:0x)?[0-9a-f]+))?\]")
def lit(i):
    if not i.mnemonic.startswith("ldr"): return None
    k = PCREL.search(i.op_str)
    if not k: return None
    t = ((i.address + 4) & ~3) + (int(k.group(1), 0) if k.group(1) else 0)
    if base <= t < base + len(img) - 3: return u32(t)
    return None
def fmt(i):
    l = lit(i)
    return f"{i.address:08x}: {i.mnemonic:7s} {i.op_str}" + (f"  ; ={l:#x}" if l is not None else "")
if cmd == "words":
    v = int(args[0], 16)
    for o in range(0, len(img) - 3, 2):
        if struct.unpack_from("<I", img, o)[0] == v: print(f"{base+o:08x}")
elif cmd == "range":
    lo, hi = int(args[0], 16), int(args[1], 16)
    for o in range(0, len(img) - 3, 4):
        v = struct.unpack_from("<I", img, o)[0]
        if lo <= v <= hi: print(f"{base+o:08x}: {v:08x}")
elif cmd == "dis":
    a = int(args[0], 16); n = int(args[1]) if len(args) > 1 else 40
    for k, i in enumerate(md.disasm(img[a - base:a - base + n * 4 + 8], a)):
        if k >= n: break
        print(fmt(i))
elif cmd == "xref":
    lo = int(args[0], 16); hi = int(args[1], 16) if len(args) > 1 else lo
    for i in md.disasm(img, base):
        l = lit(i)
        if l is not None and lo <= l <= hi: print(fmt(i))
elif cmd == "dump":
    a = int(args[0], 16); n = int(args[1], 0)
    d = img[a - base:a - base + n]
    for o in range(0, len(d), 16):
        row = d[o:o+16]
        print(f"{a+o:08x}: {row.hex(' '):48s} {''.join(chr(c) if 32<=c<127 else '.' for c in row)}")

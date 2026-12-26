"""Decode the id->pointer lookup chain at 0x08028304 (subs/beq ladder). Prints id -> branch target -> returned literal."""
import glob, struct, re, sys
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
import os
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
d = open(sorted(glob.glob(os.path.join(ROOT, "firmware", "stock", "firmware_*_a.bin")))[-1], "rb").read()
B = 0x08003000
md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
a = 0x08028304
cur = 0
out = {}
pending_movw = None
for i in md.disasm(d[a-B:a-B+0x2e0], a):
    m, o = i.mnemonic, i.op_str
    if m == "movw": pending_movw = int(o.split('#')[1], 0)
    elif m.startswith("subs") and 'r1' in o.split(',')[-1]: cur += pending_movw
    elif m.startswith("subs") or m.startswith("sub"):
        cur += int(o.split('#')[1], 0)
    elif m.startswith("beq"):
        out[cur] = int(o.split('#')[1], 0)
    elif m in ("b", "bx", "b.w") and i.address > a + 8:
        break
def u32(x): return struct.unpack_from("<I", d, x-B)[0]
for k, t in sorted(out.items()):
    ins = list(md.disasm(d[t-B:t-B+8], t))
    s = "; ".join(f"{x.mnemonic} {x.op_str}" for x in ins[:2])
    lit = ""
    mm = re.search(r"ldr r0, \[pc(?:, #(0x[0-9a-f]+|\d+))?\]", s)
    if mm:
        off = int(mm.group(1), 0) if mm.group(1) else 0
        lit = f" -> {u32(((t+4)&~3)+off):#010x}"
    print(f"id {k:#06x} @ {t:#010x}: {s}{lit}")

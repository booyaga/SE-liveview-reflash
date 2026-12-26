"""Small reverse-engineering helper for the LiveView stock firmware dump.

  fw.py str TEXT            where a byte string occurs
  fw.py xref LO [HI]        instructions that load a literal in [LO, HI] (hex)
  fw.py callers ADDR        bl/b.w sites that target ADDR, with their enclosing function
  fw.py dis ADDR [N]        disassemble N instructions from ADDR
  fw.py func ADDR [MAX]     disassemble the function containing ADDR
  fw.py imm VALUE [MNEM]    instructions using immediate #VALUE (optionally only mnemonic MNEM)
  fw.py words LO HI VALUE   data words equal to VALUE in flash range
"""
import glob, os, pickle, re, struct, sys
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IMG = sorted(glob.glob(os.path.join(ROOT, "firmware", "stock", "firmware_*_a.bin")))[-1]
BASE, CODE_END = 0x08003000, 0x08035B34
fw = open(IMG, "rb").read()
CACHE = os.path.join(ROOT, "firmware", "sweep.pickle")

def u32(a): return struct.unpack_from("<I", fw, a - BASE)[0]
def inflash(a): return BASE <= a < BASE + len(fw)

def sweep():
    if os.path.exists(CACHE) and os.path.getmtime(CACHE) > os.path.getmtime(__file__):
        return pickle.load(open(CACHE, "rb"))
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB); md.skipdata = True
    ins = [(i.address, i.size, i.mnemonic, i.op_str) for i in md.disasm(fw[:CODE_END - BASE], BASE)]
    pickle.dump(ins, open(CACHE, "wb"))
    return ins

INS = sweep()
IDX = {a: n for n, (a, s, m, o) in enumerate(INS)}
PCREL = re.compile(r"\[pc(?:, #(-?(?:0x)?[0-9a-f]+))?\]")
TARGET = re.compile(r"#(0x[0-9a-f]+)$")

def literal(a, m, o):
    if not m.startswith("ldr"): return None
    k = PCREL.search(o)
    if not k: return None
    t = ((a + 4) & ~3) + (int(k.group(1), 0) if k.group(1) else 0)
    return (t, u32(t)) if inflash(t) and t + 4 <= BASE + len(fw) else None

def text_at(a, limit=40):
    if not inflash(a): return None
    s = fw[a - BASE:a - BASE + limit].split(b"\0")[0]
    return s.decode() if len(s) >= 4 and all(32 <= c < 127 for c in s) else None

def fmt(n):
    a, s, m, o = INS[n]
    note = ""
    lit = literal(a, m, o)
    if lit:
        note = f"  ; ={lit[1]:#x}"
        t = text_at(lit[1])
        if t: note += f" {t!r}"
    return f"{a:08x}: {m:7s} {o}{note}"

def func_start(n):
    for k in range(n, max(n - 4000, 0), -1):
        a, s, m, o = INS[k]
        if m.startswith("push") and "lr" in o:
            return k
    return n

def nearest(addr):
    while addr not in IDX and addr > BASE: addr -= 1
    return IDX[addr]

cmd, args = sys.argv[1], sys.argv[2:]
if cmd == "str":
    pat = args[0].encode()
    for m in re.finditer(re.escape(pat), fw):
        print(f"{BASE+m.start():08x}: {fw[m.start()-8:m.start()+len(pat)+24]!r}")
elif cmd == "xref":
    lo = int(args[0], 16); hi = int(args[1], 16) if len(args) > 1 else lo
    for n, (a, s, m, o) in enumerate(INS):
        lit = literal(a, m, o)
        if lit and lo <= lit[1] <= hi:
            print(f"{fmt(n)}   [func {INS[func_start(n)][0]:08x}]")
elif cmd == "callers":
    t = int(args[0], 16) & ~1
    for n, (a, s, m, o) in enumerate(INS):
        if m in ("bl", "b.w", "b", "blx"):
            k = TARGET.search(o)
            if k and int(k.group(1), 16) == t:
                print(f"{a:08x}: {m} {o}   [func {INS[func_start(n)][0]:08x}]")
elif cmd == "dis":
    n = nearest(int(args[0], 16))
    for k in range(n, min(n + int(args[1]) if len(args) > 1 else n + 40, len(INS))): print(fmt(k))
elif cmd == "func":
    n = nearest(int(args[0], 16)); s0 = func_start(n); mx = int(args[1]) if len(args) > 1 else 120
    for k in range(s0, min(s0 + mx, len(INS))):
        print(fmt(k))
        a, s, m, o = INS[k]
        if k > n and ((m.startswith("pop") and "pc" in o) or (m == "bx" and o == "lr")): break
elif cmd == "imm":
    v = int(args[0], 0); want = args[1] if len(args) > 1 else None
    pat = re.compile(rf"#(?:{v}|{v:#x})$")
    for n, (a, s, m, o) in enumerate(INS):
        if pat.search(o) and (not want or m.startswith(want)):
            print(f"{fmt(n)}   [func {INS[func_start(n)][0]:08x}]")
elif cmd == "words":
    lo, hi, v = int(args[0], 16), int(args[1], 16), int(args[2], 0)
    for a in range(lo & ~1, hi, 2):
        if u32(a) == v: print(f"{a:08x}")

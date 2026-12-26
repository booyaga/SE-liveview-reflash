"""Condensed pseudo-listing for the LiveView stock image (static analysis only).
usage: pc.py START END      (hex addresses)   -> condensed listing on stdout
Merges literal-pool loads into the following memory access and names known symbols.
"""
import os, re, struct, sys
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB

HERE = os.path.dirname(os.path.abspath(__file__))
IMG = os.path.join(HERE, "..", "..", "stock", "firmware_20261225-214247_a.bin")
BASE = 0x08003000
fw = open(IMG, "rb").read()

SYM = {}
symfile = os.path.join(HERE, "syms.txt")
if os.path.exists(symfile):
    for line in open(symfile):
        line = line.split("#")[0].strip()
        if not line:
            continue
        a, n = line.split()[:2]
        SYM[int(a, 16)] = n

def name(v):
    if v in SYM:
        return SYM[v]
    if (v & ~1) in SYM and 0x08000000 <= v < 0x08040000:
        return SYM[v & ~1]
    return f"{v:#x}"

def u32(a):
    return struct.unpack_from("<I", fw, a - BASE)[0]

def main():
    lo, hi = int(sys.argv[1], 16), int(sys.argv[2], 16)
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    md.skipdata = True
    ins = list(md.disasm(fw[lo - BASE:hi - BASE], lo))
    targets = set()
    for i in ins:
        m = re.search(r"#(0x[0-9a-f]+)$", i.op_str)
        if i.mnemonic.startswith("b") and m and not i.mnemonic.startswith("bic"):
            targets.add(int(m.group(1), 16))
        if i.mnemonic in ("cbz", "cbnz") and m:
            targets.add(int(m.group(1), 16))
    regs = {}   # reg -> ('lit', value) | ('imm', value)
    out = []
    for i in ins:
        a, mn, op = i.address, i.mnemonic, i.op_str
        if a in targets:
            regs = {}
            out.append(f"{a:08x}:")
        m = re.match(r"(\w+), \[pc(?:, #(-?(?:0x)?[0-9a-f]+))?\]$", op)
        if mn.startswith("ldr") and m:
            t = ((a + 4) & ~3) + (int(m.group(2), 0) if m.group(2) else 0)
            v = u32(t)
            regs[m.group(1)] = ("lit", v)
            continue
        m = re.match(r"(\w+), #(-?(?:0x)?[0-9a-f]+)$", op)
        if mn in ("movs", "mov", "movw", "mov.w", "movs.w") and m:
            regs[m.group(1)] = ("imm", int(m.group(2), 0))
            out.append(f"  {a:08x}  {m.group(1)} = {int(m.group(2), 0):#x}")
            continue
        # memory access through a known literal base
        m = re.match(r"(\w+), \[(\w+)(?:, #(-?(?:0x)?[0-9a-f]+))?\]$", op)
        if m and (mn.startswith("ldr") or mn.startswith("str")) and regs.get(m.group(2), ("", 0))[0] == "lit":
            base = regs[m.group(2)][1]
            off = int(m.group(3), 0) if m.group(3) else 0
            sz = {"b": "b", "h": "h"}.get(mn.rstrip(".w")[3:4], "w")
            if mn.startswith("ldrs"):
                sz = "s" + mn.rstrip(".w")[4:5]
            tgt = f"{sz}[{name(base + off)}]" if off == 0 or (base + off) in SYM else f"{sz}[{name(base)}+{off}]"
            if mn.startswith("ldr"):
                regs.pop(m.group(1), None)
                out.append(f"  {a:08x}  {m.group(1)} = {tgt}")
            else:
                src = m.group(1)
                if regs.get(src, ("", 0))[0] == "imm":
                    src = f"{regs[src][1]:#x}"
                elif regs.get(src, ("", 0))[0] == "lit":
                    src = "&" + name(regs[src][1])
                out.append(f"  {a:08x}  {tgt} = {src}")
            continue
        text = f"{mn} {op}"
        if mn in ("bl", "blx", "b", "b.w") or (mn.startswith("b") and len(mn) <= 5 and op.startswith("#")):
            m = re.search(r"#(0x[0-9a-f]+)$", op)
            if m:
                t = int(m.group(1), 16)
                text = f"{mn} {name(t)}"
            if mn in ("bl", "blx"):
                args = []
                for r in ("r0", "r1", "r2", "r3"):
                    if r in regs:
                        k, v = regs[r]
                        args.append(f"{r}={'&' if k == 'lit' else ''}{name(v) if k == 'lit' else hex(v)}")
                text += "(" + ", ".join(args) + ")"
                regs = {k: v for k, v in regs.items() if k not in ("r0", "r1", "r2", "r3", "ip", "lr")}
        else:
            # destination register gets clobbered
            d = op.split(",")[0].strip()
            if not mn.startswith(("cmp", "cmn", "tst", "str", "push", "b", "it")):
                # show known literal operands used by value
                for r, (k, v) in list(regs.items()):
                    if k == "lit" and re.search(rf"\b{r}\b", op.split(",", 1)[1] if "," in op else ""):
                        text += f"   ; {r}=&{name(v)}"
                if mn in ("movs", "mov") and "," in op:
                    s = op.split(",")[1].strip()
                    if s in regs:
                        regs[d] = regs[s]
                    else:
                        regs.pop(d, None)
                else:
                    regs.pop(d, None)
            else:
                for r, (k, v) in list(regs.items()):
                    if k == "lit" and re.search(rf"\b{r}\b", op):
                        text += f"   ; {r}=&{name(v)}"
        out.append(f"  {a:08x}  {text}")
    print("\n".join(out))

main()

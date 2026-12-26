"""Extract bytes written to SPI1->DR and the D/C (PC10) level in the OLED routines 0x0800FD08..0x08010E30."""
import pickle, re, sys
import os
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
INS = pickle.load(open(os.path.join(ROOT, "firmware", "sweep.pickle"), "rb"))
lo, hi = int(sys.argv[1], 16), int(sys.argv[2], 16)
reg = {}; dc = "?"; out = []
for a, s, m, o in INS:
    if not lo <= a < hi: continue
    ops = [x.strip() for x in o.split(",")]
    if m.startswith("push"): out.append(f"\n[{a:08x}]")
    if m in ("movs", "mov", "mov.w", "movw") and len(ops) == 2:
        if ops[1].startswith("#"): reg[ops[0]] = int(ops[1][1:], 0)
        elif ops[1] in reg: reg[ops[0]] = reg[ops[1]]
        else: reg[ops[0]] = ops[1]
    elif m.startswith("ldr"): reg[ops[0]] = "mem"
    elif m.startswith(("lsr", "uxt", "and", "orr", "add", "sub", "lsl")) and ops: reg[ops[0]] = f"expr@{a:x}"
    elif m == "bl":
        t = int(ops[0][1:], 16)
        if t in (0x80307a8, 0x80307ae) and reg.get("r1") == 0x400: dc = "D" if t == 0x80307a8 else "C"
    elif m == "strh" and "#0xc]" in o:
        v = reg.get(ops[0])
        out.append(f"{dc}:{v:02x}" if isinstance(v, int) else f"{dc}:<{v}>")
print(" ".join(out))

"""Best-effort constant tracker: resolve arguments at calls to StdPeriph GPIO/RCC/EXTI/NVIC helpers in the app image.
Linear sweep; registers hold last constant assigned (unoptimised code makes this reliable). Output: site, func, callee, args."""
import os, pickle, re, struct, glob, sys
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
INS = pickle.load(open(os.path.join(ROOT, "firmware", "sweep.pickle"), "rb"))
d = open(sorted(glob.glob(os.path.join(ROOT, "firmware", "stock", "firmware_*_a.bin")))[-1], "rb").read()
B = 0x08003000
def u32(a): return struct.unpack_from("<I", d, a - B)[0]
PORT = {0x40010800: "GPIOA", 0x40010c00: "GPIOB", 0x40011000: "GPIOC", 0x40011400: "GPIOD", 0x40011800: "GPIOE"}
MODE = {0x00: "AIN", 0x04: "IN_FLOATING", 0x28: "IPD", 0x48: "IPU", 0x14: "Out_OD", 0x10: "Out_PP", 0x1c: "AF_OD", 0x18: "AF_PP"}
TARGETS = {0x08030624: "GPIO_Init", 0x08030774: "GPIO_ReadInputDataBit", 0x080307a8: "GPIO_SetBits", 0x080307ae: "GPIO_ResetBits",
           0x080307b4: "GPIO_PinRemapConfig"}
for a in sys.argv[1:]:
    k, v = a.split("="); TARGETS[int(k, 16)] = v
reg = {}; stack = {}
PCREL = re.compile(r"\[pc(?:, #(-?(?:0x)?[0-9a-f]+))?\]")
def pins(m):
    return "|".join(str(i) for i in range(16) if m >> i & 1) if m is not None else "?"
fstart = 0
for (a, s, m, o) in INS:
    ops = [x.strip() for x in o.split(",")]
    if m.startswith("push") and "lr" in o: fstart = a; 
    try:
        if m in ("movs", "mov", "mov.w", "movw", "movs.w") and len(ops) == 2:
            if ops[1].startswith("#"): reg[ops[0]] = int(ops[1][1:], 0) & 0xffffffff
            elif ops[1] in reg: reg[ops[0]] = reg[ops[1]]
            else: reg.pop(ops[0], None)
        elif m in ("mvns", "mvn") and ops[1].startswith("#"): reg[ops[0]] = ~int(ops[1][1:], 0) & 0xffffffff
        elif m.startswith("ldr") and "[pc" in o:
            k = PCREL.search(o); t = ((a + 4) & ~3) + (int(k.group(1), 0) if k.group(1) else 0); reg[ops[0]] = u32(t)
        elif m in ("add", "adds") and len(ops) == 3 and ops[1] == "sp" and ops[2].startswith("#"):
            reg[ops[0]] = ("sp", int(ops[2][1:], 0))
        elif m in ("strh", "strb", "str", "strh.w", "strb.w", "str.w") and "[sp" in o:
            k = re.search(r"\[sp(?:, #(0x[0-9a-f]+|\d+))?\]", o); off = int(k.group(1), 0) if k and k.group(1) else 0
            stack[off] = (m[:4].rstrip("."), reg.get(ops[0]))
        elif m == "bl":
            t = int(ops[0][1:], 16)
            if t in TARGETS:
                r0, r1, r2 = reg.get("r0"), reg.get("r1"), reg.get("r2")
                name = TARGETS[t]
                p = PORT.get(r0, hex(r0) if isinstance(r0, int) else str(r0))
                if name == "GPIO_Init" and isinstance(r1, tuple):
                    off = r1[1]; pin = stack.get(off, (0, None))[1]; spd = stack.get(off + 2, (0, None))[1]; md = stack.get(off + 3, (0, None))[1]
                    print(f"{a:08x} [f {fstart:08x}] GPIO_Init {p} pins {pins(pin) if isinstance(pin,int) else pin} mode {MODE.get(md, md)} speed {spd}")
                elif name.startswith("GPIO_"):
                    print(f"{a:08x} [f {fstart:08x}] {name} {p} pins {pins(r1) if isinstance(r1,int) else r1} (r1={r1!r}, r2={r2!r})")
                else:
                    f = lambda x: hex(x) if isinstance(x, int) else str(x)
                    print(f"{a:08x} [f {fstart:08x}] {name} r0={f(r0)} r1={f(r1)} r2={f(r2)}")
            for r in ("r0", "r1", "r2", "r3", "ip", "lr"): reg.pop(r, None)
        elif m in ("blx",):
            for r in ("r0", "r1", "r2", "r3", "ip", "lr"): reg.pop(r, None)
        elif ops and ops[0] in reg and not m.startswith(("cmp", "str", "tst", "b", "cb", "push", "uxt", "sxt")):
            if m.startswith("uxt"): pass
            else: reg.pop(ops[0], None)
    except Exception as e:
        pass

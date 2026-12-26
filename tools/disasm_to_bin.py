"""Rebuild a binary image from RobBrownNZ's disassembly listing (address + hex columns).
usage: disasm_to_bin.py <listing.txt> <base hex> <out.bin>"""
import re, sys

listing, base, out = sys.argv[1], int(sys.argv[2], 16), sys.argv[3]
mem = {}
odd = []
line_re = re.compile(r"^\s*([0-9a-fA-F]{7,8}):\s+(.*)$")
for line in open(listing, encoding="latin-1"):
    m = line_re.match(line)
    if not m:
        continue
    addr = int(m.group(1), 16)
    if not base <= addr < 0x08040000:      # skip RAM-address sections of the listing
        continue
    toks = m.group(2).split()
    data = b""
    if toks and re.fullmatch(r"[0-9a-fA-F]{8}", toks[0]):
        data = int(toks[0], 16).to_bytes(4, "little")
    else:
        for t in toks[:2]:
            if re.fullmatch(r"[0-9a-fA-F]{4}", t):
                data += int(t, 16).to_bytes(2, "little")
            else:
                break
        if not data and toks and re.fullmatch(r"[0-9a-fA-F]{2}", toks[0]):
            for t in toks:
                if re.fullmatch(r"[0-9a-fA-F]{2}", t): data += bytes([int(t, 16)])
                else: break
    if not data:
        if len(odd) < 12: odd.append(line.rstrip()[:90])
        continue
    for i, b in enumerate(data):
        mem[addr + i] = b
lo, hi = min(mem), max(mem)
img = bytearray(b"\xff" * (hi + 1 - base))
for a, b in mem.items():
    if a >= base: img[a - base] = b
gaps = []
a = max(lo, base)
while a <= hi:
    if a not in mem:
        s = a
        while a <= hi and a not in mem: a += 1
        gaps.append((s, a - s))
    else:
        a += 1
open(out, "wb").write(img)
print(f"{listing}: {lo:#x}..{hi:#x}, {len(img)} bytes written, {len(gaps)} gaps totalling {sum(g[1] for g in gaps)} bytes")
print("largest gaps:", [(hex(s), n) for s, n in sorted(gaps, key=lambda g: -g[1])[:8]])
print("unparsed sample lines:", *odd, sep="\n   ")

"""Disassemble the LiveView bootloader dump with capstone (Thumb-2, Cortex-M). Reads the .bin only.

  python bldis.py                 rewrite boot_capstone.txt (0x08000130..0x08002D28, linear sweep)
  python bldis.py START END       print a range, addresses in hex

Linear sweep: literal pools are decoded as if they were code. Loads from a literal pool are annotated with
the value loaded.
"""
import os
import struct
import sys

from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

BASE = 0x08000000
HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(HERE, "..", "..", "stock", "boot_20261225-214247_a.bin")
data = open(BIN, "rb").read()
md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)


def w32(a):
    return struct.unpack_from("<I", data, a - BASE)[0]


def dis(start, end):
    a, out = start, []
    while a < end:
        ins = list(md.disasm(data[a - BASE:a - BASE + 4], a, 1))
        if not ins:
            out.append(f"{a:08x}:  {struct.unpack_from('<H', data, a - BASE)[0]:04x}       .hword")
            a += 2
            continue
        i, extra = ins[0], ""
        if i.mnemonic.startswith("ldr") and "[pc" in i.op_str:
            try:
                off = int(i.op_str.split("#")[1].rstrip("]"), 0)
                extra = f"   ; =0x{w32(((a + 4) & ~3) + off):08x}"
            except Exception:
                pass
        hw = " ".join(f"{struct.unpack_from('<H', i.bytes, k)[0]:04x}" for k in range(0, i.size, 2))
        out.append(f"{a:08x}:  {hw:<10} {i.mnemonic:<8} {i.op_str}{extra}")
        a += i.size
    return "\n".join(out)


if __name__ == "__main__":
    if len(sys.argv) == 3:
        print(dis(int(sys.argv[1], 16), int(sys.argv[2], 16)))
    else:
        with open(os.path.join(HERE, "boot_capstone.txt"), "w") as f:
            f.write(dis(0x08000130, 0x08002D28))

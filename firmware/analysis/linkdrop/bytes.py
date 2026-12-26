import sys, os
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
HERE = os.path.dirname(os.path.abspath(__file__))
fw = open(os.path.join(HERE, "..", "..", "stock", "firmware_20261225-214247_a.bin"), "rb").read()
BASE = 0x08003000
md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
for a in sys.argv[1:]:
    a = int(a, 16)
    n = 0
    for i in md.disasm(fw[a-BASE:a-BASE+16], a):
        print(f"{i.address:08x} (file+0x{i.address-BASE:05x}): {i.bytes.hex(' '):12s} {i.mnemonic} {i.op_str}")
        n += 1
        if n == 3: break
    print()

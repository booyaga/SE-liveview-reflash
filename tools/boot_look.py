"""Quick look at the rebuilt bootloader image: USB descriptors, strings, and places that test request numbers."""
import re, struct, sys
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB

path = sys.argv[1]
base = int(sys.argv[2], 16)
img = open(path, "rb").read()

def find_all(pat):
    return [m.start() for m in re.finditer(re.escape(pat), img)]

for off in find_all(bytes([0x12, 0x01])):
    d = img[off:off + 18]
    if len(d) == 18 and d[8:12] == bytes([0xce, 0x0f, 0xfa, 0xf0]):
        print(f"device descriptor @ {base+off:#x}: {d.hex(' ')}")
for off in find_all(bytes([0x09, 0x02])):
    total = struct.unpack_from("<H", img, off + 2)[0]
    if 9 < total < 80 and img[off + 4] == 1:
        print(f"config descriptor @ {base+off:#x} ({total} bytes): {img[off:off+total].hex(' ')}")
print("UTF-16 strings:")
for m in re.finditer(rb"(?:[\x20-\x7e]\x00){3,}", img):
    print(f"  {base+m.start():#x}: {m.group().decode('utf-16le')!r}")
print("ASCII strings:")
for m in re.finditer(rb"[\x20-\x7e]{5,}", img):
    print(f"  {base+m.start():#x}: {m.group().decode()!r}")
md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
print("flash/option-byte register references (FLASH_ACR base 0x40022000):")
for off in range(0, len(img) - 3, 4):
    w = struct.unpack_from("<I", img, off)[0]
    if 0x40022000 <= w <= 0x40022024 or w in (0x45670123, 0xCDEF89AB, 0x1FFFF800):
        print(f"  literal {w:#010x} @ {base+off:#x}")

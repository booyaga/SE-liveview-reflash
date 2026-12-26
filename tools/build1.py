"""Build 1: lightly modified stock LiveView firmware, made by patching an owner's own dump.

  python tools/build1.py              build every variant into firmware/build1/
  python tools/build1.py --list       show the patches

Input: the newest firmware/stock/firmware_*_a.bin (a dump made by dfuse_dump.py, starting at 0x08003000).
Output: firmware/build1/liveview_<variant>.bin, covering 0x08003000..0x0803E7FF only. The per-watch pages
(Bluetooth address, serial) are not in the output and are never written by the flasher.
"""
import glob
import hashlib
import os
import sys

import capstone

BASE, APP_END = 0x08003000, 0x0803E800
BOND_PAGE = (0x08003800, 0x08004000)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "firmware", "build1")
# sha256 of the application area of stock 1.0.A.0.16 with the pairing page blanked
KNOWN_STOCK = "0044d289d858f9e877235867a8552d5e92475ca7aae42bcfab0313f4b00f42ef"

VERSION_AT = 0x08035634 + len("SWID:1243-1288SWRV:1.0.")       # the copy message 68 reports; 0x08004000 is left alone


def version(tag):
    return dict(id="M", addr=VERSION_AT, old=b"A.0.16", new=tag.encode(), code=False,
                why=f"version reported to the host (message 68) becomes 1.0.{tag}, so software can tell a "
                    "modified watch from a stock one")


A1 = dict(id="A1", addr=0x08005306, old=bytes.fromhex("01d3"), new=bytes.fromhex("01e0"), code=True,
          why="main loop: 'blo 0x0800530C' becomes an unconditional branch, so the call to the link-drop routine "
              "(0x0800483C) that fires 3 s after an unanswered message is never reached")
A5 = dict(id="A5", addr=0x080247C4, old=bytes.fromhex("22d1"), new=bytes.fromhex("22e0"), code=True,
          why="send routine: always take the 'no acknowledgement expected' path, so nothing is entered in the "
              "pending table (it fills after 20 unanswered messages and then silently blocks sending) and "
              "sending no longer re-arms the 3 s timer")

# Pairing mode: stock powers the watch off 180 s after pairing mode starts (0x0800530C..0x0800533A). P1/P2 keep
# it in pairing mode for as long as it is on external power. P2 replaces the first instruction of the timeout
# branch by a jump to P1, which sits in erased flash right after the raw-pixel routine:
#       bl    0x08033FE4          @ stock routine: r0 = 1 when PC6 is low (external power present)
#       cbnz  r0, keep
#       movw  r0, #0xF12C         @ the replaced instruction, ldr.w r0, =0x2000F12C
#       movt  r0, #0x2000
#       b.w   0x08005332          @ back into the stock timeout branch: flag cleared, power off
# keep: b.w   0x0800533E          @ where the stock code goes when the 180 s are not up yet
# r0-r3, r12, lr and the flags are dead at both return points (both are reached in stock with and without the
# call at 0x08005316 in between; 0x0800533E starts with a compare).
P1 = dict(id="P1", addr=0x08035C40, old=b"\xff" * 22,
          new=bytes.fromhex("fef7d0f9" "28b9" "4ff22c10" "c2f20000" "cff770bb" "cff774bb"), code=True,
          why="new routine in erased flash: on external power go on as if the pairing-mode timeout had not "
              "expired; on battery do what stock does. Unreachable without P2")
P2 = dict(id="P2", addr=0x0800532E, old=bytes.fromhex("dff8e003"), new=bytes.fromhex("30f087bc"), code=True,
          why="pairing-mode timeout branch: its first instruction becomes a jump to P1, so the watch no longer "
              "switches itself off after 180 s in pairing mode while it is on USB power")

sys.path.insert(0, os.path.join(ROOT, "firmware", "analysis", "rawpixel"))
from patches import PATCHES as RAWPIXEL      # noqa: E402  R1 (DRAWRAW routine in erased flash), R2 (its hook)

VARIANTS = {
    "marker": [version("C.0.00")],
    "1a": [version("C.0.01"), A1, A5],
    "1b": [version("C.0.02"), A1, A5] + RAWPIXEL + [P1, P2],
}


def app_hash(image):
    data = bytearray(image[:APP_END - BASE])
    data[BOND_PAGE[0] - BASE:BOND_PAGE[1] - BASE] = b"\xff" * (BOND_PAGE[1] - BOND_PAGE[0])
    return hashlib.sha256(data).hexdigest()


def disasm(code, addr):
    md = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS)
    return "; ".join(f"{i.mnemonic} {i.op_str}".strip() for i in md.disasm(code, addr))


def build(stock, patches):
    out = bytearray(stock[:APP_END - BASE])
    spans = sorted((p["addr"], p["addr"] + len(p["new"]), p["id"]) for p in patches)
    for (_, end, a), (start, _, b) in zip(spans, spans[1:]):
        if start < end:
            raise SystemExit(f"patches {a} and {b} overlap")
    for p in patches:
        o = p["addr"] - BASE
        if not (BASE <= p["addr"] and p["addr"] + len(p["new"]) <= APP_END):
            raise SystemExit(f"{p['id']}: outside the application area")
        if len(p["old"]) != len(p["new"]):
            raise SystemExit(f"{p['id']}: length mismatch")
        if bytes(out[o:o + len(p["old"])]) != p["old"]:
            raise SystemExit(f"{p['id']}: the dump does not have the expected bytes at {p['addr']:#010x}; "
                             "this is not the firmware the patch was written for")
        out[o:o + len(p["new"])] = p["new"]
    return bytes(out)


def describe(p):
    if p["code"] and set(p["old"]) == {0xFF}:
        return (f"{p['id']:3s} {p['addr']:#010x}  {len(p['new'])} bytes of new code in erased flash\n"
                f"      now: {disasm(p['new'], p['addr'])}\n      {p['why']}")
    if p["code"]:
        return (f"{p['id']:3s} {p['addr']:#010x}  {p['old'].hex(' ')} -> {p['new'].hex(' ')}\n"
                f"      was: {disasm(p['old'], p['addr'])}\n      now: {disasm(p['new'], p['addr'])}\n      {p['why']}")
    return f"{p['id']:3s} {p['addr']:#010x}  {p['old']!r} -> {p['new']!r}\n      {p['why']}"


def main():
    stock_path = sorted(glob.glob(os.path.join(ROOT, "firmware", "stock", "firmware_*_a.bin")))[-1]
    stock = open(stock_path, "rb").read()
    h = app_hash(stock)
    print(f"stock dump: {os.path.relpath(stock_path, ROOT)}\n  application area sha256 (pairing page blanked): {h}")
    if h != KNOWN_STOCK:
        raise SystemExit("this dump is not the known stock 1.0.A.0.16 image; refusing to patch it")
    if "--list" in sys.argv:
        for name, patches in VARIANTS.items():
            print(f"\n[{name}]")
            for p in patches:
                print(describe(p))
        return
    os.makedirs(OUT, exist_ok=True)
    for name, patches in VARIANTS.items():
        image = build(stock, patches)
        changed = sorted({(p["addr"] + i) & ~0x7FF for p in patches for i in range(len(p["new"]))})
        path = os.path.join(OUT, f"liveview_{name}.bin")
        with open(path, "wb") as f:
            f.write(image)
        with open(os.path.join(OUT, f"liveview_{name}.txt"), "w") as f:
            f.write(f"variant {name}\nbuilt from application sha256 {h}\nresult sha256 {hashlib.sha256(image).hexdigest()}\n"
                    f"length {len(image):#x} (0x08003000..0x0803E7FF)\n"
                    f"pages changed: {', '.join(hex(c) for c in changed)}\n\n" + "\n".join(describe(p) for p in patches) + "\n")
        diff = sum(1 for a, b in zip(stock, image) if a != b)
        print(f"\n[{name}] {os.path.relpath(path, ROOT)}: {diff} byte(s) differ from stock, "
              f"pages {', '.join(hex(c) for c in changed)}")
        for p in patches:
            print(describe(p))


if __name__ == "__main__":
    main()

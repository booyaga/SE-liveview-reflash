"""DRAWRAW (host message 0x60) for the LiveView MN800 stock firmware 1.0.A.0.16: the patch list.

  python patches.py            re-assemble rawpixel.s, compare with the bytes below, print the listing and the patches

PATCHES has the format of tools/build1.py (id, addr, old, new, code, why): `old` must be found at `addr` in the
stock image and has the same length as `new`. Importing this file needs nothing but Python; keystone and capstone
are only used by the self-check.

Nothing here talks to a device. See FINDINGS.md in this folder for the analysis and test_rawpixel.py for the
emulator test.
"""
import os

BASE = 0x08003000
CODE_AT = 0x08035B40          # erased flash (0xFF) from 0x08035B34 to 0x0803E7FF in the stock image
HOOK_AT = 0x0800591C          # main state machine: the one call of the message parser
PARSER = 0x08024340

# rawpixel.s assembled at CODE_AT (256 bytes, 0x08035B40..0x08035C3F)
CODE = bytes.fromhex(
    "90f800c0bcf1600f01d0eef7f9bbf8b504460d46eef7f4fb062d6ed3607804286bd1a01ceef74efb42f20a71884264d8"
    "811da94261d80126042856d3227a637a002a52d0002b50d0a179891880294cd8e179c918802948d802fb03f77900091d"
    "814242d14ff20005c2f2000595f8500200281ad1d2f702f90020012185f8a000c5f80c02c5f81c0185f87c1285f87e02"
    "85f8621285f8501285f8a00f642085f8a80fbde8f840cff748ba00200090a079e179227a637a4ff62865c2f200052e68"
    "7668b0472868806880470a3414f8010b14f8011b41ea00202968c96888477f1ef4d128680069804700268df800606946"
    "612001220123eef72bfe6ff00000f8bd")

PATCHES = [
    dict(id="R1", addr=CODE_AT, old=b"\xff" * len(CODE), new=CODE, code=True,
         why="new routine in erased flash (rawpixel.s): if the message id is 0x60 it handles DRAWRAW "
             "(x, y, w, h, RGB565 pixels -> panel, reply 0x61), otherwise it jumps to the stock parser 0x08024340 "
             "with every argument register, the stack and the return address untouched. Unreachable without R2"),
    dict(id="R2", addr=HOOK_AT, old=bytes.fromhex("1ef010fd"), new=bytes.fromhex("30f010f9"), code=True,
         why="main state machine: the only call of the message parser, 'bl 0x08024340', becomes 'bl 0x08035B40'. "
             "Same instruction length, same registers in and out; for every id except 0x60 the stock parser runs "
             "as before and returns straight to 0x08005920"),
]


def source():
    return open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "rawpixel.s")).read()


def assemble():
    """Assemble rawpixel.s with keystone. Returns the code bytes."""
    import keystone
    text = "\n".join(line.split("@")[0].rstrip() for line in source().splitlines())
    code, _ = keystone.Ks(keystone.KS_ARCH_ARM, keystone.KS_MODE_THUMB).asm(text, CODE_AT)
    return bytes(code)


def hook_bytes(target):
    import keystone
    code, _ = keystone.Ks(keystone.KS_ARCH_ARM, keystone.KS_MODE_THUMB).asm(f"bl {target:#x}", HOOK_AT)
    return bytes(code)


def disasm(code=CODE, addr=CODE_AT):
    """[(address, bytes, mnemonic, operands)] from capstone."""
    import capstone
    md = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS)
    return [(i.address, bytes(i.bytes), i.mnemonic, i.op_str) for i in md.disasm(code, addr)]


def listing(code=CODE, addr=CODE_AT):
    return [f"{a:08x}: {b.hex():8s}  {m} {o}".rstrip() for a, b, m, o in disasm(code, addr)]


def apply(image, patches=PATCHES):
    """Return a patched copy of an application image that starts at 0x08003000. Refuses unexpected bytes."""
    out = bytearray(image)
    for p in patches:
        o = p["addr"] - BASE
        if len(p["old"]) != len(p["new"]):
            raise ValueError(f"{p['id']}: length mismatch")
        if bytes(out[o:o + len(p["old"])]) != p["old"]:
            raise ValueError(f"{p['id']}: the image does not have the expected bytes at {p['addr']:#010x}")
        out[o:o + len(p["new"])] = p["new"]
    return bytes(out)


def self_check():
    """Raise AssertionError unless the bytes above are what rawpixel.s assembles to and every branch is accounted for."""
    assert assemble() == CODE, "rawpixel.s no longer assembles to the bytes in patches.py"
    assert PATCHES[1]["old"] == hook_bytes(PARSER) and PATCHES[1]["new"] == hook_bytes(CODE_AT)
    ins = disasm()
    assert sum(len(b) for _, b, _, _ in ins) == len(CODE), "capstone could not decode all of it"
    # every direct branch stays inside the routine or goes to one of these stock addresses
    allowed = {0x08024340: "parser", 0x08024204: "be32", 0x08007DBC: "stop text animations",
               0x0800507A: "main loop head", 0x08024890: "send"}
    branches = 0
    for a, b, m, o in ins:
        if o.startswith("#") and m.split(".")[0] in ("b", "bl", "beq", "bne", "blo", "bhi", "bhs", "bls"):
            t = int(o[1:], 16)
            branches += 1
            assert t in allowed or CODE_AT <= t < CODE_AT + len(CODE), f"{a:#x}: unexpected branch target {t:#x}"
        else:
            assert not (m.startswith("b") and o.startswith("#")), f"{a:#x}: unclassified branch {m} {o}"
            assert m not in ("cbz", "cbnz", "tbb", "tbh"), f"{a:#x}: {m} not expected"
    assert branches == 19, branches
    return listing()


if __name__ == "__main__":
    for line in self_check():
        print(line)
    print(f"\nrawpixel.s assembles to the {len(CODE)} bytes in patches.py; hook encodings verified\n")
    for p in PATCHES:
        print(f"{p['id']}  {p['addr']:#010x}  {len(p['new'])} bytes  {p['old'][:8].hex(' ')}{'..' if len(p['old']) > 8 else ''}"
              f" -> {p['new'][:8].hex(' ')}{'..' if len(p['new']) > 8 else ''}\n    {p['why']}")

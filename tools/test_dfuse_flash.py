"""Offline tests for dfuse_flash.py. Touches no hardware.

The watch is replaced by bootloader_model.py, a Python re-expression of the real bootloader's DFU layer and
flash driver written from its machine code during the independent review (addresses in that file). The model
programs word by word like the real loop, keeps flash errors sticky, has the vendor stream mode, and can lose
power after any single halfword program or page erase.

Safety property checked throughout: whenever the bootloader would start the application, the application
area is byte-for-byte either the old image or the new one; and nothing outside the area ever changes.
"""
import glob
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dfuse_flash as F
from bootloader_model import ModelBootloader, PowerLoss, DNLOAD, GETSTATUS, UPLOAD

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STOCK = open(sorted(glob.glob(os.path.join(ROOT, "firmware", "stock", "firmware_*_a.bin")))[-1], "rb").read()
BOOT = open(sorted(glob.glob(os.path.join(ROOT, "firmware", "stock", "boot_*_a.bin")))[-1], "rb").read()
TMP = tempfile.TemporaryDirectory()
N = F.APP_HI - F.APP_LO


def watch():
    return ModelBootloader(BOOT, STOCK)


def quiet(_):
    pass


def run(dev, image, **kw):
    return F.flash(F.Dfu(dev, quiet, sleep=lambda s: None), image, TMP.name, log=quiet, **kw)


def patched(edits):
    out = bytearray(STOCK[:N])
    for addr, data in edits:
        out[addr - F.APP_LO:addr - F.APP_LO + len(data)] = data
    return bytes(out)


def writes(dev):
    return [e for e in dev.log if e[0] in ("erase", "prog")]


def safe(dev, old, new, outside):
    """The safety property."""
    app = dev.app()
    return dev.outside() == outside and (not dev.app_startable() or app == old or app == new)


class Failing:
    """Wraps a device and makes its n-th request raise, as a dying USB link would."""

    def __init__(self, dev, fail_at):
        self.dev, self.fail_at, self.calls = dev, fail_at, 0

    def ctrl_transfer(self, *a, **k):
        self.calls += 1
        if self.calls == self.fail_at:
            raise IOError("usb error")
        return self.dev.ctrl_transfer(*a, **k)


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(bool(ok))
        print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""), flush=True)

    target = patched([(0x08024890, b"\x12\x34"), (0x0802F123, b"\x55")])
    stock = STOCK[:N]

    # 1 dry run
    w = watch(); before = bytes(w.mem)
    check("dry run changes nothing", run(w, target) is False and bytes(w.mem) == before and not writes(w))

    # 2 normal write
    w = watch(); outside = w.outside()
    ok = run(w, target, write=True)
    ws = writes(w)
    check("two-page change is written and startable", ok and w.app() == target and w.outside() == outside and w.app_startable())
    check("page 0 is erased first; the last flash operation is the 4-byte first word",
          ws[0] == ("erase", F.APP_LO) and ws[-1] == ("prog", F.APP_LO, 4))
    check("only pages that differ (plus page 0) are touched",
          {e[1] & ~0x7FF for e in ws} == {F.APP_LO, 0x08024800, 0x0802F000})

    # 3 restore
    check("restoring stock gives back the original flash", run(w, STOCK, write=True) and bytes(w.mem) == before)

    # 4 pairing page
    w = watch(); bond = bytes([1, 0, 1, 0]) + bytes(range(24)); w.mem[0x3800:0x3800 + len(bond)] = bond
    ok = run(w, target, write=True)
    check("pairing page on the watch is preserved", ok and bytes(w.mem[0x3800:0x3800 + len(bond)]) == bond
          and F.BOND_PAGE not in {e[1] & ~0x7FF for e in writes(w)})
    check("--with-bonds writes the image's pairing page", run(w, target, write=True, with_bonds=True) and w.app() == target)

    # 5 image checks
    refused = 0
    reset_off = int.from_bytes(STOCK[4:8], "little") - 1 - F.APP_LO
    hollow = bytearray(target); hollow[reset_off:reset_off + 2] = b"\xff\xff"
    for bad in (STOCK[:0x1000], b"\xff" * N, target + b"\x00", bytes(BOOT) + target, bytes(hollow)):
        w = watch()
        try:
            run(w, bad, write=True)
        except F.FlashError:
            refused += not writes(w)
    check("truncated, blank, odd-sized, full-flash and code-less images are refused untouched", refused == 5)
    w = watch(); outside = w.outside()
    evil = bytearray(STOCK); evil[N:] = b"\x00" * (len(evil) - N); evil[0x21890:0x21892] = b"\x12\x34"
    check("bytes of a dump beyond 0x0803E7FF are never written", run(w, bytes(evil), write=True) and w.outside() == outside)

    # 6 power lost after every single halfword program / page erase
    w = watch(); run(w, target, write=True)
    total = sum(1 if e[0] == "erase" else 0 for e in writes(w)) + sum(e[2] // 2 for e in writes(w) if e[0] == "prog")
    bad, finished = [], 0
    for k in range(total + 2):
        w = watch(); w.power_budget = k; outside = w.outside()
        try:
            run(w, target, write=True); finished += 1
        except PowerLoss:
            pass
        if not safe(w, stock, target, outside):
            bad.append(k)
    check(f"power loss at each of {total} flash steps never leaves a startable half-written image",
          not bad and finished >= 1, f"{len(bad)} bad")

    # 7 a USB request fails at every position; then the same command is simply run again
    w = watch(); f = Failing(w, -1); run(f, target, write=True); calls = f.calls
    probe, k = [], 1
    while k <= calls:                                       # every request around downloads, a sample of the reads
        probe.append(k); k += 1 if k < 40 or calls - k < 400 else 7
    bad, unfinished = [], 0
    for k in probe:
        w = watch(); outside = w.outside()
        try:
            run(Failing(w, k), target, write=True)
        except (IOError, F.FlashError):
            pass
        if not safe(w, stock, target, outside):
            bad.append(("after failure", k)); continue
        try:
            if not (run(w, target) in (True, False) and safe(w, stock, target, outside)):   # a dry run in between
                bad.append(("dry run", k))
            if not (run(w, target, write=True) and w.app() == target and w.outside() == outside):
                unfinished += 1
        except F.FlashError:
            unfinished += 1
    check(f"a failed USB request at any of {len(probe)} points is safe, and a rerun finishes the job",
          not bad and not unfinished, f"{len(bad)} unsafe, {unfinished} not finished")

    # 8 a download left pending by a tool that died is cancelled, not executed
    w = watch()
    w.ctrl_transfer(0x21, DNLOAD, 0, 0, bytes([0x41]) + (0x08000000).to_bytes(4, "little"))   # pending: erase bootloader
    before = bytes(w.mem)
    check("a pending erase left by a dead tool is cancelled by the next dry run",
          run(w, target) is False and bytes(w.mem) == before and not writes(w))
    w = watch(); w.partial_data_stage = 64
    try:
        w.ctrl_transfer(0x21, DNLOAD, 2, 0, target[:1024])
    except IOError:
        pass
    before = bytes(w.mem)
    check("a half-received data block is cancelled too", run(w, target) is False and bytes(w.mem) == before)

    # 9 sticky flash error (one page write protected)
    w = watch(); w.wrp_pages = {0x0802F000}; outside = w.outside()
    try:
        run(w, target, write=True); stopped = False
    except F.FlashError as e:
        stopped = "Unplug" in str(e)
    check("a page that cannot be written stops the run, application not startable, user told to replug",
          stopped and not w.app_startable() and w.outside() == outside)
    w = watch(); w.wrp_pages = {F.APP_LO}; before = bytes(w.mem)
    try:
        run(w, target, write=True); stopped = False
    except F.FlashError:
        stopped = True
    check("if page 0 cannot be erased nothing at all is changed", stopped and bytes(w.mem) == before)

    # 10 wrong bootloader / vendor stream mode already active
    w = watch(); w.mem[0x100] ^= 1; before = bytes(w.mem)
    try:
        run(w, target, write=True); stopped = False
    except F.FlashError:
        stopped = True
    check("an unknown bootloader is refused before any change", stopped and bytes(w.mem) == before)
    w = watch(); w.stream_mode = 1; outside = w.outside()
    try:
        run(w, target, write=True); stopped = False
    except (F.FlashError, IOError):
        stopped = True
    check("active vendor stream mode is detected (pointer not obeyed) and the run stops",
          stopped and safe(w, stock, target, outside))

    # 11 the address gate, and that refused calls send nothing
    cases = [(0x08000000, 0x800), (0x08002800, 0x800), (0x0803E800, 0x800), (0x0803F000, 0x800), (0x0803E000, 0x1000),
             (0x08003001, 4), (0x08003000, 0), (0x08003000, 3), (0x20000000, 0x800), (0x0803E7FE, 4), (0x08002FFC, 8)]
    refused = 0
    for addr, n in cases:
        try:
            F.check_range(addr, n)
        except F.FlashError:
            refused += 1
    F.check_range(0x08003000, 4); F.check_range(0x0803E000, 0x800); F.check_range(0x0803E7FC, 4)
    w = watch(); d = F.Dfu(w, quiet, sleep=lambda s: None); sent = 0
    for fn, args in ((d.erase_page, (0x08002800,)), (d.erase_page, (0x0803E800,)), (d.erase_page, (0x08003400,)),
                     (d.program, (0x0803E800, b"\0" * 1024)), (d.program, (0x08000000, b"\0" * 4)),
                     (d.program, (0x0803E400, b"\0" * 2048)), (d.program, (0x0803E7FC, b"\0" * 8))):
        try:
            fn(*args); sent += 1
        except F.FlashError:
            pass
    check("address gate refuses bootloader, per-watch pages and unaligned requests; nothing is sent",
          refused == len(cases) and sent == 0 and not writes(w) and w.wBlockNum == 0 and w.wlength == 0)

    # 12 leave
    w = watch(); d = F.Dfu(w, quiet, sleep=lambda s: None)
    check("leave restarts the watch and reports it", d.leave() is True and w.gone == "reset")

    print(f"\n{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()

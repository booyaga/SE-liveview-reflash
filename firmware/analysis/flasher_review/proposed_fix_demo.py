"""Demonstration (offline, against model_bootloader.py only) of the two changes proposed in REVIEW.md.

  1. to_idle(): ABORT first, then look at the state with GETSTATE (which has no side effects in the bootloader,
     0x08000CDC) instead of GETSTATUS (which runs a pending download, 0x08000D06 -> 0x080009DA).
  2. commit word last: page 0 is written with its first word left 0xFFFFFFFF, everything is verified, and only
     then the 4-byte stack-pointer word is programmed on its own (a 4-byte block 2: the loop at 0x080029CC runs once).

This is NOT a replacement flasher and has never touched hardware. It reuses tools/dfuse_flash.py unmodified.
"""
import glob
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, HERE)
import dfuse_flash as F
import model_bootloader as M

F.time.sleep = lambda s: None
BOOT = open(sorted(glob.glob(os.path.join(ROOT, "firmware", "stock", "boot_*_a.bin")))[-1], "rb").read()
STOCK = open(sorted(glob.glob(os.path.join(ROOT, "firmware", "stock", "firmware_*_a.bin")))[-1], "rb").read()
quiet = lambda s: None
GETSTATE = 5
FF4 = b"\xff" * 4


class Dfu2(F.Dfu):
    def _state(self):
        return bytes(self.dev.ctrl_transfer(0xA1, GETSTATE, 0, 0, 1, timeout=2000))[0]

    def to_idle(self):
        self.dev.ctrl_transfer(0x21, F.ABORT, 0, 0, None, timeout=2000)      # cancels a pending download unrun
        state = self._state()
        if state == F.ST_DNBUSY:                                             # ABORT is ignored in dfuDNBUSY
            self.dev.ctrl_transfer(0x21, F.CLRSTATUS, 0, 0, None, timeout=2000)   # -> dfuERROR
            state = self._state()
        if state == F.ST_ERROR:
            self.dev.ctrl_transfer(0x21, F.CLRSTATUS, 0, 0, None, timeout=2000)   # -> dfuIDLE
            state = self._state()
        if state != F.ST_IDLE:
            raise F.FlashError(f"device will not go idle (state {state})")

    def commit_word(self, word):
        """Program the first word of the application: the one thing the bootloader looks at before starting it."""
        assert len(word) == 4
        F.check_range(F.APP_LO, F.PAGE)
        self.to_idle()
        self.set_pointer(F.APP_LO)
        if self.pointer != F.APP_LO:
            raise F.FlashError("internal: pointer")
        self._download(2, word, "commit word")


def flash2(dfu, target, write=False):
    if not F.looks_like_app(target):
        raise F.FlashError("bad image")
    current = dfu.read(F.APP_LO, F.APP_HI - F.APP_LO)
    if dfu.read(F.APP_LO, F.APP_HI - F.APP_LO) != current:
        raise F.FlashError("two reads differ")
    target, pages = F.plan(current, target)
    if not pages:
        return True
    if not write:
        return False
    staged = FF4 + target[4:]                                # the image with its first word still blank
    dfu.erase_page(F.APP_LO)
    if dfu.read(F.APP_LO, F.PAGE) != b"\xff" * F.PAGE:
        raise F.FlashError("page 0 did not erase")
    for p in [q for q in pages if q != F.APP_LO] + [F.APP_LO]:
        o = p - F.APP_LO
        want = staged[o:o + F.PAGE]
        for attempt in (1, 2, 3):
            dfu.erase_page(p)
            if want != b"\xff" * F.PAGE:
                dfu.program_page(p, want)
            if dfu.read(p, F.PAGE) == want:
                break
        else:
            raise F.FlashError(f"page {p:#010x} would not verify")
    if dfu.read(F.APP_LO, F.APP_HI - F.APP_LO) != staged:    # whole area verified BEFORE it becomes startable
        raise F.FlashError("final verify failed; the watch is still not startable")
    dfu.commit_word(target[0:4])
    if dfu.read(F.APP_LO, F.PAGE) != target[:F.PAGE]:
        dfu.erase_page(F.APP_LO)
        raise F.FlashError("commit word did not verify")
    return True


def patched(edits):
    out = bytearray(STOCK)
    for addr, data in edits:
        out[addr - F.APP_LO:addr - F.APP_LO + len(data)] = data
    return bytes(out)


TARGET = patched([(0x08024890, b"\x12\x34"), (0x0802F123, b"\x55")])
WANT = TARGET[:F.APP_HI - F.APP_LO]
STOCK_APP = STOCK[:F.APP_HI - F.APP_LO]

w = M.ModelBootloader(BOOT, STOCK); out0 = w.outside(); w.power_budget = 10 ** 9
ok = flash2(Dfu2(w, quiet), TARGET, write=True)
total = 10 ** 9 - w.power_budget
print("normal run:", ok, "| app == target", w.app() == WANT, "| outside untouched", w.outside() == out0)
print("last flash operations:", [(o[0], hex(o[1])) + tuple(o[2:]) for o in w.log[-3:]])

bad = 0
for k in range(total + 1):
    w = M.ModelBootloader(BOOT, STOCK); w.power_budget = k
    try:
        flash2(Dfu2(w, quiet), TARGET, write=True)
    except (M.PowerLoss, M.Gone):
        pass
    a = w.app()
    if w.app_startable() and a != WANT and a != STOCK_APP:
        bad += 1
print(f"power lost at each of {total} steps: startable images that are neither stock nor target: {bad}")

w = M.ModelBootloader(BOOT, STOCK)
d = Dfu2(w, quiet)
d.erase_page(F.APP_LO); d.to_idle(); d.set_pointer(F.APP_LO)
w.partial_data_stage = 64
try:
    w.ctrl_transfer(0x21, F.DNLOAD, 2, 0, WANT[0:1024])
except IOError:
    pass
before = bytes(w.mem)
res = flash2(Dfu2(w, quiet), TARGET)
print(f"dry run after a crashed download: returned {res}; flash changed: {bytes(w.mem) != before}; startable: {w.app_startable()}")

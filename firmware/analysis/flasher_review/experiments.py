"""Run tools/dfuse_flash.py (imported, never its main) against the code-derived bootloader model. Offline only."""
import glob
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, HERE)
import dfuse_flash as F                      # no USB import happens at module level
import model_bootloader as M

F.time.sleep = lambda s: None                # the model needs no real waiting
BOOT = open(sorted(glob.glob(os.path.join(ROOT, "firmware", "stock", "boot_*_a.bin")))[-1], "rb").read()
STOCK = open(sorted(glob.glob(os.path.join(ROOT, "firmware", "stock", "firmware_*_a.bin")))[-1], "rb").read()
TMP = tempfile.TemporaryDirectory()
quiet = lambda s: None


def watch():
    return M.ModelBootloader(BOOT, STOCK)


def patched(edits):
    out = bytearray(STOCK)
    for addr, data in edits:
        out[addr - F.APP_LO:addr - F.APP_LO + len(data)] = data
    return bytes(out)


def run(w, target, **kw):
    return F.flash(F.Dfu(w, quiet), target, TMP.name, log=quiet, **kw)


TARGET = patched([(0x08024890, b"\x12\x34"), (0x0802F123, b"\x55")])
WANT = TARGET[:F.APP_HI - F.APP_LO]

print("== A. normal run against the code-derived model")
w = watch(); out0 = w.outside()
ok = run(w, TARGET, write=True)
print("   result", ok, "| app == target", w.app() == WANT, "| bootloader+device pages untouched", w.outside() == out0)
print("   flash operations:", [(o[0], hex(o[1])) + tuple(o[2:]) for o in w.log])
ok = run(w, STOCK, write=True)
print("   restore", ok, "| whole flash back to stock", bytes(w.mem) == BOOT + STOCK)

print("== B. power lost at every halfword/erase step of a write run")
w = watch(); w.power_budget = 10 ** 9; run(w, TARGET, write=True)
total = 10 ** 9 - w.power_budget
stock_app = STOCK[:F.APP_HI - F.APP_LO]
bad, outside_bad = [], 0
for k in range(total + 1):
    w = watch(); w.power_budget = k; out0 = w.outside()
    try:
        run(w, TARGET, write=True)
    except (M.PowerLoss, M.Gone):
        pass
    a = w.app()
    if w.outside() != out0:
        outside_bad += 1
    if w.app_startable() and a != WANT and a != stock_app:
        bad.append(k)
print(f"   steps in a run: {total}; cut points that touch bootloader/device pages: {outside_bad}")
print(f"   cut points that leave a STARTABLE image that is neither stock nor target: {len(bad)}"
      + (f" (steps {bad[0]}..{bad[-1]})" if bad else ""))
if bad:
    w = watch(); w.power_budget = bad[0]
    try:
        run(w, TARGET, write=True)
    except (M.PowerLoss, M.Gone):
        pass
    sp, rv = int.from_bytes(w.mem[0x3000:0x3004], "little"), int.from_bytes(w.mem[0x3004:0x3008], "little")
    print(f"   first such cut: word at 0x08003000 = {sp:#010x}, reset vector = {rv:#010x}")

print("== C. previous run died between a DNLOAD and its first GETSTATUS; then a DRY run")
w = watch()
d = F.Dfu(w, quiet)
d.erase_page(F.APP_LO)                                     # what a write run does first
d.to_idle(); d.set_pointer(F.APP_LO)
w.partial_data_stage = 64                                  # last block of page 0: only the first packet arrives
try:
    w.ctrl_transfer(0x21, F.DNLOAD, 2, 0, WANT[0:1024])
except IOError as e:
    print("   crashed run:", e, "| device state", w.state, "wlength", w.wlength)
before = bytes(w.mem); startable_before = w.app_startable()
res = run(w, TARGET)                                       # dry run, no --write
print(f"   dry run returned {res}; flash changed by the dry run: {bytes(w.mem) != before}; "
      f"startable before {startable_before} -> after {w.app_startable()}; page 0 == target page 0: "
      f"{w.app()[:0x800] == WANT[:0x800]}")

print("== D. bootloader left in vendor stream mode by an earlier, unfinished .dfu stream")
for rem in (0x3B800, 0x1000):
    w = watch(); out0 = w.outside()
    w.stream_mode, w.elem_addr, w.elem_rem, w.elems_left = 1, 0x08003000, rem, 0
    w.mem[0x3000:0x3E800] = b"\xff" * 0x3B800            # the stream start has already mass-erased the area
    try:
        res = run(w, TARGET, write=True); how = f"returned {res}"
    except F.FlashError as e:
        how = f"FlashError: {e}"
    except (M.Gone, M.Stall, IOError) as e:
        how = f"{type(e).__name__}: {e}"
    progs = [(hex(o[1]), o[2]) for o in w.log if o[0] == "prog"]
    print(f"   element bytes left {rem:#x}: {how}; device gone: {w.gone}; outside untouched: {w.outside() == out0}; "
          f"programs issued by the bootloader: {len(progs)} first {progs[:3]}")

print("== E. sticky FLASH_SR error: one page write protected")
w = watch(); out0 = w.outside(); w.wrp_pages = {0x08024800}
try:
    run(w, TARGET, write=True); how = "returned"
except F.FlashError as e:
    how = f"FlashError: {e}"
print(f"   {how}; startable: {w.app_startable()}; skipped ops after the error: "
      f"{sum(1 for o in w.log if o[0].startswith('skip'))}; outside untouched: {w.outside() == out0}")
print("   a second run without resetting the watch:")
try:
    run(w, STOCK, write=True); how = "returned"
except F.FlashError as e:
    how = f"FlashError: {e}"
print(f"   {how}; startable: {w.app_startable()}")

print("== F. truncated image file")
w = watch()
try:
    res = run(w, STOCK[:0x1000], write=True); how = f"returned {res}"
except F.FlashError as e:
    how = f"FlashError: {e}"
print(f"   {how}; startable: {w.app_startable()}; app area bytes that are still code: "
      f"{sum(1 for b in w.app()[0x1000:] if b != 0xFF)}")

print("== G. leave")
w = watch()
F.Dfu(w, quiet).leave()
print(f"   device: {w.gone}; flash unchanged: {bytes(w.mem) == BOOT + STOCK}")

print("== H. what the bootloader does with odd block-0 downloads (direct model calls)")
w = watch(); d = F.Dfu(w, quiet)
for name, blk, payload in (("1-byte 0x41", 0, b"\x41"), ("0x92 + address", 0, b"\x92\x00\x30\x00\x08"),
                           ("block 1, 1024 bytes", 1, b"\x00" * 1024), ("0x41 + 0x080037FF (unaligned)", 0, b"\x41\xff\x37\x00\x08")):
    w.log.clear(); before = bytes(w.mem); d.to_idle()
    d._download(blk, payload, name)
    print(f"   {name}: accepted, status OK; flash ops {[(o[0], hex(o[1])) for o in w.log]}; changed {bytes(w.mem) != before}")

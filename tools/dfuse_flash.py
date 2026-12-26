"""Write a LiveView application image through the watch's DfuSe bootloader, changed pages only.

  python tools/dfuse_flash.py IMAGE            dry run: read the watch, show which pages differ, change nothing
  python tools/dfuse_flash.py IMAGE --write    write the differing pages and verify
  python tools/dfuse_flash.py --leave          ask the bootloader to restart (then press the power button)
  add --wait to any of these to wait for the watch to be plugged in in update mode

IMAGE is a raw binary that starts at 0x08003000: a dump from dfuse_dump.py (0x3D000 bytes) or a build made
from one (0x3B800 bytes). Anything else is refused.

What the bootloader does was read from its code (firmware/analysis/flasher_review/REVIEW.md). It checks no
addresses, reports no flash errors and treats an application as startable when the word at 0x08003000 looks
like a RAM address. So the rules are enforced here:

  * the bootloader must be the known one (its 12 kB are read and compared) and must obey the address pointer
  * only 0x08003000..0x0803E7FF is ever erased or programmed; the bootloader below it and the per-watch pages
    above it are compared before and after
  * the pairing page 0x08003800 is left as it is on the watch unless --with-bonds is given
  * a backup of the whole flash is saved before the first erase
  * page 0 is erased first. Everything is then written and read back with the word at 0x08003000 still blank;
    only when the whole area matches is that one word programmed. Until then the bootloader refuses to start
    the application and goes to update mode by itself, so an interrupted run can simply be repeated.
  * the first request of every run is ABORT: a download left pending by a run that died is cancelled, not run
"""
import hashlib
import os
import sys
import time

APP_LO, APP_HI = 0x08003000, 0x0803E800        # half-open range that may be written
FLASH_LO, FLASH_HI = 0x08000000, 0x08040000
PAGE = 0x800
BLOCK = 1024                                    # wTransferSize of the bootloader
BOND_PAGE = 0x08003800
IMAGE_SIZES = (APP_HI - APP_LO, FLASH_HI - APP_LO)
KNOWN_BOOTLOADER = "c261670e2bad37806ebe3566ab41107b915192deae28a7c797fa56b5527285d7"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DNLOAD, UPLOAD, GETSTATUS, CLRSTATUS, GETSTATE, ABORT = 1, 2, 3, 4, 5, 6
ST_IDLE, ST_DNBUSY, ST_DNLOAD_IDLE, ST_ERROR = 2, 4, 5, 10
REQUEST_NAMES = {1: "DNLOAD", 2: "UPLOAD", 3: "GETSTATUS", 4: "CLRSTATUS", 5: "GETSTATE", 6: "ABORT"}
BLANK = b"\xff\xff\xff\xff"
ATTEMPTS = 6                                    # runs from the top after a USB failure before giving up
REPLUG = ("Unplug the watch, switch it off (hold the power button), and put it back into update mode before "
          "trying again: the bootloader skips every write after a flash error until it is restarted.")


class FlashError(RuntimeError):
    pass


def check_range(addr, length):
    """The one gate every erase and program address goes through."""
    if length <= 0 or length % 4 or addr % 4:
        raise FlashError(f"refusing unaligned operation at {addr:#010x} (+{length})")
    if not (APP_LO <= addr and addr + length <= APP_HI):
        raise FlashError(f"refusing address {addr:#010x} (+{length}): outside {APP_LO:#010x}..{APP_HI - 1:#010x}")


class Dfu:
    """DfuSe requests. `dev` only needs ctrl_transfer(), so a model of the bootloader can stand in for the watch."""

    def __init__(self, dev, log=print, sleep=time.sleep):
        self.dev, self.log, self.sleep = dev, log, sleep
        self.requests, self.last, self.where = 0, "nothing", "start"

    def _ctrl(self, request_type, request, value, index, data, timeout=2000):
        self.requests += 1
        self.last = f"{REQUEST_NAMES.get(request, request)} block {value} while {self.where}"
        return self.dev.ctrl_transfer(request_type, request, value, index, data, timeout=timeout)

    def state(self):
        return bytes(self._ctrl(0xA1, GETSTATE, 0, 0, 1, timeout=2000))[0]

    def reset_protocol(self):
        """Back to dfuIDLE without ever sending GETSTATUS (which would run a pending download)."""
        self._ctrl(0x21, ABORT, 0, 0, None, timeout=2000)
        for _ in range(2):
            if self.state() == ST_IDLE:
                return
            self._ctrl(0x21, CLRSTATUS, 0, 0, None, timeout=2000)   # other states -> error -> idle
        if self.state() != ST_IDLE:
            raise FlashError(f"the bootloader will not go idle (state {self.state()}). " + REPLUG)

    def _download(self, block, data, what):
        """One DNLOAD and the two GETSTATUS requests that run it. The bootloader never reports a flash error,
        so success here only means the request was taken; reading back is the real check."""
        try:
            self._ctrl(0x21, DNLOAD, block, 0, data, timeout=5000)
            first = bytes(self._ctrl(0xA1, GETSTATUS, 0, 0, 6, timeout=5000))
        except BaseException:
            try:                                             # cancel it if it is still only pending
                self._ctrl(0x21, ABORT, 0, 0, None, timeout=1000)
            except Exception:
                pass
            raise
        if first[4] != ST_DNBUSY:
            raise FlashError(f"{what}: unexpected state {first[4]} after the request")
        self.sleep(min(int.from_bytes(first[1:4], "little"), 2000) / 1000)
        second = bytes(self._ctrl(0xA1, GETSTATUS, 0, 0, 6, timeout=5000))
        if second[4] != ST_DNLOAD_IDLE:
            raise FlashError(f"{what}: unexpected state {second[4]} afterwards")

    def set_pointer(self, addr):
        if not (FLASH_LO <= addr < FLASH_HI):
            raise FlashError(f"refusing pointer {addr:#010x}")
        self._download(0, bytes([0x21]) + addr.to_bytes(4, "little"), f"set pointer {addr:#010x}")

    def read(self, addr, length):
        if not (FLASH_LO <= addr and addr + length <= FLASH_HI):
            raise FlashError(f"refusing to read {addr:#010x} (+{length})")
        self.where = f"reading {addr:#010x} (+{length:#x})"
        self.reset_protocol()
        self.set_pointer(addr)
        self.reset_protocol()
        data, block = bytearray(), 2
        while len(data) < length:
            want = min(BLOCK, length - len(data))
            chunk = bytes(self._ctrl(0xA1, UPLOAD, block, 0, want, timeout=5000))
            if len(chunk) != want:
                raise FlashError(f"short read at {addr + len(data):#010x}: {len(chunk)} of {want}")
            data += chunk
            block += 1
        self.reset_protocol()
        return bytes(data)

    def erase_page(self, addr):
        check_range(addr, PAGE)
        if addr % PAGE:
            raise FlashError(f"refusing unaligned erase at {addr:#010x}")
        self.where = f"erasing {addr:#010x}"
        self.reset_protocol()
        self._download(0, bytes([0x41]) + addr.to_bytes(4, "little"), f"erase {addr:#010x}")

    def program(self, addr, data):
        """Program up to one block at addr. All-blank data is skipped (erased flash already reads 0xFF)."""
        check_range(addr, len(data))
        if len(data) > BLOCK:
            raise FlashError("one block at a time")
        if data == b"\xff" * len(data):
            return
        self.where = f"programming {addr:#010x} (+{len(data):#x})"
        self.reset_protocol()
        self.set_pointer(addr)                               # block 2 is programmed exactly at the pointer
        self._download(2, data, f"program {addr:#010x}")

    def leave(self):
        """End of transfer: the bootloader resets the watch in the status stage of the next GETSTATUS."""
        self.reset_protocol()
        self._ctrl(0x21, DNLOAD, 0, 0, None, timeout=2000)
        try:
            self._ctrl(0xA1, GETSTATUS, 0, 0, 6, timeout=2000)
            self.sleep(0.5)
            self.state()
        except Exception:
            return True                                      # it stopped answering: it has restarted
        return False


def check_image(image):
    if len(image) not in IMAGE_SIZES:
        raise FlashError(f"the image is {len(image):#x} bytes; expected {IMAGE_SIZES[0]:#x} (a build) or "
                         f"{IMAGE_SIZES[1]:#x} (a dump)")
    sp, reset = int.from_bytes(image[0:4], "little"), int.from_bytes(image[4:8], "little")
    if (sp & 0x2FFE0000) != 0x20000000 or not reset & 1 or not (APP_LO <= reset - 1 < APP_HI):
        raise FlashError("the image does not start with a valid stack pointer and reset vector")
    o = reset - 1 - APP_LO
    if image[o:o + 2] == b"\xff\xff":
        raise FlashError("the image has no code at its reset vector")


def plan(current, image, with_bonds=False):
    """Return (target for the application area, page addresses that differ)."""
    target = bytearray(image[:APP_HI - APP_LO])
    if not with_bonds:
        o = BOND_PAGE - APP_LO
        target[o:o + PAGE] = current[o:o + PAGE]
    target = bytes(target)
    pages = [APP_LO + o for o in range(0, len(target), PAGE) if current[o:o + PAGE] != target[o:o + PAGE]]
    return target, pages


def flash(dfu, image, backup_dir, write=False, with_bonds=False, log=print, progress=None):
    """Returns True when the watch holds the image, False after a dry run that found differences.
    `progress` (a dict) is kept up to date with what state the watch is in, for error reporting."""
    progress = {} if progress is None else progress
    progress["state"] = "untouched"
    check_image(image)
    dfu.reset_protocol()
    boot = dfu.read(FLASH_LO, APP_LO - FLASH_LO)
    if hashlib.sha256(boot).hexdigest() != KNOWN_BOOTLOADER:
        raise FlashError("this is not the bootloader this tool was checked against, or it is not obeying the "
                         "address pointer; nothing was changed. " + REPLUG)
    log("bootloader recognised")
    current = dfu.read(APP_LO, APP_HI - APP_LO)
    device = dfu.read(APP_HI, FLASH_HI - APP_HI)
    if dfu.read(APP_LO, APP_HI - APP_LO) != current:
        raise FlashError("two reads of the watch differ; nothing was changed")
    bonds = int.from_bytes(current[BOND_PAGE - APP_LO:BOND_PAGE - APP_LO + 2], "little")
    log(f"pairing page on the watch: {'blank' if bonds == 0xFFFF else f'{bonds} stored device(s)'}")
    target, pages = plan(current, image, with_bonds)
    log(f"watch now : sha256 {hashlib.sha256(current).hexdigest()[:16]}")
    log(f"target    : sha256 {hashlib.sha256(target).hexdigest()[:16]}")
    if not pages:
        log("the watch already holds this image; nothing to do")
        return True
    for p in pages:
        o = p - APP_LO
        n = sum(1 for a, b in zip(current[o:o + PAGE], target[o:o + PAGE]) if a != b)
        log(f"  page {p:#010x}: {n} byte(s) differ")
    log(f"{len(pages)} page(s) differ" + ("" if write else "; dry run, nothing changed (add --write)"))
    if not write:
        return False

    os.makedirs(backup_dir, exist_ok=True)
    stamp, n = time.strftime("%Y%m%d-%H%M%S"), 0
    while True:                                              # never overwrite an earlier backup
        backup = os.path.join(backup_dir, f"flash_before_{stamp}{'_%d' % n if n else ''}.bin")
        try:
            with open(backup, "xb") as f:
                f.write(boot + current + device)
            break
        except FileExistsError:
            n += 1
    log(f"backup of the whole flash saved: {backup}")

    def page(p):
        return target[p - APP_LO:p - APP_LO + PAGE]

    def write_page(p, data):
        dfu.erase_page(p)
        for i in range(0, PAGE, BLOCK):
            dfu.program(p + i, data[i:i + BLOCK])
        if dfu.read(p, PAGE) != data:
            raise FlashError(f"page {p:#010x} did not verify. The application cannot start (its first word is "
                             "blank), so the watch stays in update mode. " + REPLUG)

    log(f"erasing page {APP_LO:#010x}: from here until the last step the watch can only start in update mode")
    dfu.erase_page(APP_LO)
    if dfu.read(APP_LO, PAGE) != b"\xff" * PAGE:
        raise FlashError("page 0 did not erase; nothing was changed. " + REPLUG)
    progress["state"] = "blank"
    for p in pages:
        if p != APP_LO:
            write_page(p, page(p))
            log(f"  page {p:#010x} written and verified")
    write_page(APP_LO, BLANK + page(APP_LO)[4:])
    log(f"  page {APP_LO:#010x} written and verified, first word still blank")
    if dfu.read(APP_LO, APP_HI - APP_LO) != BLANK + target[4:]:
        raise FlashError("the whole-area check failed before the last step; the watch stays in update mode. " + REPLUG)
    if dfu.read(FLASH_LO, APP_LO - FLASH_LO) != boot or dfu.read(APP_HI, FLASH_HI - APP_HI) != device:
        raise FlashError("the bootloader or the per-watch pages read differently than before. This should be "
                         "impossible; the watch stays in update mode. Do not continue without investigating.")
    log("whole area verified; bootloader and per-watch pages unchanged; writing the first word")
    progress["state"] = "committing"
    dfu.program(APP_LO, target[:4])
    final = dfu.read(APP_LO, APP_HI - APP_LO)
    if final != target:
        dfu.erase_page(APP_LO)
        blank = dfu.read(APP_LO, PAGE) == b"\xff" * PAGE
        progress["state"] = "blank" if blank else "unknown"
        raise FlashError("the first word did not verify; page 0 " + ("was erased again, so the watch stays in "
                         "update mode. " if blank else "could NOT be erased again: do not start the watch. ") + REPLUG)
    progress["state"] = "done"
    log(f"done: application area verified, sha256 {hashlib.sha256(final).hexdigest()[:16]}")
    return True


STATE_TEXT = {
    "untouched": "Nothing on the watch was changed.",
    "blank": "The application's first word is blank, so the watch can only start in update mode. Run the same "
             "command again to finish; nothing is lost.",
    "committing": "The run stopped during the very last step. Run the same command again before starting the watch.",
    "unknown": "The state of page 0 is unknown. Do not start the watch; run the same command again.",
    "done": "The image was written and verified.",
}


def open_watch(wait):
    import libusb_package
    import usb.core

    def find():
        return libusb_package.find(idVendor=0x0FCE, idProduct=0xF0FA)

    def alive(dev):
        try:
            dev.ctrl_transfer(0x80, 6, 0x0100, 0, 18, timeout=500)
            return True
        except usb.core.USBError:
            return False

    dev = find()
    if dev is not None and alive(dev):
        return dev
    if not wait:
        sys.exit("no responsive LiveView in update mode (plug it in while holding both buttons, or add --wait)")
    print("waiting for the watch in update mode ...", flush=True)
    deadline = time.time() + 900
    while time.time() < deadline:
        dev = find()
        if dev is not None and alive(dev):
            print("found", flush=True)
            return dev
        time.sleep(0.3)
    sys.exit("gave up waiting after 15 minutes")


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    flags = {a for a in sys.argv[1:] if a.startswith("--")}
    unknown = flags - {"--write", "--wait", "--leave", "--with-bonds"}
    if unknown or len(args) > 1 or (not args and "--leave" not in flags):
        sys.exit(__doc__)
    log = lambda s: print(s, flush=True)
    image = None
    if args:
        with open(args[0], "rb") as f:
            image = f.read()
        try:
            check_image(image)
        except FlashError as e:
            sys.exit(f"REFUSED: {e}")
    # The bootloader sets its USB up again whenever its USB-power sense line (PC6) blips, without the PC
    # noticing; from then on every request fails until the cable is replugged. flash() can be repeated from
    # the top at any point, so on a USB failure: say what state the watch is in, wait for it to answer again
    # and start over.
    wait = "--wait" in flags
    for attempt in range(1, ATTEMPTS + 1):
        dfu = Dfu(open_watch(wait), log)
        progress, started = {"state": "untouched"}, time.time()
        try:
            if image is not None:
                done = flash(dfu, image, os.path.join(ROOT, "firmware", "backups"), write="--write" in flags,
                             with_bonds="--with-bonds" in flags, log=log, progress=progress)
                log(f"({time.time() - started:.1f} s, {dfu.requests} USB requests)")
                if not done:
                    return
            if "--leave" in flags:
                if dfu.leave():
                    log("the watch has restarted; press its power button to start it")
                else:
                    log("the watch did not restart; unplug it and hold the power button instead")
            return
        except KeyboardInterrupt:
            sys.exit(f"INTERRUPTED. {STATE_TEXT[progress['state']]}")
        except FlashError as e:
            sys.exit(f"STOPPED: {e}\n{STATE_TEXT[progress['state']]}")
        except Exception as e:                               # USB errors and anything unforeseen
            log(f"USB STOPPED after {time.time() - started:.1f} s and {dfu.requests} requests, at {dfu.last} "
                f"({type(e).__name__}: {e}).\n{STATE_TEXT[progress['state']]}")
            if attempt == ATTEMPTS:
                sys.exit(f"giving up after {ATTEMPTS} attempts")
            log("REPLUG the USB cable (no buttons) and leave the watch lying still; starting over when it answers")
            wait = True


if __name__ == "__main__":
    main()

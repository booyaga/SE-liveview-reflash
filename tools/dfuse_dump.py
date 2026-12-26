"""Read the LiveView's flash through its ST DfuSe bootloader. Never erases or writes flash.

  python tools/dfuse_dump.py           dump now
  python tools/dfuse_dump.py --wait    wait for the watch to be re-plugged in update mode, then dump at once

The only host-to-device data sent is the DfuSe "set address pointer" command (0x21), which changes a
variable in the bootloader's RAM. The erase command (0x41) and data downloads are never sent.
"""
import hashlib
import os
import sys
import time

import libusb_package
import usb.core

VID, PID = 0x0FCE, 0xF0FA
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "firmware", "stock")
BLOCK = 1024                                   # wTransferSize from the DFU functional descriptor
REGIONS = [("firmware", 0x08003000, 0x3D000), ("boot", 0x08000000, 0x3000)]
STATES = {2: "dfuIDLE", 3: "dfuDNLOAD-SYNC", 4: "dfuDNBUSY", 5: "dfuDNLOAD-IDLE", 9: "dfuUPLOAD-IDLE", 10: "dfuERROR"}
DNLOAD, UPLOAD, GETSTATUS, CLRSTATUS, ABORT = 1, 2, 3, 4, 6


def find():
    return libusb_package.find(idVendor=VID, idProduct=PID)


def alive(dev):
    try:
        dev.ctrl_transfer(0x80, 6, 0x0100, 0, 18, timeout=500)
        return True
    except usb.core.USBError:
        return False


def status(dev):
    r = bytes(dev.ctrl_transfer(0xA1, GETSTATUS, 0, 0, 6, timeout=2000))
    return r[0], r[4], int.from_bytes(r[1:4], "little")      # status, state, poll timeout ms


def get_state(dev):
    return bytes(dev.ctrl_transfer(0xA1, 5, 0, 0, 1, timeout=2000))[0]      # GETSTATE: no side effects


def to_idle(dev):
    # ABORT first and never GETSTATUS here: GETSTATUS would run a download left pending by a tool that died
    dev.ctrl_transfer(0x21, ABORT, 0, 0, None, timeout=2000)
    for _ in range(2):
        if get_state(dev) == 2:
            return
        dev.ctrl_transfer(0x21, CLRSTATUS, 0, 0, None, timeout=2000)
    state = get_state(dev)
    if state != 2:
        raise RuntimeError(f"device will not go idle (state {STATES.get(state, state)})")


def set_pointer(dev, addr):
    cmd = bytes([0x21]) + addr.to_bytes(4, "little")
    assert cmd[0] == 0x21 and len(cmd) == 5, "only the set-address-pointer command may be sent"
    dev.ctrl_transfer(0x21, DNLOAD, 0, 0, cmd, timeout=2000)
    for _ in range(4):                          # GETSTATUS executes the command, then reports the result
        st, state, poll = status(dev)
        time.sleep(poll / 1000)
        if state == 5:
            break
    if st != 0 or state != 5:
        raise RuntimeError(f"set pointer {addr:#x} failed (state {STATES.get(state, state)}, status {st})")
    dev.ctrl_transfer(0x21, ABORT, 0, 0, None, timeout=2000)


def read(dev, addr, length, use_default_pointer=False):
    to_idle(dev)
    if not use_default_pointer:
        set_pointer(dev, addr)
        to_idle(dev)
    data = b""
    block = 2                                   # DfuSe: address = pointer + (block - 2) * transfer size
    while len(data) < length:
        want = min(BLOCK, length - len(data))
        chunk = bytes(dev.ctrl_transfer(0xA1, UPLOAD, block, 0, want, timeout=5000))
        if len(chunk) != want:
            raise RuntimeError(f"short read at {addr+len(data):#x}: {len(chunk)} of {want}")
        data += chunk
        block += 1
    dev.ctrl_transfer(0x21, ABORT, 0, 0, None, timeout=2000)
    return data


def main():
    if "--wait" in sys.argv:
        print("waiting for the watch to be re-plugged in update mode ...", flush=True)
        deadline = time.time() + 900
        dev = None
        while time.time() < deadline:
            dev = find()
            if dev is not None and alive(dev):
                break
            dev = None
            time.sleep(0.3)
        if dev is None:
            sys.exit("gave up waiting after 15 minutes")
        print("responsive device found", flush=True)
    else:
        dev = find()
        if dev is None:
            sys.exit("no LiveView in update mode")
    os.makedirs(OUT, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    to_idle(dev)
    print("state:", STATES.get(get_state(dev)), flush=True)

    # Firmware first, without sending anything: the bootloader's pointer starts at 0x08003000.
    head = read(dev, 0x08003000, BLOCK, use_default_pointer=True)
    sp, reset = int.from_bytes(head[0:4], "little"), int.from_bytes(head[4:8], "little")
    default_ok = (sp >> 16) == 0x2000 and (reset >> 16) in range(0x0800, 0x0804)
    print(f"default-pointer read: stack {sp:#010x}, reset {reset:#010x} -> {'looks like 0x08003000' if default_ok else 'unexpected'}", flush=True)

    for name, addr, length in REGIONS:
        copies = []
        for tag in "ab":
            use_default = default_ok and addr == 0x08003000 and tag == "a"
            data = read(dev, addr, length, use_default_pointer=use_default)
            path = os.path.join(OUT, f"{name}_{stamp}_{tag}.bin")
            with open(path, "xb") as f:
                f.write(data)
            copies.append(data)
            print(f"{name} read {tag}: {len(data)} bytes, sha256 {hashlib.sha256(data).hexdigest()[:16]}, {os.path.relpath(path, ROOT)}", flush=True)
        print(f"{name}: two reads {'MATCH' if copies[0] == copies[1] else 'DIFFER'}", flush=True)
    print("done; device left idle, nothing written", flush=True)


if __name__ == "__main__":
    main()

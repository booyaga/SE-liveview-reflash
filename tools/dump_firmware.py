"""Read the LiveView's bootloader and firmware over USB DFU. Reads only; writes nothing to the watch.

  python tools/dump_firmware.py           show the DFU device, then dump it twice and compare
  python tools/dump_firmware.py --info    only show what the device reports

The watch must be in update mode (screen shows "DFU") and have the WinUSB driver (Zadig).
Dumps go to firmware/stock/ and are never overwritten.
"""
import hashlib
import os
import subprocess
import sys
import time

import libusb_package
import usb.util

VID, PID = 0x0FCE, 0xF0FA
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DFU_UTIL = os.path.join(ROOT, "tools", "dfu-util", "dfu-util-0.11-binaries", "win64", "dfu-util.exe")
OUT = os.path.join(ROOT, "firmware", "stock")
REGIONS = [("boot", 0x08000000, 0x3000), ("firmware", 0x08003000, 0x3D000)]   # 256 kB flash


def show_device():
    dev = libusb_package.find(idVendor=VID, idProduct=PID)
    if dev is None:
        others = [f"{d.idVendor:04x}:{d.idProduct:04x}" for d in libusb_package.find(find_all=True)]
        sys.exit(f"No LiveView in update mode (0fce:f0fa). USB devices seen: {', '.join(others)}")
    print(f"Found {VID:04x}:{PID:04x}, bcdDevice {dev.bcdDevice:04x}")
    try:
        for cfg in dev:
            for intf in cfg:
                try:
                    name = usb.util.get_string(dev, intf.iInterface) if intf.iInterface else ""
                except Exception as e:                      # no driver bound yet
                    name = f"<string unreadable: {e}>"
                print(f"  config {cfg.bConfigurationValue} interface {intf.bInterfaceNumber} alt {intf.bAlternateSetting}: "
                      f"class {intf.bInterfaceClass:02x}/{intf.bInterfaceSubClass:02x}/{intf.bInterfaceProtocol:02x} {name!r}")
                if intf.extra_descriptors:
                    print("    extra:", bytes(intf.extra_descriptors).hex(" "))
    except Exception as e:
        print("  could not read descriptors:", e)


def dump(name, addr, length, tag):
    path = os.path.join(OUT, f"{name}_{tag}.bin")
    cmd = [DFU_UTIL, "-d", f"{VID:04x}:{PID:04x}", "-c", "1", "-i", "0", "-a", "0",
           "-s", f"0x{addr:08x}:0x{length:x}", "-U", path]
    print(">", " ".join(cmd[1:]))
    r = subprocess.run(cmd, capture_output=True, text=True)
    tail = (r.stdout + r.stderr).strip().splitlines()[-6:]
    print("  " + "\n  ".join(tail))
    if r.returncode or not os.path.exists(path):
        sys.exit(f"dump of {name} failed (exit {r.returncode})")
    data = open(path, "rb").read()
    print(f"  {len(data)} bytes, sha256 {hashlib.sha256(data).hexdigest()[:16]}")
    return data


def main():
    show_device()
    if "--info" in sys.argv:
        return
    os.makedirs(OUT, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for name, addr, length in REGIONS:
        a = dump(name, addr, length, stamp + "_a")
        b = dump(name, addr, length, stamp + "_b")
        print(f"  {name}: two reads {'MATCH' if a == b else 'DIFFER - do not trust this dump'}")
        if name == "firmware":
            sp, reset = int.from_bytes(a[0:4], "little"), int.from_bytes(a[4:8], "little")
            print(f"  vector table: stack {sp:#010x}, reset {reset:#010x} (expected 0x20000400, 0x08035801)")


if __name__ == "__main__":
    main()

"""Probe the LiveView bootloader with read-only (device-to-host) DFU requests. Sends no download/erase."""
import sys
import libusb_package, usb.core, usb.util

dev = libusb_package.find(idVendor=0x0FCE, idProduct=0xF0FA)
if dev is None:
    sys.exit("no device")
if "--reset" in sys.argv:
    try:
        dev.reset(); print("port reset done")
    except usb.core.USBError as e:
        print("reset:", e)
    import time; time.sleep(2)
    dev = libusb_package.find(idVendor=0x0FCE, idProduct=0xF0FA)
    if dev is None: sys.exit("device gone after reset")

def tryreq(label, bm, req, val, idx, length):
    try:
        r = bytes(dev.ctrl_transfer(bm, req, val, idx, length, timeout=2000))
        print(f"{label}: OK {len(r)} bytes: {r[:32].hex(' ')}")
        return r
    except usb.core.USBError as e:
        print(f"{label}: {e}")

tryreq("device descriptor", 0x80, 6, 0x0100, 0, 18)
tryreq("config descriptor", 0x80, 6, 0x0200, 0, 64)
tryreq("device descriptor again", 0x80, 6, 0x0100, 0, 18)
steps = ("before set_configuration", "after set_configuration", "after claim + set alt 0")
if "--gentle" in sys.argv: steps = steps[:1]
for step in steps:
    print("---", step)
    if step.startswith("after set_conf"):
        try: dev.set_configuration()
        except usb.core.USBError as e: print("set_configuration:", e)
    if step.startswith("after claim"):
        try:
            usb.util.claim_interface(dev, 0); dev.set_interface_altsetting(0, 0)
        except usb.core.USBError as e: print("claim/set alt:", e)
    tryreq("GETSTATE  (a1 05)", 0xA1, 5, 0, 0, 1)
    tryreq("GETSTATUS (a1 03)", 0xA1, 3, 0, 0, 6)
    tryreq("GETSTATUS to device (80 00)", 0x80, 0, 0, 0, 2)

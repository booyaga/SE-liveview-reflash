"""Emulator checks for build 1b as a whole (A1, A5, raw-pixel message R1/R2, pairing-mode patch P1/P2).

  python tools/test_build1b.py

Touches no hardware. The pairing-mode checks run the stock timeout code and the new routine in the CPU emulator
of emu_check.py. The raw-pixel checks reuse the emulated watch of firmware/analysis/rawpixel/test_rawpixel.py
(complete main-loop passes, the real display driver layers, a model of the panel) on the complete 1b image, so
they also show that the patches do not get in each other's way.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "firmware", "analysis", "rawpixel"))
import build1                                    # noqa: E402
import emu_check as E                            # noqa: E402
import test_rawpixel as R                        # noqa: E402

PAIRING, PAIR_START = 0x2000F12C, 0x2000F134
TIMEOUT_CODE, CONTINUE, POWER_OFF = 0x0800530C, 0x0800533E, 0x08026898
TICKS, GPIO_READ, PAIRING_END = 0x08034370, 0x08030774, 0x0801D838
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append(bool(ok))
    print(f"  {'PASS' if ok else 'FAIL'} {name}{'  [' + detail + ']' if detail else ''}", flush=True)


def pairing(app, elapsed_ms, on_usb_power, flag=1):
    """Run the main loop's pairing-mode timeout code once. Returns (what happened, flag afterwards, calls)."""
    e = E.Emu(app)
    calls = []
    e.wr32(PAIRING, flag); e.wr32(PAIR_START, 5000)
    e.stub(TICKS, lambda emu: 5000 + elapsed_ms)

    def gpio(emu):                                # GPIO_ReadInputDataBit(port r0, pin r1)
        calls.append(("gpio", emu.r(0), emu.r(1)))
        return 0 if on_usb_power else 1           # PC6 is low while USB power is present
    e.stub(GPIO_READ, gpio)
    e.stub(PAIRING_END, lambda emu: calls.append(("pairing_end",)) or 0)
    sp = e.sp - 0x100
    e.run(TIMEOUT_CODE, stops=(CONTINUE, POWER_OFF))
    what = {CONTINUE: "continue", POWER_OFF: "power off"}[e.stopped_at]
    balanced = e.uc.reg_read(E.UC_ARM_REG_SP) == sp
    return what, e.rd32(PAIRING), calls, balanced


def main():
    stock = E.STOCK[:0x3B800]
    one_b = open(os.path.join(ROOT, "firmware", "build1", "liveview_1b.bin"), "rb").read()
    rebuilt = build1.build(E.STOCK, build1.VARIANTS["1b"])
    patches = build1.VARIANTS["1b"]
    diff = [i for i in range(len(stock)) if stock[i] != one_b[i]]
    inside = all(any(p["addr"] <= 0x08003000 + i < p["addr"] + len(p["new"]) for p in patches) for i in diff)
    print("[image]")
    check("liveview_1b.bin is what build1.py builds, and differs from stock only inside its listed patches",
          one_b == rebuilt and inside, f"{len(diff)} bytes differ")
    free = all(b == 0xFF for b in stock[0x08035B34 - 0x08003000:])
    check("the two new routines lie in flash that is erased in stock (0x08035B34..0x0803E7FF)",
          free and all(p["addr"] >= 0x08035B34 for p in patches if set(p["old"]) == {0xFF} and len(p["old"]) > 6))

    print("[pairing-mode timeout]")
    for name, app, patched in (("stock", stock, False), ("1b", one_b, True)):
        what, flag, calls, bal = pairing(app, 179000, True)
        check(f"{name}: 179 s into pairing mode: carries on, nothing called", what == "continue" and flag == 1
              and not calls and bal)
        what, flag, calls, bal = pairing(app, 600000, True, flag=0)
        check(f"{name}: not in pairing mode: carries on", what == "continue" and flag == 0 and not calls and bal)
        what, flag, calls, bal = pairing(app, 180001, False)
        check(f"{name}: 180 s up, on battery: pairing mode ended and the watch powers off (stock behaviour)",
              what == "power off" and flag == 0 and ("pairing_end",) in calls and bal, f"{what}, calls {calls}")
        what, flag, calls, bal = pairing(app, 180001, True)
        if patched:
            check(f"{name}: 180 s up, on USB power: stays in pairing mode, no power-off, stack untouched",
                  what == "continue" and flag == 1 and calls == [("gpio", 0x40011000, 0x40)] and bal,
                  f"{what}, calls {calls}")
            what, flag, calls, bal = pairing(app, 5_000_000, True)
            check(f"{name}: 83 minutes in pairing mode on USB power: still on", what == "continue" and flag == 1 and bal)
            what, flag, calls, bal = pairing(app, 5_000_000, False)
            check(f"{name}: ... and unplugged after that: powers off at once", what == "power off" and flag == 0)
        else:
            check(f"{name}: 180 s up, on USB power: powers off all the same (what the patch changes)",
                  what == "power off" and flag == 0, what)

    print("[existing 1a behaviour in 1b]")
    check("3 s after an unanswered message the link is kept", E.link_check(one_b, 0, 5000) == "keep")
    s = E.send_many(one_b, 25)
    check("25 unacknowledged messages are all sent, pending table empty", s["sent"] == 25 and s["pending"] == bytes(20))
    p = E.parse(one_b, E.frame(68, b"\x00"))
    body = p["sent"][0] if p["sent"] else b""
    check("version query answers 1.0.C.0.02", body.endswith(b"1.0.C.0.02") and len(body) == 35, body[6:].decode("latin-1"))

    print("[raw-pixel message on the complete 1b image, emulated watch, host never acknowledges]")
    px = R.test_pixels(128, 39, 5)
    w = R.Watch(one_b, chunk=97)
    w.settle(extra=3)
    res = w.host_send(R.drawraw(0, 50, 128, 39, px))
    first = res["sent"] == [R.frame(7, b"\x01"), R.frame(0x61, b"\x00")]
    check("dark watch, one DRAWRAW: screen switched on (status 7 [01]) and the strip drawn (reply 61 [00])", first,
          str([m.hex() for m in res["sent"]]))
    w.run_ms(4000)
    check("4 silent seconds later the link is still up", "drop_link" not in w.forbidden and not w.forbidden,
          str(w.forbidden))
    before = dict(w.panel.ram)
    px2 = R.test_pixels(21, 13, 9)
    res = w.host_send(R.drawraw(107, 115, 21, 13, px2))
    check("a second rectangle in the bottom-right corner arrives pixel for pixel",
          res["sent"] == [R.frame(0x61, b"\x00")] and R.drawn_ok(w, res, 107, 115, 21, 13, px2, before))
    before = dict(w.panel.ram)
    res = w.host_send(R.drawraw(120, 0, 9, 1, R.test_pixels(9, 1, 1)))
    check("a rectangle sticking out of the screen is refused (61 [01]) and nothing is drawn",
          res["sent"] == [R.frame(0x61, b"\x01")] and dict(w.panel.ram) == before)
    res = w.host_send(R.frame(68, b"\x00"))
    check("the version query still works afterwards", len(res["sent"]) == 1 and res["sent"][0].endswith(b"1.0.C.0.02"))
    png, png_pixels = R.small_png()
    w = R.Watch(one_b, chunk=97)
    R.picture_mode(w)
    before = dict(w.panel.ram)
    res = w.host_send(R.frame(19, bytes([40, 30, 1]) + png))
    check("a stock PNG picture message is still acknowledged (20 [00]) and drawn on 1b",
          res["sent"] == [R.frame(20, b"\x00")] and R.drawn_ok(w, res, 40, 30, 16, 12, png_pixels, before),
          str([m.hex()[:16] for m in res["sent"]]))

    print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed")
    print("ALL CHECKS PASSED" if all(RESULTS) else "SOME CHECKS FAILED")
    sys.exit(0 if all(RESULTS) else 1)


if __name__ == "__main__":
    try:
        main()
    except E.UcError as e:
        sys.exit(f"emulator error: {e}")

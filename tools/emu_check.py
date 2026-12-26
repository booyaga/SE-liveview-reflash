"""Run the patched routines of each build in a CPU emulator and compare with stock. Touches no hardware.

  python tools/emu_check.py

Each check executes the firmware's own machine code (Unicorn, Cortex-M3) with the watch's RAM variables set
up for one situation, and looks at what the code does: which branch it takes, what it writes, what it sends.
"""
import glob
import os
import sys

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE, UcError
from unicorn.arm_const import (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP,
                               UC_ARM_REG_LR, UC_ARM_REG_PC)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STOCK = open(sorted(glob.glob(os.path.join(ROOT, "firmware", "stock", "firmware_*_a.bin")))[-1], "rb").read()
BOOT = open(sorted(glob.glob(os.path.join(ROOT, "firmware", "stock", "boot_*_a.bin")))[-1], "rb").read()
DATA_INIT = open(os.path.join(ROOT, "firmware", "analysis", "hardware", "data_init.bin"), "rb").read()
RET = 0x0FFF0000

# firmware addresses (stock 1.0.A.0.16)
PARSE, SEND_RAW, DROP_LINK, RFCOMM_SEND, DELAY = 0x08024340, 0x080247B4, 0x0800483C, 0x08029068, 0x080342F8
LINK_CHECK, AFTER_CHECK = 0x080052B2, 0x0800530C
PENDING, ACK_IDLE, ACK_TIMER, CONN_FLAGS, HANDLE = 0x2000EFE4, 0x2000F25F, 0x2000F148, 0x2000F254, 0x2000FF7C
TXBUF, RXBUF = 0x20008D24, 0x20001000


class Emu:
    def __init__(self, app):
        self.uc = uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        uc.mem_map(0x08000000, 0x40000)
        uc.mem_write(0x08000000, BOOT)
        uc.mem_write(0x08003000, STOCK)
        uc.mem_write(0x08003000, app)
        uc.mem_map(0x20000000, 0x10000)
        uc.mem_write(0x2000F288, DATA_INIT)
        uc.mem_map(0x40000000, 0x30000)
        uc.mem_map(0xE0000000, 0x100000)
        uc.mem_map(RET, 0x1000)
        self.sp = int.from_bytes(app[0:4], "little")
        self.stubs, self.stops, self.stopped_at, self.sent = {}, set(), None, []
        uc.hook_add(UC_HOOK_CODE, self._hook)

    def stub(self, addr, fn):
        """Replace a firmware function by a Python one: fn(emu) returns the value for r0."""
        self.uc.mem_write(addr, bytes.fromhex("7047"))        # bx lr
        self.stubs[addr] = fn

    def _hook(self, uc, address, size, user):
        if address in self.stops:
            self.stopped_at = address
            uc.emu_stop()
        elif address in self.stubs:
            uc.reg_write(UC_ARM_REG_R0, self.stubs[address](self) & 0xFFFFFFFF)

    def r(self, n):
        return self.uc.reg_read((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)[n])

    def rd(self, addr, n=1):
        return bytes(self.uc.mem_read(addr, n))

    def rd32(self, addr):
        return int.from_bytes(self.rd(addr, 4), "little")

    def wr(self, addr, data):
        self.uc.mem_write(addr, bytes(data))

    def wr32(self, addr, value):
        self.wr(addr, (value & 0xFFFFFFFF).to_bytes(4, "little"))

    def run(self, addr, args=(), stops=(), limit=200000):
        uc = self.uc
        for reg, v in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3), args):
            uc.reg_write(reg, v & 0xFFFFFFFF)
        uc.reg_write(UC_ARM_REG_SP, self.sp - 0x100)
        uc.reg_write(UC_ARM_REG_LR, RET | 1)
        self.stops, self.stopped_at = set(stops), None
        uc.emu_start(addr | 1, RET, count=limit)
        if self.stopped_at is None and uc.reg_read(UC_ARM_REG_PC) & ~1 != RET:
            raise RuntimeError(f"did not finish (pc {uc.reg_read(UC_ARM_REG_PC):#010x})")
        return uc.reg_read(UC_ARM_REG_R0)

    def with_radio(self):
        """Stub the RFCOMM send and the delay so that sending 'works' and is recorded."""
        def send(e):
            self.sent.append(e.rd(e.r(1), e.r(2)))
            return e.r(2)
        self.stub(RFCOMM_SEND, send)
        self.stub(DELAY, lambda e: 0)
        self.wr32(HANDLE, 3)
        return self


def frame(msg_id, payload=b""):
    return bytes([msg_id, 4]) + len(payload).to_bytes(4, "big") + payload


def link_check(app, ack_idle, timer):
    """Main-loop check that calls the link-drop routine. Returns 'drop' or 'keep'."""
    e = Emu(app)
    e.wr(CONN_FLAGS, [0x02]); e.wr(ACK_IDLE, [ack_idle]); e.wr32(ACK_TIMER, timer)
    e.wr32(0x2000F1E0, 1)                                     # time already set: no GETTIME send on this path
    e.run(LINK_CHECK, stops=(DROP_LINK, AFTER_CHECK))
    return {DROP_LINK: "drop", AFTER_CHECK: "keep"}[e.stopped_at]


def send_many(app, count):
    """Send `count` acknowledgement-expecting messages with a host that never acknowledges."""
    e = Emu(app).with_radio()
    e.wr(ACK_IDLE, [1]); e.wr32(ACK_TIMER, 1234)
    results = []
    for i in range(count):
        e.wr(TXBUF, frame(0x1D, bytes([0, 3, 1 + i % 13, 0, 10])))
        results.append(e.run(SEND_RAW, (TXBUF, 0)))
    return dict(results=results, sent=len(e.sent), pending=e.rd(PENDING, 20), ack_idle=e.rd(ACK_IDLE)[0],
                timer=e.rd32(ACK_TIMER), first=e.sent[0] if e.sent else b"")


def parse(app, message, pending=b"", ack_idle=0):
    e = Emu(app).with_radio()
    e.wr(PENDING, pending); e.wr(ACK_IDLE, [ack_idle]); e.wr32(ACK_TIMER, 777)
    e.wr(RXBUF, message)
    ret = e.run(PARSE, (RXBUF, len(message)))
    return dict(ret=ret, sent=e.sent, pending=e.rd(PENDING, 20), ack_idle=e.rd(ACK_IDLE)[0], timer=e.rd32(ACK_TIMER))


def main():
    builds = {"stock": STOCK[:0x3B800]}
    for path in sorted(glob.glob(os.path.join(ROOT, "firmware", "build1", "liveview_*.bin"))):
        builds[os.path.basename(path)[9:-4]] = open(path, "rb").read()
    expect_patched = {"stock": False, "marker": False, "1a": True, "1b": True}
    expect_version = {"stock": b"1.0.A.0.16", "marker": b"1.0.C.0.00", "1a": b"1.0.C.0.01", "1b": b"1.0.C.0.02"}
    ok_all = True

    def check(name, ok, detail=""):
        nonlocal ok_all
        ok_all &= bool(ok)
        print(f"  {'PASS' if ok else 'FAIL'} {name}{'  ' + detail if detail else ''}")

    for name, app in builds.items():
        patched = expect_patched[name]
        print(f"[{name}]")
        # link-drop check in the main loop
        late = link_check(app, ack_idle=0, timer=5000)
        check("3 s after an unanswered message: " + ("link is kept" if patched else "link is dropped (stock behaviour)"),
              late == ("keep" if patched else "drop"), f"-> {late}")
        check("before the 3 s are up: link is kept", link_check(app, 0, 100) == "keep")
        check("after a proper answer: link is kept", link_check(app, 1, 5000) == "keep")

        # sending with a host that never acknowledges
        s = send_many(app, 25)
        if patched:
            check("25 unacknowledged messages are all sent", s["sent"] == 25 and set(s["results"]) == {0},
                  f"-> {s['sent']} sent")
            check("pending table stays empty, timer and flag untouched",
                  s["pending"] == bytes(20) and s["ack_idle"] == 1 and s["timer"] == 1234)
        else:
            check("stock stops sending after 20 unacknowledged messages", s["sent"] == 20
                  and s["results"][20:] == [0xFFFFFFFD] * 5, f"-> {s['sent']} sent")
            check("stock arms the timer on the first send", s["ack_idle"] == 0 and s["timer"] == 0 and s["pending"][0] == 0x1D)
        check("message bytes on the wire are unchanged", s["first"] == frame(0x1D, bytes([0, 3, 1, 0, 10])))

        # incoming messages
        p = parse(app, frame(44, bytes([0x1D])))
        check("an acknowledgement nobody is waiting for is ignored", p["ret"] == 0xFFFFFFFF and p["pending"] == bytes(20)
              and not p["sent"])
        p = parse(app, frame(44, bytes([0x1D])), pending=bytes([0x07, 0x1D]))
        check("an acknowledgement still clears a waiting entry", p["pending"][:2] == bytes([0x07, 0]) and p["timer"] == 0)
        p = parse(app, frame(10))
        check("any other host message marks the link as answered", p["ack_idle"] == 1)
        p = parse(app, frame(68, b"\x00"))
        body = p["sent"][0] if p["sent"] else b""
        check("version query answer", len(p["sent"]) == 1 and body[:1] == b"\x45" and body.endswith(expect_version[name])
              and len(body) == 6 + 29, f"-> {body[6:].decode('latin-1')}")
    print("\nALL CHECKS PASSED" if ok_all else "\nSOME CHECKS FAILED")
    sys.exit(0 if ok_all else 1)


if __name__ == "__main__":
    try:
        main()
    except UcError as e:
        sys.exit(f"emulator error: {e}")

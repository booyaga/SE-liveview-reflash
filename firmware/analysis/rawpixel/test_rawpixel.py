"""Emulator test for the DRAWRAW patch (host message 0x60). Touches no hardware, no COM port, no USB.

  python test_rawpixel.py          run every check, exit status 0 only if all pass
  python test_rawpixel.py -v       also print the display commands of each scenario

What is emulated (Unicorn, Cortex-M3): complete passes of the firmware's main loop, from its head 0x0800507A
round to the head again, on a watch that is connected and idle. That covers the receive state machine, the
parser call site, the picture-mode filter, the dispatch, the message handlers, the PNG decoder, the blit, the
three display driver layers, the send routines and tick() with its screen on/off handling: all stock machine
code, plus the patch. The host's bytes enter through the firmware's RFCOMM read call and leave through its
RFCOMM write call.

What is replaced by Python (hardware, Bluetooth controller and kernel only; see STUBS): the millisecond clock
and delay, the RFCOMM read/write primitives and three other calls into the Bluetooth stack, the button/touch
poll and one register write to the key chip (I2C), the battery ADC, the USB-power pin, the RTC alarm queue and
the STOP-mode entry. SPI1 and GPIOA/B/C are plain memory with write hooks; SPI1 always reports "transmit
register empty, not busy" and the RTC "last write finished".

Not emulated: start-up (RAM is set up as the start-up code leaves it: .bss zero, .data from the unpacked
init image, the two display driver layers installed as main() does at 0x08004F5A..0x08004F70), the Bluetooth
stack, interrupts, the other kernel tasks, and the panel itself (a model that follows the commands the
firmware's own driver uses: 0x0A window, 0x05 direction, 0x0C RAM write).
"""
import glob
import os
import struct
import sys

from unicorn import Uc, UcError, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE, UC_HOOK_MEM_WRITE
from unicorn.arm_const import (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_R4,
                               UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7, UC_ARM_REG_R8, UC_ARM_REG_R9,
                               UC_ARM_REG_R10, UC_ARM_REG_R11, UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC)

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "firmware", "analysis", "png"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import patches                      # noqa: E402  (this folder)
import lv_png                       # noqa: E402  (firmware/analysis/png: PNG encoder for message 19)
import build1                       # noqa: E402  (tools: the build-1 patch list; imported, not run)

STOCK = open(sorted(glob.glob(os.path.join(ROOT, "firmware", "stock", "firmware_*_a.bin")))[-1], "rb").read()
BOOT = open(sorted(glob.glob(os.path.join(ROOT, "firmware", "stock", "boot_*_a.bin")))[-1], "rb").read()
DATA_INIT = open(os.path.join(ROOT, "firmware", "analysis", "hardware", "data_init.bin"), "rb").read()
APP_LEN = 0x3B800                   # 0x08003000..0x0803E7FF
VERBOSE = "-v" in sys.argv

# ---- firmware addresses (stock 1.0.A.0.16) -------------------------------------------------------------------
LOOP_HEAD, PARSE_CALL, PARSE_RET, PARSER = 0x0800507A, 0x0800591C, 0x08005920, 0x08024340
RET = 0x0FFF0000
MAIN_SP = 0x2000D3F0 - 0x178        # main task: stack top 0x2000D3F0 (0x080041A4), frame 10 registers + 0x150
STACK_LO, STACK_HI = 0x2000CB5C, 0x2000D3F4     # main task stack (0x0800419A, 0x226 words)
RXBUF, RX_LEN, TXBUF = 0x200007D4, 0x2000F138, 0x20008D24
HOST_SCREEN, SCREEN_MODE, DISP, DISP_PREV = 0x2000F250, 0x2000FFA8, 0x2000FFA4, 0x2000FFA5
LINK, BTFLAGS, CHAN, CONN_INITED, TIME_VALID, ACK_IDLE, PENDING = (0x2000F254, 0x2000F253, 0x2000FF7C, 0x2000F251,
                                                                 0x2000F1E0, 0x2000F25F, 0x2000EFE4)
LAST_ACTIVITY, DRIVER_PTR = 0x2000F154, 0x2000FE28
SPI1_CR1, SPI1_SR, SPI1_DR = 0x40013000, 0x40013008, 0x4001300C
GPIOA, GPIOB, GPIOC = 0x40010800, 0x40010C00, 0x40011000
RTC_CRL = 0x40002804

# function -> (address, what the Python replacement does). Hardware, Bluetooth controller and kernel only.
STUBS = {
    "os_delay":      0x080342F8,    # kernel delay: advances the emulated clock
    "now_ms":        0x08034370,    # millisecond clock
    "chan_read":     0x08028F78,    # RFCOMM read: hands over the bytes the test host has sent
    "chan_write":    0x08029068,    # RFCOMM write: records what the watch sends
    "bt_ready":      0x0801C93E,    # Bluetooth stack query made on every connected pass (0x0800561C): "ready"
    "exit_sniff":    0x08026B14,    # Bluetooth power mode
    "power_mgmt":    0x08026BE0,    # sniff / transport sleep / STOP mode entry
    "buttons_poll":  0x0802BBA8,    # I2C key and touch chip: no key
    "keychip_write": 0x080342D0,    # I2C write of the key chip's register block (used by host message 0xFF)
    "vbat_mv":       0x08034088,    # battery ADC: 4000 mV
    "usb_power":     0x08033FE4,    # PC6: external power present (tick then never tries to sleep)
    "rtc_alarm_add": 0x08028AC0,    # RTC alarm queue
    # must never be reached in any scenario; recorded and asserted on
    "drop_link":     0x0800483C,
    "reboot":        0x08004830,
    "power_off":     0x08026898,
}


def frame(msg_id, payload=b""):
    return bytes([msg_id, 4]) + len(payload).to_bytes(4, "big") + bytes(payload)


def drawraw(x, y, w, h, pixels):
    """pixels: list of 16-bit RGB565 values, row by row."""
    return frame(0x60, bytes([x, y, w, h]) + b"".join(p.to_bytes(2, "big") for p in pixels))


def test_pixels(w, h, seed):
    """Distinct, position-dependent RGB565 values, so that a shifted or transposed rectangle cannot pass."""
    return [((seed * 2654435761 + (yy * w + xx) * 40503 + xx * 97 + yy * 389) >> 3) & 0xFFFF
            for yy in range(h) for xx in range(w)]


class Panel:
    """Follows SPI1 and the two control pins as the firmware's OLED driver uses them (PA4 chip select, active
    low; PC10 low = command byte; SPI1 CR1 bit 11 = 16-bit frames) and keeps what is written to display RAM."""

    def __init__(self):
        self.cs_high, self.dc_high, self.wide = True, True, False
        self.cmd, self.params = None, []
        self.window, self.direction = None, None
        self.commands = []          # [cmd, [parameter bytes]] in order
        self.ops = []               # one per RAM write: dict(window, direction, pixels)
        self.ram = {}               # (x, y) -> RGB565
        self.errors = []
        self.vcc = None             # PB0, the 12 V panel supply

    def write_dr(self, value):
        if self.cs_high:
            self.errors.append(f"SPI write {value:#x} with chip select high")
        if self.wide:
            if self.cmd != 0x0C or not self.dc_high:
                self.errors.append(f"16-bit frame {value:#06x} outside a RAM write")
                return
            op = self.ops[-1]
            x0, x1, y0, y1 = op["window"]
            n, w, h = len(op["pixels"]), x1 - x0 + 1, y1 - y0 + 1
            op["pixels"].append(value)
            if n >= w * h:
                self.errors.append("more pixels than the window holds")
            elif op["direction"] != 0:
                self.errors.append(f"direction byte {op['direction']} not modelled")
            else:
                self.ram[(x0 + n % w, y0 + n // w)] = value
        elif not self.dc_high:
            self.cmd, self.params = value & 0xFF, []
            self.commands.append([self.cmd, self.params])
            if self.cmd == 0x0C:
                if self.window is None:
                    self.errors.append("RAM write before any window was set")
                self.ops.append(dict(window=self.window, direction=self.direction, pixels=[]))
        else:
            self.params.append(value & 0xFF)
            p = self.params
            if self.cmd == 0x0A and len(p) == 8:
                self.window = (p[0] << 4 | p[1], p[2] << 4 | p[3], p[4] << 4 | p[5], p[6] << 4 | p[7])
                x0, x1, y0, y1 = self.window
                if not (x0 <= x1 <= 127 and y0 <= y1 <= 159):     # display RAM is 128 x 160 (set-window 0x08010BE8)
                    self.errors.append(f"window {self.window} outside the display RAM")
            elif self.cmd == 0x05 and len(p) == 1:
                self.direction = p[0]

    def idle(self):
        return self.cs_high and not self.wide


class Watch:
    """The firmware image `app` in an emulated, connected, idle watch."""

    def __init__(self, app, chunk=10000, disp=0, screen_mode=None, idle_ms=100000, ack_idle=1):
        self.uc = uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        uc.mem_map(0x08000000, 0x40000)
        uc.mem_write(0x08000000, BOOT)
        uc.mem_write(0x08003000, STOCK)                 # per-device pages above the application area
        uc.mem_write(0x08003000, app)
        uc.mem_map(0x20000000, 0x10000)                 # .bss = 0
        uc.mem_write(0x2000F288, DATA_INIT)             # .data as the start-up code unpacks it
        uc.mem_map(0x40000000, 0x30000)
        uc.mem_map(0xE0000000, 0x100000)
        uc.mem_map(RET, 0x1000)
        uc.mem_write(SPI1_SR, struct.pack("<H", 0x0002))    # TXE set, BSY clear
        uc.mem_write(RTC_CRL, struct.pack("<H", 0x0028))    # RTOFF, RSF: RTC never busy

        self.chunk, self.time = chunk, 100000
        self.rx, self.sent, self.calls, self.forbidden = bytearray(), [], [], []
        self.parse_calls, self.parse_returns, self.stack_low = 0, [], MAIN_SP
        self.panel = Panel()
        self._stop_at, self._armed, self.stopped = None, False, False

        for name, addr in STUBS.items():
            uc.mem_write(addr, bytes.fromhex("7047"))   # bx lr
            uc.hook_add(UC_HOOK_CODE, self._stub, name, addr, addr)
        for addr in (LOOP_HEAD, RET):
            uc.hook_add(UC_HOOK_CODE, self._stop, None, addr, addr)
        uc.hook_add(UC_HOOK_CODE, self._parse_call, None, PARSE_CALL, PARSE_CALL)
        uc.hook_add(UC_HOOK_CODE, self._parse_ret, None, PARSE_RET, PARSE_RET)
        uc.hook_add(UC_HOOK_MEM_WRITE, self._io, None, 0x40010800, 0x40013010)
        uc.hook_add(UC_HOOK_MEM_WRITE, self._stack, None, STACK_LO, STACK_HI)

        # what main() does to the display driver stack before its loop (0x08004F5A..0x08004F70)
        self.call(0x0802B6B4)
        self.call(0x0802B744, (0, 0, 0x80, 0x80))
        self.call(0x0802B988)
        self.call(0x0802B9F4, (0,))
        # connected and idle: ACL + RFCOMM up, access mode already set, connection set-up done, time known,
        # nothing waiting for an acknowledgement
        self.wr(LINK, [3]); self.wr(BTFLAGS, [6]); self.wr32(CHAN, 3); self.wr(CONN_INITED, [1])
        self.wr32(TIME_VALID, 1); self.wr(ACK_IDLE, [ack_idle])
        self.wr(DISP, [disp]); self.wr(DISP_PREV, [disp])
        self.wr32(LAST_ACTIVITY, self.time - idle_ms)   # time of the last key press or panel update
        self.panel.vcc = disp != 0                      # PB0 as tick leaves it for that display state
        if screen_mode is not None:
            self.wr(SCREEN_MODE, [screen_mode])
        for r in (UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7, UC_ARM_REG_R8, UC_ARM_REG_R9,
                  UC_ARM_REG_R10, UC_ARM_REG_R11):
            uc.reg_write(r, 0)                          # r6 = 0: receive state "idle"
        uc.reg_write(UC_ARM_REG_SP, MAIN_SP)
        self.passes = 0

    # ---- memory helpers
    def rd(self, addr, n=1):
        return bytes(self.uc.mem_read(addr, n))

    def rd32(self, addr):
        return struct.unpack("<I", self.rd(addr, 4))[0]

    def wr(self, addr, data):
        self.uc.mem_write(addr, bytes(data))

    def wr32(self, addr, value):
        self.wr(addr, struct.pack("<I", value & 0xFFFFFFFF))

    def reg(self, n):
        return self.uc.reg_read(UC_ARM_REG_R0 + n)

    # ---- hooks
    def _stub(self, uc, address, size, name):
        r0, r1, r2 = self.reg(0), self.reg(1), self.reg(2)
        ret = 0
        if name == "os_delay":
            self.time += r0
        elif name == "now_ms":
            self.time += 1
            ret = self.time
        elif name == "chan_read":
            n = min(r2, len(self.rx), self.chunk)
            self.wr(r1, self.rx[:n])
            del self.rx[:n]
            ret = n
        elif name == "chan_write":
            self.sent.append(self.rd(r1, r2))
            ret = r2
        elif name in ("bt_ready", "usb_power"):
            ret = 1
        elif name == "vbat_mv":
            ret = 4000
        elif name in ("drop_link", "reboot", "power_off"):
            self.forbidden.append(name)
        if name not in ("os_delay", "now_ms"):
            self.calls.append(name)
        uc.reg_write(UC_ARM_REG_R0, ret & 0xFFFFFFFF)

    def _stop(self, uc, address, size, user):
        if address == self._stop_at:
            if self._armed:
                self.stopped = True
                uc.emu_stop()
            self._armed = True

    def _parse_call(self, uc, address, size, user):
        self.parse_calls += 1
        self.regs_at_call = self.registers()

    def _count(self, uc, address, size, user):
        self.instructions += 1

    def count_instructions(self, fn):
        """Run fn() and return (its result, number of instructions executed meanwhile)."""
        self.instructions = 0
        h = self.uc.hook_add(UC_HOOK_CODE, self._count)
        try:
            return fn(), self.instructions
        finally:
            self.uc.hook_del(h)

    def _parse_ret(self, uc, address, size, user):
        self.parse_returns.append(self.reg(0))

    def _io(self, uc, access, address, size, value, user):
        p = self.panel
        if address == SPI1_DR:
            p.write_dr(value)
        elif address == SPI1_CR1:
            p.wide = bool(value & 0x0800)
        elif address == GPIOA + 0x10 and value & 0x10:
            p.cs_high = True
        elif address == GPIOA + 0x14 and value & 0x10:
            p.cs_high = False
        elif address == GPIOC + 0x10 and value & 0x400:
            p.dc_high = True
        elif address == GPIOC + 0x14 and value & 0x400:
            p.dc_high = False
        elif address == GPIOB + 0x10 and value & 1:
            p.vcc = True
        elif address == GPIOB + 0x14 and value & 1:
            p.vcc = False

    def _stack(self, uc, access, address, size, value, user):
        if address < self.stack_low:
            self.stack_low = address

    # ---- running
    def _run(self, start, stop_at, armed, limit):
        self._stop_at, self._armed, self.stopped = stop_at, armed, False
        self.uc.emu_start(start | 1, 0, count=limit)
        if not self.stopped:
            raise RuntimeError(f"did not reach {stop_at:#010x} (pc {self.uc.reg_read(UC_ARM_REG_PC):#010x})")

    def call(self, addr, args=()):
        """Call one firmware function on the start-up stack (used for set-up only)."""
        for i, v in enumerate(args):
            self.uc.reg_write(UC_ARM_REG_R0 + i, v & 0xFFFFFFFF)
        sp = self.uc.reg_read(UC_ARM_REG_SP)
        self.uc.reg_write(UC_ARM_REG_SP, 0x20000400)
        self.uc.reg_write(UC_ARM_REG_LR, RET | 1)
        self._run(addr, RET, True, 100000)
        self.uc.reg_write(UC_ARM_REG_SP, sp)
        return self.reg(0)

    def one_pass(self):
        """One pass of the main loop: from 0x0800507A until it is reached again."""
        self._run(LOOP_HEAD, LOOP_HEAD, False, 40_000_000)
        if self.uc.reg_read(UC_ARM_REG_SP) != MAIN_SP:
            raise RuntimeError("stack pointer at the loop head differs from the main frame")
        self.passes += 1

    def state(self):
        return self.uc.reg_read(UC_ARM_REG_R6)

    def settle(self, extra=2, max_passes=200):
        """Run passes until everything the host sent is consumed, then `extra` more."""
        for _ in range(max_passes):
            self.one_pass()
            if not self.rx and self.state() == 0 and self.rd32(RX_LEN) == 0:
                break
        else:
            raise RuntimeError("the message was never consumed")
        for _ in range(extra):
            self.one_pass()

    def host_send(self, data, extra=2):
        """Send bytes from the host and run until they are consumed. Returns what happened meanwhile."""
        n_sent, n_ops, n_cmd, n_ret, n_call, n_pass = (len(self.sent), len(self.panel.ops), len(self.panel.commands),
                                                       len(self.parse_returns), self.parse_calls, self.passes)
        self.stack_low = MAIN_SP
        self.rx += data
        self.settle(extra)
        return dict(sent=self.sent[n_sent:], ops=self.panel.ops[n_ops:], commands=self.panel.commands[n_cmd:],
                    returns=self.parse_returns[n_ret:], parse_calls=self.parse_calls - n_call,
                    passes=self.passes - n_pass, stack_used=MAIN_SP - self.stack_low)

    def run_ms(self, ms):
        """Run main-loop passes with a silent host for `ms` of emulated time."""
        end = self.time + ms
        while self.time < end:
            self.one_pass()

    def ram(self):
        return self.rd(0x20000000, 0x10000)

    def registers(self):
        return [self.uc.reg_read(r) for r in (UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
                                              UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11,
                                              UC_ARM_REG_SP)]


# ---- test plumbing ---------------------------------------------------------------------------------------------
RESULTS = []
QUIET = []                          # when non-empty, check() only collects its verdicts here


def check(name, ok, detail=""):
    if QUIET:
        QUIET.append(bool(ok))
        return bool(ok)
    RESULTS.append(bool(ok))
    print(f"  {'PASS' if ok else 'FAIL'}  {name}{('   ' + detail) if detail else ''}")
    return bool(ok)


def show(res):
    if VERBOSE:
        for cmd, params in res["commands"]:
            print(f"        cmd {cmd:02x} {bytes(params).hex(' ')}")
        for op in res["ops"]:
            print(f"        RAM write window {op['window']} dir {op['direction']} {len(op['pixels'])} pixels")


def picture_mode(w):
    """Put the watch in picture mode with the screen on the way a host does it today: 23 [0], 64 [0x64],
    then acknowledge every status message (7) the watch sent meanwhile: 44 [7] each, then any other message."""
    n = len(w.sent)
    w.host_send(frame(23, b"\x00"))
    w.host_send(frame(64, b"\x64"))
    status = [m for m in w.sent[n:] if m[0] == 7]
    w.host_send(frame(44, b"\x07") * len(status) + frame(10))
    assert w.rd(HOST_SCREEN)[0] == 1 and w.rd(SCREEN_MODE)[0] == 0x64 and w.rd(DISP, 2) == b"\x09\x09"
    assert w.rd(PENDING, 20) == bytes(20) and w.rd(ACK_IDLE)[0] == 1 and w.panel.vcc is True


def drawn_ok(w, res, x, y, wd, h, px, before):
    """True if `res` holds exactly one RAM write: window (x, y, wd, h), direction 0, the pixels `px` in order,
    and the panel model changed nowhere else."""
    if len(res["ops"]) != 1:
        return False
    op = res["ops"][0]
    want = {(x + i % wd, y + i // wd): p for i, p in enumerate(px)}
    changed = {k for k, v in w.panel.ram.items() if before.get(k) != v}
    return (op["window"] == (x, x + wd - 1, y, y + h - 1) and x + wd <= 128 and y + h <= 128 and op["direction"] == 0
            and op["pixels"] == px and all(w.panel.ram.get(k) == v for k, v in want.items()) and changed <= set(want)
            and not w.panel.errors and w.panel.idle())


def expect_draw(title, w, x, y, wd, h, seed):
    px = test_pixels(wd, h, seed)
    before = dict(w.panel.ram)
    res = w.host_send(drawraw(x, y, wd, h, px))
    show(res)
    op = res["ops"][0] if res["ops"] else None
    check(f"{title}: {wd}x{h} at ({x},{y}): the {len(px)} pixels sent are the pixels on SPI1, in order, window exact, "
          "chip select released, SPI1 back to 8-bit", drawn_ok(w, res, x, y, wd, h, px, before),
          f"window {op['window'] if op else None}, {len(op['pixels']) if op else 0} pixels{', ' + str(w.panel.errors[:2]) if w.panel.errors else ''}")
    check(f"{title}: reply 61 [00] sent once, nothing entered in the acknowledgement table; the state machine got -1 "
          "from the call and consumed the message",
          res["sent"] == [frame(0x61, b"\x00")] and w.rd(PENDING, 20) == bytes(20) and res["returns"] == [0xFFFFFFFF]
          and res["parse_calls"] == 1 and w.rd32(RX_LEN) == 0 and w.state() == 0 and not w.forbidden,
          f"sent {[s.hex() for s in res['sent']]}, stack below main's frame {res['stack_used']} bytes")
    return res


def expect_reject(title, w, message):
    ram_before, ops_before, cmds_before = dict(w.panel.ram), len(w.panel.ops), len(w.panel.commands)
    mode_before = w.rd(HOST_SCREEN) + w.rd(SCREEN_MODE) + w.rd(DISP, 2)
    res = w.host_send(message)
    ok = (res["sent"] == [frame(0x61, b"\x01")] and len(w.panel.ops) == ops_before
          and len(w.panel.commands) == cmds_before and w.panel.ram == ram_before and w.panel.idle()
          and res["returns"] == [0xFFFFFFFF] and res["parse_calls"] == 1 and w.rd32(RX_LEN) == 0 and w.state() == 0
          and mode_before == w.rd(HOST_SCREEN) + w.rd(SCREEN_MODE) + w.rd(DISP, 2) and not w.forbidden)
    check(f"{title}: reply 61 [01], no SPI1 write at all, mode unchanged, message consumed", ok,
          f"sent {[s.hex() for s in res['sent']]}")


def rgb565(r, g, b):
    return (r >> 3) << 11 | (g >> 2) << 5 | b >> 3


def small_png(wd=16, h=12):
    """A valid 8-bit palette PNG and the RGB565 pixels the stock blit must produce from it (0x0801B858)."""
    palette = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255), (16, 32, 64), (200, 100, 50)]
    index = bytes((xx + 2 * yy) % len(palette) for yy in range(h) for xx in range(wd))
    png = lv_png.encode_png(wd, h, index, color_type=3, palette=palette)
    return png, [rgb565(*palette[i]) for i in index]


# identifies what the stock firmware does with a message, for the stock-versus-patched comparison
def snapshot(w, res):
    return dict(sent=res["sent"], commands=[[c, list(p)] for c, p in res["commands"]],
                ops=[(o["window"], o["direction"], list(o["pixels"])) for o in res["ops"]], returns=res["returns"],
                calls=res["parse_calls"], ram=w.ram(), regs=w.registers(), time=w.time, stubs=list(w.calls),
                forbidden=list(w.forbidden))


def main():
    patched = patches.apply(STOCK)[:APP_LEN]
    stock = STOCK[:APP_LEN]
    print("stock image:", os.path.basename(sorted(glob.glob(os.path.join(ROOT, "firmware", "stock", "firmware_*_a.bin")))[-1]))

    print("\n[0] the patch")
    try:
        patches.self_check()
        check("rawpixel.s assembles to the bytes in patches.py; every branch target is accounted for", True)
    except AssertionError as e:
        check("rawpixel.s assembles to the bytes in patches.py", False, str(e))
    diff = [i for i in range(APP_LEN) if stock[i] != patched[i]]
    inside = all(any(p["addr"] <= 0x08003000 + i < p["addr"] + len(p["new"]) for p in patches.PATCHES) for i in diff)
    check("patched image differs from stock only inside the two patches", inside, f"{len(diff)} bytes differ")
    check("the routine lies in erased flash, below the per-device pages",
          all(b == 0xFF for b in stock[patches.CODE_AT - 0x08003000:patches.CODE_AT - 0x08003000 + len(patches.CODE)])
          and patches.CODE_AT >= 0x08035B34 and patches.CODE_AT + len(patches.CODE) <= 0x0803E800,
          f"{patches.CODE_AT:#010x}..{patches.CODE_AT + len(patches.CODE) - 1:#010x}")

    print("\n[1] DRAWRAW in picture mode (entered with 23 [0], 64 [0x64]); the host's bytes arrive in 97-byte pieces")
    w = Watch(patched, chunk=97)
    picture_mode(w)
    expect_draw("full-width strip", w, 0, 50, 128, 39, 1)      # 4992 pixels: the largest strip a 10000-byte message holds
    expect_draw("small rectangle at an odd position", w, 33, 71, 7, 5, 2)
    expect_draw("rectangle touching the bottom-right corner", w, 107, 115, 21, 13, 3)
    expect_draw("single pixel at (127,127)", w, 127, 127, 1, 1, 4)
    expect_draw("single pixel at (0,0)", w, 0, 0, 1, 1, 5)
    expect_draw("one column, full height", w, 64, 0, 1, 128, 6)
    expect_draw("largest message (10000 bytes)", w, 9, 3, 45, 111, 7)      # 4995 pixels
    idle = w.count_instructions(lambda: w.settle(extra=7))[1] / 8
    res, n = w.count_instructions(lambda: w.host_send(drawraw(0, 0, 128, 39, test_pixels(128, 39, 12)), extra=0))
    per_pixel = (n - res["passes"] * idle) / 4992
    print(f"        info: a 128x39 strip costs about {n - res['passes'] * idle:.0f} instructions on top of the idle loop, "
          f"{per_pixel:.0f} per pixel (three driver layers per pixel)")

    print("\n[2] rejected input (same watch, still in picture mode)")
    two = test_pixels(2, 1, 9)
    expect_reject("x + w = 129", w, drawraw(100, 0, 29, 1, test_pixels(29, 1, 9)))
    expect_reject("y + h = 129", w, drawraw(0, 100, 1, 29, test_pixels(1, 29, 9)))
    expect_reject("x = 128", w, drawraw(128, 0, 1, 1, [0xFFFF]))
    expect_reject("x = 255, w = 2 (sum does not fit a byte)", w, drawraw(255, 0, 2, 1, two))
    expect_reject("y = 255, h = 2", w, drawraw(0, 255, 1, 2, two))
    expect_reject("w = 0", w, frame(0x60, bytes([10, 10, 0, 5])))
    expect_reject("h = 0", w, frame(0x60, bytes([10, 10, 5, 0])))
    expect_reject("w = 0 with pixel data", w, frame(0x60, bytes([10, 10, 0, 5]) + bytes(20)))
    expect_reject("one pixel missing", w, frame(0x60, bytes([10, 10, 4, 4]) + bytes(30)))
    expect_reject("one byte missing", w, frame(0x60, bytes([10, 10, 4, 4]) + bytes(31)))
    expect_reject("one pixel too many", w, frame(0x60, bytes([10, 10, 4, 4]) + bytes(34)))
    expect_reject("129 x 128 claimed, header only", w, frame(0x60, bytes([0, 0, 129, 128])))
    expect_reject("255 x 255 claimed with 9990 bytes of data", w, frame(0x60, bytes([0, 0, 255, 255]) + bytes(9990)))
    expect_reject("3-byte payload", w, frame(0x60, bytes([1, 2, 3])))
    expect_reject("empty payload", w, frame(0x60))
    expect_draw("valid draw after the rejects", w, 120, 0, 8, 8, 8)

    print("\n[3] DRAWRAW as the first and only message of a connection (watch not in picture mode)")
    px = test_pixels(40, 30, 11)
    msg = drawraw(44, 49, 40, 30, px)
    starts = [("screen off, idle for 100 s, screen mode as after start-up (0x65)", dict(disp=0)),
              ("screen off, idle for 100 s, screen mode 0x61 (what the watch reported after an earlier picture session)",
               dict(disp=0, screen_mode=0x61)),
              ("clock showing, last key press just now", dict(disp=2, idle_ms=0))]
    # RAM that may differ between "stock given 23 [0], 64 [0x64]" and "patched given one DRAWRAW", and why
    explained = [(0x2000EFE4, 0x2000EFF8, "acknowledgement table (stock sent more status messages)"),
                 (0x2000F25C, 0x2000F260, "0x2000F25F, nothing-outstanding flag"),
                 (0x2000EFB0, 0x2000EFD0, "status LED blink phase and timer (0x0801D9AC), time-driven"),
                 (0x2000F17C, 0x2000F180, "battery poll timer (0x0801D778)"),
                 (0x2000F110, 0x2000F11C, "memcpy's record of its last arguments (0x08035488)"),
                 (0x2000FDC4, 0x2000FDE0, "clip layer: last window, pixel counter, position (0x0802B87C)"),
                 (0x2000F120, 0x2000F128, "idle time, sleep hold-off"), (0x2000F140, 0x2000F158, "timers"),
                 (0x2000F170, 0x2000F174, "tick time stamp")]
    skip = [(RXBUF, RXBUF + 10000, "receive buffer"), (TXBUF, TXBUF + 0x80, "transmit buffer"),
            (STACK_LO, STACK_HI, "main stack"), (0x20000000, 0x20000400, "start-up stack"),
            (0x20003AB0, 0x20003AB0 + 0x4C98, "PNG decode buffer")]
    for title, kw in starts:
        print(f"  start: {title}")
        w = Watch(patched, chunk=97, **kw)
        w.settle(extra=3)
        was_on = kw["disp"] != 0
        check("  (set-up) before the message: " + ("clock on, panel supply on" if was_on else "screen off"),
              w.rd(DISP, 2) == bytes([kw["disp"]] * 2) and w.rd(HOST_SCREEN)[0] == 0)
        before = dict(w.panel.ram)
        res = w.host_send(msg, extra=3)
        show(res)
        cmds = [[c, list(p)] for c, p in res["commands"]]
        ids = [c for c, _ in cmds]
        check("  one deferral: the parser call site ran twice for the one message; the state machine saw one return (-1) "
              "and consumed the message", res["parse_calls"] == 2 and res["returns"] == [0xFFFFFFFF]
              and w.rd32(RX_LEN) == 0 and w.state() == 0, f"{res['passes']} loop passes in all")
        last = dict(res, ops=res["ops"][-1:])
        if was_on:
            order_ok = len(res["ops"]) == 1 and 0x01 not in ids
            what = "panel was on: no power-up, no clear; the rectangle is the only RAM write and holds the pixels sent"
        else:
            # stock power-up 0x080100FA: command 01 ... clear of the whole 128x160 RAM ... display on (02 01)
            clear = res["ops"][0] if res["ops"] else dict(window=None, pixels=[1])
            order_ok = (len(res["ops"]) == 2 and ids[0] == 0x01 and clear["window"] == (0, 127, 0, 159)
                        and len(clear["pixels"]) == 128 * 160 and set(clear["pixels"]) == {0}
                        and [0x02, [0x01]] in cmds and cmds.index([0x02, [0x01]]) < len(ids) - 1 - ids[::-1].index(0x0C))
            what = ("the stock power-up ran first (controller reset, all of display RAM cleared, display on), then the "
                    "rectangle with the pixels sent")
            before = {(xx, yy): 0 for xx in range(128) for yy in range(160)}
        check(f"  {what}", order_ok and drawn_ok(w, last, 44, 49, 40, 30, px, before),
              "display commands: " + " ".join(f"{c:02x}" for c in ids))
        check("  end state: panel supply (PB0) on, picture mode 1, screen mode 0x64, display state 9 = host screen, on, "
              "not dimmed; link not dropped", w.panel.vcc is True and w.rd(HOST_SCREEN)[0] == 1
              and w.rd(SCREEN_MODE)[0] == 0x64 and w.rd(DISP, 2) == b"\x09\x09" and not w.forbidden)
        want_sent = ([] if was_on else [frame(7, b"\x01")]) + [frame(0x61, b"\x00")]
        check("  the watch sent " + ("only the reply 61 [00]" if was_on else
              "7 [01] (stock 'screen on' status, expects an acknowledgement) and then the reply 61 [00]"),
              res["sent"] == want_sent, f"sent {[x.hex() for x in res['sent']]}")
        w.run_ms(1500)
        check("  1.5 s later: still on at full brightness, nothing further drawn or sent",
              w.rd(DISP, 2) == b"\x09\x09" and w.rd(SCREEN_MODE)[0] == 0x64 and w.panel.vcc is True
              and len(w.sent) == len(want_sent) and w.panel.ops[-1] is res["ops"][-1] and not w.forbidden)
        # the same start on stock firmware, given the two stock messages
        st = Watch(stock, chunk=97, **kw)
        st.settle(extra=3)
        n_cmd = len(st.panel.commands)
        st.host_send(frame(23, b"\x00"), extra=3)
        st.host_send(frame(64, b"\x64"), extra=3)
        st.run_ms(1500)
        mode = [n for n, a in (("0x2000F250", HOST_SCREEN), ("0x2000FFA8", SCREEN_MODE), ("0x2000FFA4", DISP),
                               ("0x2000FFA5", DISP_PREV)) if st.rd(a) != w.rd(a)]
        a, b = st.ram(), w.ram()
        differ = [0x20000000 + i for i in range(0x10000) if a[i] != b[i]
                  and not any(lo <= 0x20000000 + i < hi for lo, hi, _ in skip)]
        reasons = sorted({why for x in differ for lo, hi, why in explained if lo <= x < hi})
        unexplained = sorted({x & ~3 for x in differ if not any(lo <= x < hi for lo, hi, _ in explained)})
        check("  same end state as STOCK firmware given 23 [0] then 64 [0x64] from the same start: picture mode, screen "
              "mode, display state and panel supply equal; every other RAM difference outside buffers and stacks is "
              "accounted for", not mode and st.panel.vcc is w.panel.vcc and not unexplained and not st.forbidden,
              f"mode variables differing: {mode or 'none'}; unexplained: {[hex(x) for x in unexplained] or 'none'}")
        print("        RAM that differs: " + "; ".join(reasons))
        if not was_on:
            st_ids = [c for c, _ in st.panel.commands[n_cmd:]]
            print("        note, stock path from this start: display state "
                  + ("0 -> 9 -> 8 -> 9, power-up ran" if 0x01 in st_ids else
                     "0 -> 8 -> 9: the panel supply is switched on but the power-up routine 0x080100FA never runs")
                  + f"; stock sent {[x.hex()[12:] for x in st.sent if x[0] == 7]} as status")

    print("  the deferral, pass by pass (screen off at the start, message delivered in one piece)")
    w = Watch(patched)
    w.settle(extra=3)
    n_ops = len(w.panel.ops)
    w.rx += msg
    while w.parse_calls == 0:
        w.one_pass()
    check("  pass with the first parser call: ends at the loop head with r4-r11 and sp exactly as they were at the call, "
          "receive state still 2, the message still complete in the buffer, 0x08005920 not reached, nothing drawn, "
          "nothing sent; picture mode and screen mode 0x64 are set, the display state is still 0",
          w.registers() == w.regs_at_call and w.state() == 2 and w.rd32(RX_LEN) == len(msg)
          and w.rd(RXBUF, len(msg)) == msg and not w.parse_returns and not w.sent and len(w.panel.ops) == n_ops
          and w.rd(HOST_SCREEN)[0] == 1 and w.rd(SCREEN_MODE)[0] == 0x64 and w.rd(DISP, 2) == b"\x00\x00")
    w.one_pass()
    check("  next pass: tick switches the panel on, the call site runs again, the rectangle is drawn, 61 [00] is sent, "
          "the message is consumed", w.parse_calls == 2 and w.parse_returns == [0xFFFFFFFF] and w.state() == 0
          and w.rd32(RX_LEN) == 0 and w.rd(DISP, 2) == b"\x09\x09" and w.panel.vcc is True
          and w.sent == [frame(7, b"\x01"), frame(0x61, b"\x00")] and w.panel.ops[-1]["pixels"] == px)

    # A link drop between the two passes: the link-down path (0x08005550..0x08005566) zeroes rx_len and the
    # picture-mode flag and does not touch the receive state; the call site next runs after the reconnection.
    w = Watch(patched)
    w.settle(extra=3)
    n_ops, n_cmd = len(w.panel.ops), len(w.panel.commands)
    w.wr(RXBUF, msg)
    w.uc.reg_write(UC_ARM_REG_R6, 2)
    w.one_pass()
    check("  a DRAWRAW left in the buffer by a link drop during the deferral (receive state 2, rx_len 0, picture-mode "
          "flag 0): the call site runs once, nothing is drawn, nothing is sent, the mode is not touched, the state "
          "returns to 0", w.parse_calls == 1 and w.parse_returns == [0xFFFFFFFF] and w.state() == 0 and not w.sent
          and len(w.panel.ops) == n_ops and len(w.panel.commands) == n_cmd and w.rd(HOST_SCREEN)[0] == 0
          and w.rd(SCREEN_MODE)[0] == 0x65 and w.rd32(RX_LEN) == 0)

    print("  a whole 128x128 picture as four DRAWRAW messages sent in one burst to a dark watch")
    w = Watch(patched, chunk=97)
    w.settle(extra=3)
    image = test_pixels(128, 128, 13)
    strips = [(y0, min(39, 128 - y0)) for y0 in range(0, 128, 39)]
    res = w.host_send(b"".join(drawraw(0, y0, 128, hh, image[y0 * 128:(y0 + hh) * 128]) for y0, hh in strips))
    check("  all four are drawn after the power-up, each answered with 61 [00]; the 128x128 panel area holds the picture",
          res["sent"] == [frame(7, b"\x01")] + [frame(0x61, b"\x00")] * 4 and res["returns"] == [0xFFFFFFFF] * 4
          and res["parse_calls"] == 5 and [o["window"] for o in res["ops"][1:]] == [(0, 127, y0, y0 + hh - 1) for y0, hh in strips]
          and all(w.panel.ram[(i % 128, i // 128)] == p for i, p in enumerate(image)) and not w.panel.errors
          and w.panel.idle() and not w.forbidden, f"{len(res['ops']) - 1} strips, {res['passes']} loop passes")

    w = Watch(patched, chunk=97, disp=2, idle_ms=0)
    w.settle(extra=3)
    expect_reject("  bad rectangle while not in picture mode", w, drawraw(120, 120, 9, 9, test_pixels(9, 9, 1)))
    check("  ... and the watch is still not in picture mode", w.rd(HOST_SCREEN)[0] == 0 and w.rd(DISP)[0] & 8 == 0)
    w = Watch(patched, chunk=97, disp=2, idle_ms=0, ack_idle=0)
    w.settle(extra=3)
    w.host_send(msg)
    check("  DRAWRAW counts as a host message for the link watchdog, like any stock message: the nothing-outstanding "
          "flag 0x2000F25F goes from 0 (as left by a new connection) to 1", w.rd(ACK_IDLE)[0] == 1)

    print("\n[4] existing messages on the patched image")
    png, png_pixels = small_png()
    w = Watch(patched, chunk=97)
    picture_mode(w)
    before = dict(w.panel.ram)
    res = w.host_send(frame(19, bytes([40, 30, 1]) + png))
    show(res)
    check("DISPLAYBITMAP (19) with a 16x12 8-bit palette PNG at (40,30): acknowledged with 20 [00], decoded and drawn; "
          "the pixels on SPI1 are the palette colours as RGB565", res["sent"] == [frame(20, b"\x00")]
          and res["returns"] == [19] and drawn_ok(w, res, 40, 30, 16, 12, png_pixels, before),
          f"window {res['ops'][0]['window'] if res['ops'] else None}, stack below main's frame {res['stack_used']} bytes")
    png_stack = res["stack_used"]
    res = w.host_send(drawraw(40, 30, 16, 12, png_pixels))
    check("DRAWRAW with the same 192 pixels produces the same window and the same pixel stream, using less stack",
          drawn_ok(w, res, 40, 30, 16, 12, png_pixels, dict(w.panel.ram)) and res["stack_used"] < png_stack,
          f"stack below main's frame {res['stack_used']} bytes against {png_stack} for the PNG path")
    res = w.host_send(frame(21))
    check("CLEARDISPLAY (21): acknowledged with 22 [00], 128x128 cleared", res["sent"] == [frame(22, b"\x00")]
          and len(res["ops"]) == 1 and res["ops"][0]["window"] == (0, 127, 0, 127) and len(res["ops"][0]["pixels"]) == 16384)

    print("\n[5] unknown ids are still rejected (patched image, with the stock image run alongside)")
    for where, kw, setup in (("in picture mode", dict(), picture_mode),
                             ("outside picture mode, clock showing", dict(disp=2, idle_ms=0), lambda x: x.settle(extra=1))):
        wp, ws = Watch(patched, chunk=97, **kw), Watch(stock, chunk=97, **kw)
        setup(wp); setup(ws)
        for mid, payload in ((0x70, b"abc"), (0x08, b""), (0x61, b"\x00"), (0x5F, bytes(40))):
            mode = wp.rd(HOST_SCREEN) + wp.rd(SCREEN_MODE) + wp.rd(DISP, 2)
            res, ref = wp.host_send(frame(mid, payload)), ws.host_send(frame(mid, payload))
            quiet = not res["ops"] and not res["commands"]
            check(f"id {mid:#04x} {where}: the parser call returns -1, nothing is sent, the message is consumed, the mode "
                  "is unchanged; display traffic and all RAM equal to stock's"
                  + ("" if quiet else " (the stock status-bar refresh fell into this interval on both)"),
                  res["returns"] == [0xFFFFFFFF] and res["parse_calls"] == 1 and not res["sent"] and wp.rd32(RX_LEN) == 0
                  and wp.state() == 0 and mode == wp.rd(HOST_SCREEN) + wp.rd(SCREEN_MODE) + wp.rd(DISP, 2)
                  and snapshot(wp, res) == snapshot(ws, ref) and (quiet or where != "in picture mode"))

    print("\n[6] stock and patched image side by side, same host script, compared after every message")
    script = stock_script(png)
    ws, wp = Watch(stock, chunk=97), Watch(patched, chunk=97)
    ws.settle(extra=3); wp.settle(extra=3)
    bad, n_sent, n_draw, n_host, ids = [], 0, 0, 0, set()
    for title, data in script:
        while data:
            ra, rb = ws.host_send(data), wp.host_send(data)
            a, b = snapshot(ws, ra), snapshot(wp, rb)
            n_sent += len(a["sent"]); n_draw += len(a["ops"]); n_host += 1
            ids |= {r for r in a["returns"] if r != 0xFFFFFFFF}
            fields = [k for k in a if a[k] != b[k]]
            if fields:
                bad.append(f"{title}: {fields}")
            # the host acknowledges what the watch sent with an acknowledgement expected, then sends message 10
            acks = b"".join(frame(44, m[:1]) for m in ra["sent"] if m[0] in (2, 7, 27, 29, 35, 38))
            data = acks + frame(10) if acks else b""
    accepted = {1, 3, 5, 7, 10, 12, 13, 15, 19, 21, 23, 26, 28, 30, 33, 36, 39, 40, 42, 64, 66, 68, 255}
    # 26 is left out: its handler faults in this emulator on the unpatched stock image too (memcpy at 0x08034A2E
    # to an unmapped address; the start-up code the test skips presumably sets up the destination)
    check(f"{n_host} host transmissions; every id the stock parser accepts except 26, acknowledgements, and the "
          "unknown ids 8, 0x61, 0x70: identical bytes sent by the watch, identical display commands and pixels, "
          "identical parser results, identical calls into the stubbed hardware, identical r4-r11/sp at the loop head "
          "and identical RAM (all 64 kB, stacks included) after each one",
          not bad and not ws.forbidden and not wp.forbidden and ids == accepted - {26},
          "; ".join(bad[:3]) if bad else f"watch sent {n_sent} messages, {n_draw} display RAM writes compared"
          + (f"; ids not seen: {sorted(accepted - {26} - ids)}" if ids != accepted - {26} else "")
          + (f"; forbidden calls {ws.forbidden}" if ws.forbidden else ""))

    print("\n[7] the link watchdog and a host that sends little else than DRAWRAW (dark watch at the start)")
    onea = patches.apply(build1.build(STOCK, [build1.A1, build1.A5]) + STOCK[APP_LEN:])[:APP_LEN]
    px2 = test_pixels(128, 39, 21)
    for name, image, host_acks, expect_drop in (
            ("stock + DRAWRAW, host never acknowledges", patched, False, True),
            ("stock + DRAWRAW, host answers the one status message with 44 [7] and goes on sending DRAWRAW", patched, True, False),
            ("build 1a (patches A1, A5) + DRAWRAW, host never acknowledges", onea, False, False)):
        w = Watch(image, chunk=97)
        w.settle(extra=3)
        res = w.host_send(msg)
        first = res["sent"] == [frame(7, b"\x01"), frame(0x61, b"\x00")]
        if host_acks:
            w.host_send(frame(44, b"\x07"))
            w.host_send(drawraw(0, 0, 128, 39, px2))
        w.run_ms(4000)
        dropped = "drop_link" in w.forbidden
        if expect_drop:
            check(f"{name}: the picture is drawn, then the unanswered 7 [01] makes the stock 3 s watchdog drop the link "
                  "(stock rule; this patch does not change it)", first and dropped)
        else:
            before = dict(w.panel.ram)
            res = w.host_send(drawraw(0, 40, 128, 39, px2))
            check(f"{name}: the picture is drawn, the link is kept over 4 silent seconds, and a further DRAWRAW is "
                  "drawn and answered", first and not dropped and not w.forbidden
                  and res["sent"] == [frame(0x61, b"\x00")] and drawn_ok(w, res, 0, 40, 128, 39, px2, before))

    print("\n[8] the test itself: deliberately broken variants of the routine must fail it")
    mutants = [("pixel bytes swapped (orr.w r0, r0, r1, lsl #8)", 0x08035C14, "41ea0020", "40ea0120"),
               ("x limit 129 instead of 128", 0x08035B8C, "8029", "8129"),
               ("y limit 129 instead of 128", 0x08035B94, "8029", "8129"),
               ("length check removed", 0x08035BA2, "42d1", "00bf"),
               ("direction argument not cleared", 0x08035BEC, "0090", "00bf"),
               ("result byte not set to 0 after drawing", 0x08035C28, "0026", "00bf"),
               ("no deferral: draws at once when not in picture mode", 0x08035BE2, "bde8f840cff748ba", "00bf00bf00bf00bf")]
    for title, addr, old, new in mutants:
        o = addr - 0x08003000
        assert patched[o:o + len(old) // 2] == bytes.fromhex(old), title
        broken = patched[:o] + bytes.fromhex(new) + patched[o + len(new) // 2:]
        QUIET.append(True)
        try:
            quick(broken)
            verdicts = QUIET[1:]
        except (RuntimeError, UcError):
            verdicts = [False]
        del QUIET[:]
        check(f"{title}: detected", not all(verdicts), f"{verdicts.count(False)} of {len(verdicts)} quick checks fail")
    QUIET.append(True)
    quick(patched)
    verdicts = QUIET[1:]
    del QUIET[:]
    check("the unmodified routine passes the same quick checks", all(verdicts), f"{len(verdicts)} checks")
    return 0


def quick(image):
    """A short version of sections 1 to 3, run against deliberately broken routines in section 8."""
    w = Watch(image, chunk=97)
    picture_mode(w)
    expect_draw("strip", w, 0, 50, 128, 39, 1)
    expect_draw("corner", w, 107, 115, 21, 13, 3)
    expect_reject("x + w = 129", w, drawraw(100, 0, 29, 1, test_pixels(29, 1, 9)))
    expect_reject("y + h = 129", w, drawraw(0, 100, 1, 29, test_pixels(1, 29, 9)))
    expect_reject("one pixel too many", w, frame(0x60, bytes([10, 10, 4, 4]) + bytes(34)))
    w = Watch(image, chunk=97)
    w.wr32(MAIN_SP, 0x5A5A5A5A)                 # what the stack slot of the direction argument might hold
    w.settle(extra=3)
    px = test_pixels(40, 30, 11)
    res = w.host_send(drawraw(44, 49, 40, 30, px), extra=3)
    check("first message on a dark watch", res["sent"] == [frame(7, b"\x01"), frame(0x61, b"\x00")]
          and res["parse_calls"] == 2 and len(res["ops"]) == 2 and res["ops"][-1]["pixels"] == px
          and res["ops"][-1]["direction"] == 0 and all(w.panel.ram[(44 + i % 40, 49 + i // 40)] == p for i, p in enumerate(px)))


def stock_script(png):
    """Host messages for the side-by-side run: (title, bytes)."""
    def s16(*values):
        return b"".join(struct.pack(">H", v) for v in values)

    def text(t):
        return struct.pack(">H", len(t)) + t

    rgb_png = lv_png.encode_png(10, 6, bytes(v for yy in range(6) for xx in range(10) for v in (xx * 20, yy * 40, 128)), 2)
    panel = bytes([0]) + s16(0, 0, 0) + bytes([80, 0]) + text(b"") + text(b"Header") + text(b"Footer") + bytes([0]) + png
    return [
        ("1 GETCAPS", frame(1, bytes([9]) + b"0.0.3")),
        ("44 [2] then 10", frame(44, b"\x02") + frame(10)),
        ("68 version", frame(68)),
        ("7 [5]", frame(7, b"\x05")),
        ("36 settings", frame(36, bytes([2, 12, 0, 0, 0]))),
        ("39 time", frame(39, struct.pack(">IB", 1766700000, 0))),
        ("40 LED", frame(40, s16(0x07E0, 100, 200))),
        ("42 vibrate", frame(42, s16(0, 50))),
        ("5 panel", frame(5, panel)),
        ("3 text", frame(3, bytes([0]) + b"hello")),
        ("13", frame(13, bytes([0, 0, 0]))),
        ("15", frame(15, bytes([0, 1, 0, 0, 0, 5, 0, 0]))),
        ("255", frame(255)),
        ("30 navigation reply", frame(30, b"\x00")),
        ("12", frame(12, panel)),
        ("28", frame(28, bytes(20))),
        ("33 status bar", frame(33, panel)),
        ("66 get screen mode", frame(66)),
        ("23 [0]", frame(23, b"\x00")),
        ("64 [0x64]", frame(64, b"\x64")),
        ("44 [7] x3 then 10", frame(44, b"\x07") * 3 + frame(10)),
        ("66 get screen mode", frame(66)),
        ("19 palette PNG", frame(19, bytes([40, 30, 1]) + png)),
        ("19 RGB PNG", frame(19, bytes([100, 100, 1]) + rgb_png)),
        ("19 with flag 0", frame(19, bytes([0, 0, 0]) + png)),
        ("21 clear", frame(21)),
        ("5 panel in picture mode", frame(5, panel)),
        ("64 [0x62] dim", frame(64, b"\x62")),
        ("64 [0x60] off", frame(64, b"\x60")),
        ("64 [0x64] on", frame(64, b"\x64")),
        ("8", frame(8)),
        ("0x70", frame(0x70, b"abc")),
        ("0x61", frame(0x61, b"\x00")),
        ("two messages in one burst", frame(10) + frame(68)),
        ("23 [3] leaves picture mode", frame(23, b"\x03")),
        ("19 outside picture mode", frame(19, bytes([40, 30, 1]) + png)),
    ]


if __name__ == "__main__":
    try:
        main()
    except UcError as e:
        sys.exit(f"emulator error: {e}")
    print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed")
    print("ALL CHECKS PASSED" if all(RESULTS) else "SOME CHECKS FAILED")
    sys.exit(0 if all(RESULTS) else 1)

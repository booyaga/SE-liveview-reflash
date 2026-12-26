"""LiveView host link that follows the rules read from the firmware.

After every watch message: send ACK (44, [id]) and then a non-ACK message (10, a no-op the firmware
accepts), because the watch drops the link if 3 s pass after an ACK-expecting message without one.
"""
import calendar
import struct
import time

import serial

NAMES = {1: "getcaps", 2: "caps", 5: "panel", 6: "panel_ack", 7: "devicestatus", 8: "devicestatus_ack",
         10: "nop", 14: "msg13_ack", 19: "bitmap", 20: "bitmap_ack", 21: "clear", 22: "clear_ack",
         23: "setmenusize", 24: "menusize_ack", 25: "getmenuitem", 27: "getalert", 29: "navigation",
         30: "nav_resp", 35: "getmenuitems", 37: "menusettings_ack", 38: "gettime", 39: "time",
         40: "led", 41: "led_ack", 42: "vibrate", 43: "vibrate_ack", 44: "ack", 64: "setscreenmode",
         65: "screenmode_ack", 66: "getscreenmode", 67: "screenmode", 68: "getversion", 69: "version"}
NAV_DIR = ["up", "down", "left", "right", "select"]
NAV_ACT = ["press", "long press", "double press"]


def frame(msg_id, payload=b""):
    return struct.pack(">BBL", msg_id, 4, len(payload)) + payload


def describe_nav(payload):
    if len(payload) < 5:
        return payload.hex(" ")
    code, item, menu = payload[2], payload[3], payload[4]
    what = f"{NAV_DIR[(code-1)//3]} {NAV_ACT[(code-1)%3]}" if 1 <= code <= 15 else f"code {code}"
    return f"{what} (item {item}, menu {menu})"


class Link:
    def __init__(self, port="COM4", log=print, nav_result=0, retries=6):
        self.log, self.nav_result = log, nav_result
        self.t0 = time.time()
        self.buf = b""
        self.events = []          # (seconds, id, payload) for every watch message
        self.last_rx = None
        for attempt in range(retries):
            try:
                self.port = serial.Serial(port, 115200, timeout=0.05, write_timeout=4)
                break
            except serial.SerialException:
                log("open failed, retrying")
                time.sleep(3)
        else:
            raise RuntimeError("could not reach the watch")
        self.t0 = time.time()

    def now(self):
        return time.time() - self.t0

    def send(self, msg_id, payload=b"", quiet=False):
        if not quiet:
            self.log(f"{self.now():6.1f}s -> {NAMES.get(msg_id, msg_id)} {payload[:24].hex(' ')}"
                     + (f" (+{len(payload)-24} bytes)" if len(payload) > 24 else ""))
        self.port.write(frame(msg_id, payload))

    def pump(self, seconds=0.0, until=None):
        """Read and answer watch messages for `seconds`, or until a message with id `until` arrives."""
        end = time.time() + seconds
        while True:
            self.buf += self.port.read(1024)
            while len(self.buf) >= 6:
                msg_id, _, n = struct.unpack(">BBL", self.buf[:6])
                if len(self.buf) < 6 + n:
                    break
                payload, self.buf = self.buf[6:6 + n], self.buf[6 + n:]
                self.last_rx = time.time()
                self.events.append((self.now(), msg_id, payload))
                self._handle(msg_id, payload)
                if until is not None and msg_id == until:
                    return payload
            if time.time() >= end:
                return None

    def _handle(self, msg_id, payload):
        if msg_id == 44:
            return
        extra = ""
        if msg_id == 29:
            extra = "  => " + describe_nav(payload)
        elif msg_id in (2, 69):
            extra = "  " + "".join(chr(b) if 32 <= b < 127 else "." for b in payload)
        self.log(f"{self.now():6.1f}s <- {NAMES.get(msg_id, msg_id)} {payload[:16].hex(' ')}{extra}")
        self.send(44, bytes([msg_id]), quiet=True)
        if msg_id == 38:
            self.send(39, struct.pack(">LB", calendar.timegm(time.localtime()), 0), quiet=True)
        elif msg_id == 7:
            self.send(8, b"\x00", quiet=True)
        elif msg_id == 29:
            self.send(30, bytes([self.nav_result]), quiet=True)
        else:
            self.send(10, quiet=True)          # the required non-ACK follow-up

    def close(self):
        self.port.close()


def panel(header, footer=""):
    out = struct.pack(">BHHHBB", 1, 0, 0, 0, 80, 0)
    for text in (header, "", footer):
        raw = text.encode("latin-1", "replace")
        out += struct.pack(">H", len(raw)) + raw
    return out

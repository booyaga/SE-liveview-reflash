#!/usr/bin/env python3
"""Show what Claude Code is doing on a Sony Ericsson LiveView watch (MN800).

Needs the patched watch firmware 1.0.C.0.02 or later (raw-pixel message, link that stays up) and pyserial.

  python liveview_daemon.py [--com COM4]     keep the watch connected and listen on http://127.0.0.1:8765
  python liveview_daemon.py --set working    tell a running daemon a state by hand
                                             (working, needs-you, done, idle; "clear" removes it again)
  python liveview_daemon.py --preview DIR    write the four screens as PNG files; no watch needed

Claude Code hooks POST their event JSON to /hook (claude-hooks.json has the settings). The daemon keeps one
state per Claude session and shows the most urgent one: needs you > working > done > idle. Idle means screen
off. GET /status returns what it knows as JSON.

The hook events carry prompts and tool input. The daemon reads the event name, the session id, the working
folder's name, the tool name and the notification type from them; it stores and logs nothing else.
"""
import argparse
import array
import calendar
import json
import math
import re
import struct
import sys
import threading
import time
import urllib.request
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

W = H = 128
MAX_PIXELS = 4995                       # the most pixels the firmware takes in one raw-pixel message
MERGE_SLACK = 1400                      # pixels worth sending extra to save one message (about 0.1 s)
SCREEN_OFF, SCREEN_DIM, SCREEN_FULL = 0x60, 0x62, 0x64
STATES = ("needs-you", "working", "done", "idle")          # most urgent first
NEEDED_FIRMWARE = ("C", 0, 2)

# What the hook events mean. Anything not listed leaves the state alone.
WORKING_EVENTS = {"UserPromptSubmit", "PostToolUse", "PostToolUseFailure", "PostToolBatch", "PreCompact",
                  "PostCompact", "SubagentStart", "SubagentStop", "ElicitationResult", "PermissionDenied"}
ASKING_TOOLS = {"AskUserQuestion": "question", "ExitPlanMode": "plan ready"}


def rgb(r, g, b):
    return ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)


BLACK, WHITE, GREY = 0, rgb(255, 255, 255), rgb(170, 170, 170)
ORANGE, EMBER, ASH = rgb(255, 140, 40), rgb(190, 90, 25), rgb(100, 50, 16)
GREEN, RED, AMBER = rgb(80, 255, 120), rgb(255, 60, 40), rgb(255, 200, 30)

# The common 5x7 dot-matrix font, ASCII 32..126, five column bytes per glyph, bit 0 = top row.
FONT = bytes.fromhex(
    "0000000000" "00005F0000" "0007000700" "147F147F14" "242A7F2A12" "2313086462" "3649552250" "0005030000"
    "001C224100" "0041221C00" "082A1C2A08" "08083E0808" "0050300000" "0808080808" "0060600000" "2010080402"
    "3E5149453E" "00427F4000" "4261514946" "2141454B31" "1814127F10" "2745454539" "3C4A494930" "0171090503"
    "3649494936" "064949291E" "0036360000" "0056360000" "0008142241" "1414141414" "4122140800" "0201510906"
    "324979413E" "7E1111117E" "7F49494936" "3E41414122" "7F4141221C" "7F49494941" "7F09090101" "3E41415132"
    "7F0808087F" "00417F4100" "2040413F01" "7F08142241" "7F40404040" "7F0204027F" "7F0408107F" "3E4141413E"
    "7F09090906" "3E4151215E" "7F09192946" "4649494931" "01017F0101" "3F4040403F" "1F2040201F" "7F2018207F"
    "6314081463" "0304780403" "6151494543" "00007F4141" "0204081020" "41417F0000" "0402010204" "4040404040"
    "0001020400" "2054545478" "7F48444438" "3844444420" "384444487F" "3854545418" "087E090102" "081454543C"
    "7F08040478" "00447D4000" "2040443D00" "007F102844" "00417F4000" "7C04180478" "7C08040478" "3844444438"
    "7C14141408" "081414187C" "7C08040408" "4854545420" "043F444020" "3C4040207C" "1C2040201C" "3C4030403C"
    "4428102844" "0C5050503C" "4464544C44" "0008364100" "00007F0000" "0041360800" "0804081008")


# ---------------------------------------------------------------------------------------------- drawing

class Canvas:
    def __init__(self):
        self.px = array.array("H", [BLACK]) * (W * H)

    def rect(self, x, y, w, h, colour):
        x0, y0, x1, y1 = max(x, 0), max(y, 0), min(x + w, W), min(y + h, H)
        if x0 < x1:
            row = array.array("H", [colour]) * (x1 - x0)
            for yy in range(y0, y1):
                self.px[yy * W + x0:yy * W + x1] = row

    def disc(self, cx, cy, r, colour):
        for dy in range(-r, r + 1):
            dx = int(math.sqrt(r * r + r - dy * dy))
            self.rect(cx - dx, cy + dy, 2 * dx + 1, 1, colour)

    def line(self, x0, y0, x1, y1, r, colour):
        steps = max(abs(x1 - x0), abs(y1 - y0), 1)
        for i in range(steps + 1):
            self.disc(round(x0 + (x1 - x0) * i / steps), round(y0 + (y1 - y0) * i / steps), r, colour)

    def text(self, x, y, s, colour, scale=2):
        for ch in s:
            i = ord(ch) - 32
            glyph = FONT[i * 5:i * 5 + 5] if 0 <= i < 95 else FONT[155:160]        # "?" for anything else
            for col, bits in enumerate(glyph):
                for row in range(7):
                    if bits >> row & 1:
                        self.rect(x + col * scale, y + row * scale, scale, scale, colour)
            x += 6 * scale

    def ctext(self, y, s, colour, scale=2):
        self.text((W - (len(s) * 6 - 1) * scale) // 2, y, s, colour, scale)


def elapsed(seconds):
    seconds = max(int(seconds), 0)
    if seconds < 3600:
        return f"{seconds // 60}:{seconds % 60:02d}"
    return f"{seconds // 3600}h{seconds % 3600 // 60:02d}"


def render(view):
    """Draw one screen. A view is a tuple whose first item names the screen; equal views look the same."""
    c = Canvas()
    kind = view[0]
    if kind == "working":                                       # state on top, picture, then which project
        _, project, count, phase, clock = view
        c.ctext(3, "WORKING" if count < 2 else f"WORKING x{count}", ORANGE)
        for i in range(12):                                     # ring of dots, the bright one walks round
            angle = math.radians(i * 30 - 90)
            age = (phase - i) % 12
            c.disc(round(64 + 36 * math.cos(angle)), round(64 + 36 * math.sin(angle)),
                   5 if age == 0 else 4, (ORANGE, EMBER)[age] if age < 2 else ASH)
        c.ctext(57, clock, WHITE)
        c.ctext(111, project, GREY)
    elif kind == "needs-you":
        _, project, count, reason, blink = view
        c.ctext(3, "NEEDS YOU", AMBER)
        c.disc(64, 52, 27, RED)
        c.text(52, 35, "!", WHITE if blink else BLACK, 5)
        c.ctext(88, reason[:10] if count < 2 else f"{count} waiting", WHITE)
        c.ctext(111, project, GREY)
    elif kind == "done":
        _, project, when = view
        c.ctext(3, "DONE", GREEN)
        c.disc(64, 52, 27, GREEN)
        c.disc(64, 52, 22, BLACK)
        c.line(51, 53, 60, 62, 3, GREEN)
        c.line(60, 62, 78, 41, 3, GREEN)
        c.ctext(88, when, WHITE)
        c.ctext(111, project, GREY)
    else:
        _, clock, sessions = view
        c.ctext(6, "Claude", ORANGE)
        c.ctext(42, clock, WHITE, 4)
        c.ctext(88, "idle", GREY)
        c.ctext(112, f"{sessions} session" + "s" * (sessions != 1) if sessions else "no sessions", GREY, 1)
    return c.px


def write_png(path, px, scale=3):
    rows = []
    for y in range(H):
        line = bytearray()
        for p in px[y * W:(y + 1) * W]:
            line += bytes(((p >> 11) * 255 // 31, (p >> 5 & 63) * 255 // 63, (p & 31) * 255 // 31)) * scale
        rows += [b"\0" + bytes(line)] * scale

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", W * scale, H * scale, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b""))


# --------------------------------------------------------------------- what to send when a screen changes

def changed_rects(old, new):
    """Rectangles (x, y, w, h) that cover every pixel in which `new` differs from `old` (None = all of it).

    Works on 8x8 tiles, joins tiles into rectangles, then joins rectangles when that costs fewer extra
    pixels than another message would, and cuts anything over the firmware's limit into strips.
    """
    if old is None:
        rects = [(0, 0, W, H)]
    else:
        open_runs, rects = {}, []                               # (x0, x1) -> first tile row of the run
        for ty in range(H // 8 + 1):
            runs, start = set(), None
            for tx in range(W // 8 + 1):
                dirty = ty < H // 8 and tx < W // 8 and any(
                    old[o:o + 8] != new[o:o + 8] for o in range(ty * 8 * W + tx * 8, (ty + 1) * 8 * W, W))
                if dirty and start is None:
                    start = tx
                elif not dirty and start is not None:
                    runs.add((start, tx))
                    start = None
            for run in set(open_runs) - runs:                   # a run that ended on the row above
                rects.append((run[0] * 8, open_runs[run] * 8, (run[1] - run[0]) * 8, (ty - open_runs.pop(run)) * 8))
            for run in runs - set(open_runs):
                open_runs[run] = ty
        while len(rects) > 1:
            best = None
            for i, a in enumerate(rects):
                for j in range(i + 1, len(rects)):
                    b = rects[j]
                    x0, y0 = min(a[0], b[0]), min(a[1], b[1])
                    x1, y1 = max(a[0] + a[2], b[0] + b[2]), max(a[1] + a[3], b[1] + b[3])
                    extra = (x1 - x0) * (y1 - y0) - a[2] * a[3] - b[2] * b[3]
                    if extra < MERGE_SLACK and (best is None or extra < best[0]):
                        best = (extra, i, j, (x0, y0, x1 - x0, y1 - y0))
            if best is None:
                break
            rects = [r for k, r in enumerate(rects) if k not in best[1:3]] + [best[3]]
    out = []
    for x, y, w, h in sorted(rects, key=lambda r: (r[1], r[0])):
        rows = MAX_PIXELS // w
        out += [(x, yy, w, min(rows, y + h - yy)) for yy in range(y, y + h, rows)]
    return out


def raw_pixels(frame, x, y, w, h):
    """Payload of the raw-pixel message 0x60: x, y, w, h, then the pixels, high byte first, row by row."""
    part = array.array("H")
    for yy in range(y, y + h):
        part += frame[yy * W + x:yy * W + x + w]
    if sys.byteorder == "little":
        part.byteswap()
    return bytes((x, y, w, h)) + part.tobytes()


# ------------------------------------------------------------------------------------------- the sessions

class Status:
    """One state per Claude session, fed by hook events; summary() says what the watch should show."""

    def __init__(self, done_hold=300, needs_hold=1800, stale=1800, forget=12 * 3600):
        self.done_hold, self.needs_hold, self.stale, self.forget = done_hold, needs_hold, stale, forget
        self.lock = threading.Lock()
        self.sessions = {}

    @staticmethod
    def classify(name, event, current):
        """(new state or None, reason) for one hook event."""
        if name == "PreToolUse":
            reason = ASKING_TOOLS.get(str(event.get("tool_name", "")))
            return ("needs-you", reason) if reason else ("working", "")
        if name in WORKING_EVENTS:
            return "working", ""
        if name == "PermissionRequest":
            return "needs-you", "permission"
        if name == "Elicitation":
            return "needs-you", "question"
        if name == "Notification":
            kind, text = str(event.get("notification_type", "")), str(event.get("message", "")).lower()
            if kind == "permission_prompt" or (not kind and "permission" in text):
                return "needs-you", "permission"
            if kind in ("elicitation_dialog", "elicitation_url_dialog"):
                return "needs-you", "question"
            if kind == "agent_needs_input":
                return "needs-you", "your input"
            if kind == "idle_prompt" or (not kind and "waiting for your input" in text):
                return ("done", "") if current == "working" else (None, "")
            return None, ""
        if name in ("Stop", "StopFailure"):
            return "done", ""
        if name == "Interrupt":
            return "idle", ""
        return None, ""

    def hook(self, event, now=None):
        """Take one hook event (the JSON object Claude Code sends). Returns (event name, session, state)."""
        now = time.time() if now is None else now
        name, sid = str(event.get("hook_event_name", "")), str(event.get("session_id") or "unknown")
        with self.lock:
            if name == "SessionEnd":
                self.sessions.pop(sid, None)
                return name, sid, None
            s = self.sessions.setdefault(sid, dict(state="idle", project="", since=now, last=now, turn=now, reason=""))
            cwd = event.get("cwd")
            if isinstance(cwd, str) and cwd.strip("\\/"):
                s["project"] = re.split(r"[\\/]", cwd.rstrip("\\/"))[-1]
            s["last"] = now
            new, reason = self.classify(name, event, s["state"])
            if new and new != s["state"]:
                if name == "UserPromptSubmit" or s["state"] in ("idle", "done"):
                    s["turn"] = now
                s["state"], s["since"], s["reason"] = new, now, reason
            elif name == "UserPromptSubmit":
                s["turn"] = now
            return name, sid, s["state"]

    def set(self, state):
        """A state set by hand (for trying things out); "clear" removes it."""
        if state == "clear":
            with self.lock:
                self.sessions.pop("manual", None)
        else:
            now = time.time()
            with self.lock:
                self.sessions["manual"] = dict(state=state, project="manual", since=now, last=now, turn=now,
                                               reason="permission")

    def effective(self, s, now):
        state = s["state"]
        if state == "working" and now - s["last"] > self.stale:
            return "idle"                                       # no event for a long time: probably gone
        if state == "needs-you" and now - s["since"] > self.needs_hold:
            return "idle"
        if state == "done" and now - s["since"] > self.done_hold:
            return "idle"
        return state

    def summary(self, now=None):
        now = time.time() if now is None else now
        with self.lock:
            counts, best = dict.fromkeys(STATES, 0), None
            for sid in [k for k, s in self.sessions.items() if now - s["last"] > self.forget]:
                del self.sessions[sid]
            for s in self.sessions.values():
                state = self.effective(s, now)
                counts[state] += 1
                rank = (-STATES.index(state), s["since"])
                if best is None or rank > best[0]:
                    best = (rank, state, s)
            if best is None:
                return dict(state="idle", project="", since=0.0, turn=0.0, reason="", counts=counts, sessions=0)
            _, state, s = best
            return dict(state=state, project=s["project"], since=s["since"], turn=s["turn"], reason=s["reason"],
                        counts=counts, sessions=len(self.sessions))

    def listing(self, now=None):
        now = time.time() if now is None else now
        with self.lock:
            return [dict(session=sid[:8], state=self.effective(s, now), project=s["project"],
                         seconds_in_state=round(now - s["since"]), seconds_since_event=round(now - s["last"]))
                    for sid, s in self.sessions.items()]


# ---------------------------------------------------------------------------------------------- the watch

class LinkLost(OSError):
    pass


class Link:
    """LiveView messages over the watch's Bluetooth serial port: id, 4, length (4 bytes), payload."""
    REPLIES = {2, 6, 20, 22, 24, 41, 43, 65, 67, 69, 0x61}      # answers to our own requests: nothing to send back

    def __init__(self, port):
        self.port, self.buf, self.inbox = port, b"", []

    def send(self, msg_id, payload=b""):
        self.port.write(struct.pack(">BBL", msg_id, 4, len(payload)) + payload)

    def poll(self, seconds):
        """Messages from the watch, [(id, payload)]: at once if any are waiting, else after at most `seconds`."""
        end = time.monotonic() + seconds
        while True:
            data = self.port.read(self.port.in_waiting or 1)
            if data:
                self.buf += data
                while len(self.buf) >= 6:
                    msg_id, _, n = struct.unpack(">BBL", self.buf[:6])
                    if n > 20000:
                        raise LinkLost("nonsense on the link")
                    if len(self.buf) < 6 + n:
                        break
                    payload, self.buf = self.buf[6:6 + n], self.buf[6 + n:]
                    if msg_id != 44:
                        self.answer(msg_id, payload)
                        self.inbox.append((msg_id, payload))
            if self.inbox or time.monotonic() >= end:
                got, self.inbox = self.inbox, []
                return got

    def answer(self, msg_id, payload):
        if msg_id in self.REPLIES:
            return
        self.send(44, bytes([msg_id]))                          # acknowledge, then what the message asks for
        if msg_id == 38:                                        # the time: local wall-clock time as if it were UTC
            self.send(39, struct.pack(">LB", calendar.timegm(time.localtime()), 0))
        elif msg_id == 7:
            self.send(8, b"\0")
        elif msg_id == 29:
            self.send(30, b"\0")
        else:
            self.send(10)

    def request(self, msg_id, payload, reply, timeout=6.0):
        """Send a message and wait for its reply; other messages that arrive meanwhile stay for poll()."""
        self.send(msg_id, payload)
        end, held = time.monotonic() + timeout, []
        try:
            while time.monotonic() < end:
                got = self.poll(0.05)
                for i, (m, p) in enumerate(got):
                    if m == reply:
                        held += got[:i] + got[i + 1:]
                        return p
                held += got
            raise LinkLost(f"no reply to message {msg_id}")
        finally:
            self.inbox = held + self.inbox

    def close(self):
        try:
            self.port.close()
        except OSError:
            pass


def firmware_ok(version):
    m = re.search(r"SWRV:1\.0\.([A-Z])\.(\d+)\.(\d+)", version)
    return bool(m) and (m.group(1), int(m.group(2)), int(m.group(3))) >= NEEDED_FIRMWARE


class Display(threading.Thread):
    """Keeps the link to the watch and makes it show the current summary."""

    def __init__(self, status, args, log, open_port=None):
        super().__init__(daemon=True)
        self.status, self.args, self.log = status, args, log
        self.open_port = open_port or self.open_serial
        self.stop = threading.Event()
        self.info = dict(connected=False, firmware=None, screen="unknown", showing=None, buttons=0)

    def open_serial(self):
        import serial                                           # pyserial; not needed for --preview and --set
        return serial.Serial(self.args.com, 115200, timeout=0.05, write_timeout=5)

    def run(self):
        delay = 5.0                                             # the watch wants a few seconds between links
        while not self.stop.is_set():
            link = None
            try:
                link = Link(self.open_port())
                self.session(link)
            except OSError as e:
                if self.info["connected"]:
                    delay = 5.0
                self.log(f"watch: {e}; next try in {delay:.0f} s")
            finally:
                self.info.update(connected=False, screen="unknown", showing=None)
                if link:
                    link.close()
            self.stop.wait(delay)
            delay = min(delay * 1.5, 30.0)

    def session(self, link):
        a = self.args
        version = link.request(68, b"\0", 69, 8.0).decode("latin-1", "replace")
        self.info.update(connected=True, firmware=version)
        if not firmware_ok(version):
            self.log(f"watch firmware is {version!r}; this needs 1.0.{'.'.join(map(str, NEEDED_FIRMWARE))} or later")
            self.stop.wait(300)
            raise LinkLost("unsupported firmware")
        self.log(f"watch connected: {version}")
        link.send(1, b"\x050.0.3")                              # host version; the watch then asks for the time

        sent = None             # what the watch's screen memory holds (None = unknown)
        mode = None             # screen mode we set last (None = not in picture mode yet)
        mode_at = 0.0
        kind, kind_at = None, time.time()
        stamp, alerted, user_off = None, None, False
        wake_until, buzz, buzzed_at, reminders = 0.0, [], 0.0, 0
        cache = (None, None)
        heard = time.monotonic()
        while not self.stop.is_set():
            events = link.poll(0.1)
            now = time.time()
            for msg_id, p in events:
                heard = time.monotonic()
                if msg_id == 29 and len(p) >= 3:                # touch or the right button
                    self.info["buttons"] += 1
                    self.log(f"watch button, code {p[2]}", verbose=True)
                    wake_until, user_off = now + a.wake, False
                elif msg_id == 7 and p and now - mode_at > 2:   # the power button switched the screen
                    if p[0]:
                        wake_until, user_off, sent = now + a.wake, False, None
                    elif mode not in (None, SCREEN_OFF):
                        user_off = True
                        self.log("screen switched off on the watch", verbose=True)

            s = self.status.summary(now)
            if (s["state"], s["since"]) != stamp:
                stamp, user_off = (s["state"], s["since"]), False
            awake = now < wake_until
            view = None if user_off else self.view(s, now, awake)
            new_kind = view[0] if view else None
            if new_kind != kind:
                if new_kind == "done" and kind in ("working", "needs-you") and now - s["since"] < 30:
                    buzz, led = [now], GREEN
                    link.send(40, struct.pack(">HHH", led, 0, 600))
                kind, kind_at, reminders = new_kind, now, 0
            if s["state"] == "needs-you" and s["since"] != alerted:
                alerted = s["since"]
                if now - s["since"] < 30:
                    buzz = [now, now + 0.45]
                    link.send(40, struct.pack(">HHH", RED, 0, 1500))
            if kind == "needs-you" and a.remind and reminders < 3 and now - max(buzzed_at, s["since"]) > a.remind:
                buzz, reminders = [now], reminders + 1
            while buzz and buzz[0] <= now:
                buzz.pop(0)
                buzzed_at = now
                if not a.quiet:
                    link.send(42, struct.pack(">HH", 0, 200))

            if view is None:
                if mode not in (None, SCREEN_OFF):
                    link.request(64, bytes([SCREEN_OFF]), 65)
                    mode, mode_at = SCREEN_OFF, now
                    heard = time.monotonic()
            else:
                if view != cache[0]:
                    cache = (view, render(view))
                frame = cache[1]
                for x, y, w, h in changed_rects(sent, frame):
                    if link.request(0x60, raw_pixels(frame, x, y, w, h), 0x61)[:1] != b"\0":
                        raise LinkLost(f"the watch refused a {w}x{h} picture at {x},{y}")
                    heard = time.monotonic()
                sent = array.array("H", frame)
                if mode is None:
                    mode = SCREEN_FULL                          # the first picture lights the screen
                want = SCREEN_FULL if awake or not a.dim_after or now - kind_at < a.dim_after else SCREEN_DIM
                if mode != want:
                    link.request(64, bytes([want]), 65)
                    mode, mode_at = want, time.time()
            self.info.update(screen={None: "watch's own", SCREEN_OFF: "off", SCREEN_DIM: "dim",
                                     SCREEN_FULL: "full"}[mode], showing=new_kind)
            if time.monotonic() - heard > 30:                   # quiet for a while: is the watch still there?
                link.request(68, b"\0", 69)
                heard = time.monotonic()

    def view(self, s, now, awake):
        """The screen for a summary, or None for a dark screen."""
        project = s["project"][:10]
        if s["state"] == "needs-you":
            return "needs-you", project, s["counts"]["needs-you"], s["reason"], int(now) % 2
        if s["state"] == "working":
            return "working", project, s["counts"]["working"], int(now - s["turn"]) % 12, elapsed(now - s["turn"])
        if s["state"] == "done":
            return "done", project, time.strftime("%H:%M", time.localtime(s["since"]))
        if awake:
            return "idle", time.strftime("%H:%M", time.localtime(now)), s["sessions"]
        return None


# ----------------------------------------------------------------------------------------------- the rest

def serve(args):
    def log(text, verbose=False):
        if args.verbose or not verbose:
            print(time.strftime("%H:%M:%S"), text, flush=True)

    status = Status(done_hold=args.done_hold, needs_hold=args.needs_hold)
    display = Display(status, args, log)

    class Handler(BaseHTTPRequestHandler):
        def reply(self, code, body):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def handle_request(self):
            if self.headers.get("Host", "").rsplit(":", 1)[0] not in ("127.0.0.1", "localhost"):
                return self.reply(403, {"error": "local requests only"})
            size = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(size) if 0 < size <= 64 << 20 else b""
            path = self.path.split("?")[0].rstrip("/")
            if path == "/hook" and self.command == "POST":
                try:
                    event = json.loads(body)
                    name, sid, state = status.hook(event if isinstance(event, dict) else {})
                    log(f"{name or '?':<18} {sid[:8]}  {state or 'ended'}", verbose=True)
                except ValueError:
                    log("a hook event that is not JSON; ignored", verbose=True)
                self.send_response(200)                         # an empty answer: no say in what Claude does
                self.send_header("Content-Length", "0")
                return self.end_headers()
            if path == "/status":
                s = status.summary()
                return self.reply(200, dict(state=s["state"], project=s["project"], counts=s["counts"],
                                            sessions=status.listing(), watch=display.info))
            if path.startswith("/set/") and path[5:] in STATES + ("clear",):
                status.set(path[5:])
                return self.reply(200, {"state": status.summary()["state"]})
            self.reply(404, {"error": "try POST /hook, GET /status or /set/<state>"})

        do_GET = do_POST = handle_request

        def log_message(self, *a):
            pass

    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError as e:
        sys.exit(f"cannot listen on 127.0.0.1:{args.port} ({e}); is the daemon already running?")
    server.daemon_threads = True
    display.start()
    log(f"listening on http://127.0.0.1:{args.port}, watch on {args.com}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    display.stop.set()
    display.join(3)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--com", default="COM4", help="the watch's outgoing Bluetooth serial port (default COM4)")
    ap.add_argument("--port", type=int, default=8765, help="local HTTP port (default 8765)")
    ap.add_argument("--done-hold", type=float, default=300, help="seconds the done screen stays (default 300)")
    ap.add_argument("--needs-hold", type=float, default=1800, help="seconds the needs-you screen stays (default 1800)")
    ap.add_argument("--dim-after", type=float, default=15, help="seconds at full brightness after a change; 0 = always full")
    ap.add_argument("--remind", type=float, default=0, help="buzz again every so many seconds while Claude needs you (up to 3 times); default 0 = no reminders")
    ap.add_argument("--wake", type=float, default=8, help="seconds the screen shows after a button press (default 8)")
    ap.add_argument("--quiet", action="store_true", help="never vibrate")
    ap.add_argument("--set", choices=STATES + ("clear",), help="tell a running daemon a state by hand and exit")
    ap.add_argument("--preview", metavar="DIR", help="write the screens as PNG files into DIR and exit")
    ap.add_argument("-v", "--verbose", action="store_true", help="log every hook event and button press")
    args = ap.parse_args()

    if args.preview:
        views = {"working": ("working", "local-llm", 1, 4, "12:34"), "needs-you": ("needs-you", "local-llm", 1, "permission", 1),
                 "done": ("done", "local-llm", "14:32"), "idle": ("idle", "14:32", 2)}
        for name, view in views.items():
            write_png(f"{args.preview}/{name}.png", render(view))
        print("wrote", ", ".join(f"{n}.png" for n in views), "to", args.preview)
    elif args.set:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{args.port}/set/{args.set}", timeout=3) as r:
                print(r.read().decode())
        except OSError as e:
            sys.exit(f"no daemon on port {args.port}: {e}")
    else:
        serve(args)


if __name__ == "__main__":
    main()

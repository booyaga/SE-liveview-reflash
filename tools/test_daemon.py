"""Checks for liveview_daemon.py that need no watch: hook events -> states, the changed-rectangle logic, and the
whole display loop against a stand-in watch that speaks the firmware's messages (version, raw pixels 0x60,
screen mode, vibrate, buttons).

  python tools/test_daemon.py
"""
import argparse
import array
import os
import random
import struct
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import liveview_daemon as d

W, H = d.W, d.H


def ev(name, sid="s1", cwd="C:\\work\\demo", **more):
    return dict(hook_event_name=name, session_id=sid, cwd=cwd, **more)


# ------------------------------------------------------------------------------------------------ states

def test_one_turn():
    st = d.Status()
    seen = [st.hook(ev(n, **kw), now=100 + i)[2] for i, (n, kw) in enumerate([
        ("UserPromptSubmit", {}), ("PostToolUse", dict(tool_name="Bash")), ("PermissionRequest", dict(tool_name="Bash")),
        ("Notification", dict(notification_type="permission_prompt", message="Claude needs your permission")),
        ("PostToolUse", dict(tool_name="Bash")), ("PreToolUse", dict(tool_name="AskUserQuestion")),
        ("PostToolUse", dict(tool_name="AskUserQuestion")), ("Stop", {}),
        ("Notification", dict(notification_type="idle_prompt", message="Claude is waiting for your input"))])]
    assert seen == ["working", "working", "needs-you", "needs-you", "working", "needs-you", "working", "done", "done"], seen
    s = st.summary(now=110)
    assert (s["state"], s["project"], s["sessions"]) == ("done", "demo", 1), s
    assert st.hook(ev("SessionEnd"), now=111)[2] is None and st.summary(now=112)["state"] == "idle"


def test_reason_and_turn_clock():
    st = d.Status()
    st.hook(ev("UserPromptSubmit"), now=100)
    st.hook(ev("PermissionRequest", tool_name="Bash"), now=130)
    s = st.summary(now=131)
    assert (s["state"], s["reason"], s["since"], s["turn"]) == ("needs-you", "permission", 130, 100), s
    st.hook(ev("PostToolUse", tool_name="Bash"), now=140)
    s = st.summary(now=141)
    assert (s["state"], s["turn"]) == ("working", 100), "the turn clock must not restart after a permission prompt"
    st.hook(ev("PreToolUse", tool_name="ExitPlanMode"), now=150)
    assert st.summary(now=151)["reason"] == "plan ready"
    st.hook(ev("Stop"), now=160)
    st.hook(ev("UserPromptSubmit"), now=200)
    assert st.summary(now=201)["turn"] == 200


def test_interrupt_and_old_notification_text():
    st = d.Status()
    st.hook(ev("UserPromptSubmit"), now=100)
    assert st.hook(ev("Interrupt", source="user"), now=105)[2] == "idle"
    st.hook(ev("UserPromptSubmit"), now=110)
    assert st.hook(ev("Notification", message="Claude needs your permission to use Bash"), now=111)[2] == "needs-you"
    assert st.hook(ev("Notification", notification_type="auth_success", message="x"), now=112)[2] == "needs-you"
    assert st.hook({"hook_event_name": "SomethingNew", "session_id": "s1"}, now=113)[2] == "needs-you"
    assert st.hook({}, now=114)[1] == "unknown"                  # an event with nothing in it must not raise


def test_most_urgent_session_wins():
    st = d.Status()
    st.hook(ev("UserPromptSubmit", sid="a", cwd="/home/u/alpha/"), now=100)
    st.hook(ev("UserPromptSubmit", sid="b", cwd="/home/u/beta"), now=101)
    s = st.summary(now=102)
    assert (s["state"], s["project"], s["counts"]["working"]) == ("working", "beta", 2), s
    st.hook(ev("Stop", sid="b", cwd="/home/u/beta"), now=103)
    assert st.summary(now=104)["project"] == "alpha"
    st.hook(ev("PermissionRequest", sid="b", cwd="/home/u/beta", tool_name="Write"), now=105)
    s = st.summary(now=106)
    assert (s["state"], s["project"]) == ("needs-you", "beta"), s
    st.hook(ev("Stop", sid="a", cwd="/home/u/alpha"), now=107)
    st.hook(dict(hook_event_name="Stop", session_id="b"), now=108)      # no folder in the event: keep the name
    s = st.summary(now=109)
    assert (s["state"], s["project"], s["counts"]["done"]) == ("done", "beta", 2), s


def test_states_fade():
    st = d.Status(done_hold=300, needs_hold=1800, stale=1800, forget=12 * 3600)
    st.hook(ev("UserPromptSubmit"), now=0)
    assert st.summary(now=1799)["state"] == "working" and st.summary(now=1801)["state"] == "idle"
    st.hook(ev("Stop"), now=2000)
    assert st.summary(now=2299)["state"] == "done" and st.summary(now=2301)["state"] == "idle"
    st.hook(ev("UserPromptSubmit"), now=3000)
    st.hook(ev("PermissionRequest", tool_name="Bash"), now=3001)
    assert st.summary(now=4800)["state"] == "needs-you" and st.summary(now=4802)["state"] == "idle"
    assert st.summary(now=3001 + 12 * 3600 + 1)["sessions"] == 0, "a session nobody heard from is forgotten"


def test_set_by_hand():
    st = d.Status()
    for state in d.STATES:
        st.set(state)
        assert st.summary()["state"] == state
    st.set("clear")
    assert st.summary()["sessions"] == 0


# -------------------------------------------------------------------------------------------- rectangles

def apply(old, new, rects):
    out = array.array("H", old)
    for x, y, w, h in rects:
        assert 0 <= x and 0 <= y and x + w <= W and y + h <= H and 0 < w * h <= d.MAX_PIXELS, (x, y, w, h)
        payload = d.raw_pixels(new, x, y, w, h)
        assert len(payload) == 4 + 2 * w * h and tuple(payload[:4]) == (x, y, w, h)
        for r in range(h):
            row = payload[4 + r * 2 * w:4 + (r + 1) * 2 * w]
            out[(y + r) * W + x:(y + r) * W + x + w] = array.array("H", struct.unpack(f">{w}H", row))
    return out


def test_first_frame_is_four_strips():
    frame = d.render(("done", "demo", "12:00"))
    rects = d.changed_rects(None, frame)
    assert rects == [(0, 0, 128, 39), (0, 39, 128, 39), (0, 78, 128, 39), (0, 117, 128, 11)], rects
    assert apply(array.array("H", [0x1234]) * (W * H), frame, rects) == frame


def test_rects_cover_every_change():
    rnd = random.Random(1)
    views = [("working", "demo", 1, p, d.elapsed(t)) for p, t in ((0, 0), (1, 1), (11, 59), (0, 60), (5, 3599), (6, 3600))]
    views += [("needs-you", "demo", 1, "permission", 0), ("needs-you", "demo", 1, "permission", 1),
              ("needs-you", "x", 3, "question", 0), ("done", "demo", "09:05"), ("idle", "23:59", 0), ("idle", "00:00", 1)]
    frames = [d.render(v) for v in views]
    for _ in range(40):                                          # and frames with scattered single pixels changed
        f = array.array("H", rnd.choice(frames))
        for _ in range(rnd.randint(1, 30)):
            f[rnd.randrange(W * H)] = rnd.randrange(65536)
        frames.append(f)
    for a in frames:
        for b in frames:
            rects = d.changed_rects(a, b)
            assert apply(a, b, rects) == b
            assert (rects == []) == (a == b)


def test_small_changes_stay_small():
    a, b = (d.render(("working", "demo", 1, p, t)) for p, t in ((3, "0:03"), (4, "0:04")))
    rects = d.changed_rects(a, b)
    pixels = sum(w * h for _, _, w, h in rects)
    assert len(rects) <= 3 and pixels < 3000, (rects, pixels)
    a, b = (d.render(("needs-you", "demo", 1, "permission", k)) for k in (0, 1))
    rects = d.changed_rects(a, b)
    assert len(rects) == 1 and rects[0][2] * rects[0][3] <= 16 * 40, rects


def test_text_never_leaves_the_screen():
    for view in [("working", "W" * 10, 9, 0, "99h59"), ("needs-you", "W" * 10, 12, "W" * 10, 0), ("done", "W" * 10, "23:59"),
                 ("idle", "23:59", 12), ("working", "caf\u00e9 \u2603", 1, 0, "0:00")]:
        frame = d.render(view)
        edge = [frame[y * W + x] for y in range(H) for x in (0, W - 1)] + [frame[x] for x in range(W)] + \
               [frame[(H - 1) * W + x] for x in range(W)]
        assert not any(edge), f"{view[0]} draws on the outermost pixels (text too wide?)"


# ---------------------------------------------------------------------------------------- stand-in watch

class FakeWatch:
    """What build 1b does with the messages the daemon uses, as far as the daemon can tell."""

    def __init__(self, version="SWID:1243-1288SWRV:1.0.C.0.02"):
        self.version = version.encode()
        self.lock = threading.Lock()
        self.rx, self.tx = b"", b""
        self.fb = array.array("H", [0xAAAA]) * (W * H)          # screen memory; junk until drawn
        self.picture, self.mode, self.open = False, None, False
        self.log, self.connections, self.dead = [], 0, False

    def connect(self):
        if self.dead:
            raise OSError("could not open port (watch unreachable)")
        with self.lock:
            self.rx = self.tx = b""
            self.picture, self.mode, self.open = False, None, True
            self.connections += 1
        return self

    # the serial-port side
    @property
    def in_waiting(self):
        return len(self.tx)

    def read(self, n):
        if not self.open or self.dead:
            raise OSError("port is closed")
        with self.lock:
            data, self.tx = self.tx[:n], self.tx[n:]
        if not data:
            time.sleep(0.005)
        return data

    def write(self, data):
        if not self.open or self.dead:
            raise OSError("write failed")
        with self.lock:
            self.rx += data
            while len(self.rx) >= 6:
                msg_id, four, n = struct.unpack(">BBL", self.rx[:6])
                assert four == 4, "bad message header"
                if len(self.rx) < 6 + n:
                    break
                payload, self.rx = self.rx[6:6 + n], self.rx[6 + n:]
                self.handle(msg_id, payload)

    def close(self):
        self.open = False

    # the watch side
    def say(self, msg_id, payload=b""):
        self.tx += struct.pack(">BBL", msg_id, 4, len(payload)) + payload

    def press(self, code):
        with self.lock:
            self.say(29, bytes([0, 0, code, 0, 10]))

    def handle(self, msg_id, p):
        self.log.append((msg_id, p[:8]))
        if msg_id == 68:
            self.say(69, self.version)
        elif msg_id == 1:
            self.say(2, b"\x80\x80" + b"0.0.6")
            self.say(38)                                         # asks for the time
        elif msg_id == 0x60:
            ok = len(p) >= 4 and len(p) == 4 + 2 * p[2] * p[3] and 0 < p[2] * p[3] <= 4995 \
                and p[0] + p[2] <= W and p[1] + p[3] <= H
            if ok:
                x, y, w, h = p[:4]
                for r in range(h):
                    self.fb[(y + r) * W + x:(y + r) * W + x + w] = array.array(
                        "H", struct.unpack(f">{w}H", p[4 + r * 2 * w:4 + (r + 1) * 2 * w]))
                if not self.picture:
                    self.picture, self.mode = True, 0x64
            self.say(0x61, bytes([0 if ok else 1]))
        elif msg_id == 64:
            self.mode = p[0]
            self.say(65, b"\0")
        elif msg_id == 42:
            self.say(43, b"\0")
        elif msg_id == 40:
            self.say(41, b"\0")

    def count(self, msg_id):
        return sum(1 for m, _ in self.log if m == msg_id)


def start(watch, status, **over):
    args = argparse.Namespace(com="TEST", dim_after=0.6, remind=0, wake=1.0, quiet=False)
    vars(args).update(over)
    lines = []
    disp = d.Display(status, args, lambda text, verbose=False: lines.append(text), open_port=watch.connect)
    disp.start()
    return disp, lines


def until(cond, seconds=4.0):
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def finish(disp):
    disp.stop.set()
    disp.join(3)
    assert not disp.is_alive()


def test_display_follows_the_states():
    watch, status = FakeWatch(), d.Status()
    disp, lines = start(watch, status)
    try:
        assert until(lambda: disp.info["connected"]), lines
        time.sleep(0.4)
        assert watch.count(0x60) == 0 and watch.mode is None, "idle must leave the watch alone"
        assert watch.count(39) == 1, "the watch's time request was not answered"

        status.hook(ev("UserPromptSubmit"))
        assert until(lambda: disp.info["showing"] == "working" and watch.mode == 0x64), (disp.info, lines)
        assert until(lambda: watch.mode == 0x62), "screen should dim after --dim-after"
        assert watch.count(42) == 0, "starting to work must not buzz"

        status.hook(ev("PermissionRequest", tool_name="Bash"))
        assert until(lambda: disp.info["showing"] == "needs-you" and watch.mode == 0x64), disp.info
        assert until(lambda: watch.count(42) == 2), f"needs-you should buzz twice, got {watch.count(42)}"
        assert watch.count(40) == 1

        status.hook(ev("PostToolUse", tool_name="Bash"))
        assert until(lambda: disp.info["showing"] == "working")
        status.hook(ev("Stop"))
        assert until(lambda: disp.info["showing"] == "done" and watch.count(42) == 3), (disp.info, watch.count(42))
        s = status.summary()
        want = d.render(("done", "demo", time.strftime("%H:%M", time.localtime(s["since"]))))
        assert until(lambda: watch.fb == want), "the watch's screen is not the done screen"

        status.hook(ev("SessionEnd"))
        assert until(lambda: watch.mode == 0x60 and disp.info["screen"] == "off"), disp.info
        drawn = watch.count(0x60)
        time.sleep(0.5)
        assert watch.count(0x60) == drawn, "nothing may be drawn while idle"

        watch.press(13)                                          # a button: show the idle card for --wake seconds
        assert until(lambda: disp.info["showing"] == "idle" and watch.mode == 0x64), disp.info
        assert watch.count(30) == 1, "the button press was not answered"
        assert until(lambda: watch.mode == 0x60, 3.0), "the idle card should go dark again"
    finally:
        finish(disp)
    assert watch.open is False


def test_working_screen_matches_what_was_rendered():
    watch, status = FakeWatch(), d.Status()
    seen = {}
    real = d.render
    d.render = lambda view: seen.setdefault(view, real(view))    # remember every frame the daemon drew
    try:
        disp, lines = start(watch, status, dim_after=0)
        status.hook(ev("UserPromptSubmit"))
        assert until(lambda: len(seen) >= 3, 5.0), (len(seen), lines)   # a few animation steps
        finish(disp)
    finally:
        d.render = real
    assert watch.mode == 0x64 and watch.count(64) == 0, "with --dim-after 0 the screen stays as the first picture lit it"
    assert any(watch.fb == frame for frame in seen.values()), "the watch's screen matches none of the rendered frames"
    assert {v[0] for v in seen} == {"working"}


def test_reconnects_and_redraws():
    watch, status = FakeWatch(), d.Status()
    status.hook(ev("UserPromptSubmit"))
    status.hook(ev("Stop"))
    disp, lines = start(watch, status)
    try:
        assert until(lambda: disp.info["showing"] == "done"), (disp.info, lines)
        time.sleep(0.3)
        assert watch.count(42) == 0, "a state reached before the link came up must not buzz"
        real_wait = disp.stop.wait
        disp.stop.wait = lambda seconds=None: real_wait(0.2)     # do not sit out the real 5 s pause in a test
        watch.dead = True
        assert until(lambda: not disp.info["connected"]), "a dead link went unnoticed"
        watch.fb = array.array("H", [0x5555]) * (W * H)
        watch.dead = False
        assert until(lambda: watch.connections >= 2 and disp.info["showing"] == "done", 6.0), (disp.info, lines)
        s = status.summary()
        assert until(lambda: watch.fb == d.render(("done", "demo", time.strftime("%H:%M", time.localtime(s["since"])))))
    finally:
        finish(disp)


def test_old_firmware_is_refused():
    watch, status = FakeWatch("SWID:1243-1288SWRV:1.0.A.0.16"), d.Status()
    status.hook(ev("UserPromptSubmit"))
    disp, lines = start(watch, status)
    try:
        assert until(lambda: any("needs 1.0.C.0.2" in line or "1.0.C.0.2 or later" in line for line in lines)), lines
        assert watch.count(0x60) == 0
    finally:
        finish(disp)
    assert d.firmware_ok("SWID:1243-1288SWRV:1.0.C.0.02") and d.firmware_ok("x SWRV:1.0.C.1.00") and d.firmware_ok("SWRV:1.0.D.0.00")
    assert not d.firmware_ok("SWRV:1.0.C.0.01") and not d.firmware_ok("garbage")


def test_quiet_never_vibrates():
    watch, status = FakeWatch(), d.Status()
    disp, lines = start(watch, status, quiet=True)
    try:
        status.hook(ev("UserPromptSubmit"))
        status.hook(ev("PermissionRequest", tool_name="Bash"))
        assert until(lambda: disp.info["showing"] == "needs-you")
        time.sleep(0.8)
        assert watch.count(42) == 0
    finally:
        finish(disp)


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print("ok  ", name)
        except Exception as e:                                   # noqa: BLE001 - report and go on
            failed += 1
            print("FAIL", name, "-", type(e).__name__, str(e)[:400])
    print(f"{len(tests) - failed}/{len(tests)} pass")
    sys.exit(1 if failed else 0)

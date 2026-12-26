"""Draw a test picture on the watch with the raw-pixel message 0x60 (build 1b and later).

  python tools/rawpixel_demo.py [COM4]

Message 0x60: x, y, w, h (one byte each), then w*h pixels, RGB565, high byte first, row by row. At most 4995
pixels per message, so a full screen is four strips. Reply 0x61 [0] = drawn, [1] = bad arguments.
The first message switches the watch to picture mode with the screen on.

Picture: four vertical bars (red, green, blue, white), a grey ramp, then a diagonal pattern; a small yellow
square is then moved across the bottom to time small updates.
"""
import sys
import time

import lv

ROWS = 39                                        # 128 * 39 = 4992 pixels, the largest full-width strip


def rgb565(r, g, b):
    return ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)


def test_picture():
    px = []
    for y in range(128):
        for x in range(128):
            if y < 48:
                px.append([rgb565(255, 0, 0), rgb565(0, 255, 0), rgb565(0, 0, 255), 0xFFFF][x // 32])
            elif y < 80:
                px.append(rgb565(x * 2, x * 2, x * 2))
            else:
                px.append(rgb565(x * 2, 0, (y - 80) * 5) if (x + y) // 8 % 2 else 0)
    return px


def drawraw(x, y, w, h, pixels):
    return bytes([x, y, w, h]) + b"".join(p.to_bytes(2, "big") for p in pixels)


def draw(link, x, y, w, h, pixels):
    link.send(0x60, drawraw(x, y, w, h, pixels), quiet=True)
    reply = link.pump(6.0, until=0x61)
    if reply is None:
        raise RuntimeError("no reply to the raw-pixel message (is this build 1b?)")
    return reply[0]


def main():
    link = lv.Link(sys.argv[1] if len(sys.argv) > 1 else "COM4", log=lambda s: None)
    try:
        link.send(68, b"\x00", quiet=True)
        version = link.pump(6.0, until=69)
        print("watch:", version.decode("latin-1") if version else "no version reply", flush=True)
        px = test_picture()
        t0, results = time.time(), []
        for y in range(0, 128, ROWS):
            h = min(ROWS, 128 - y)
            results.append(draw(link, 0, y, 128, h, px[y * 128:(y + h) * 128]))
        print(f"full screen in {len(results)} messages: results {results}, {time.time() - t0:.2f} s", flush=True)
        bad = draw(link, 120, 0, 9, 1, [0] * 9)
        print(f"rectangle sticking out of the screen: result {bad} (1 = refused, as intended)", flush=True)
        t0, n = time.time(), 0
        for x in range(0, 112, 8):
            if x:
                draw(link, x - 8, 108, 16, 16, [0] * 256)
            draw(link, x, 108, 16, 16, [rgb565(255, 255, 0)] * 256)
            n += 2
        print(f"{n} small 16x16 updates in {time.time() - t0:.2f} s", flush=True)
        link.pump(1.0)
        print("RESULT: done; the picture stays until the link closes" if set(results) == {0} else "RESULT: a strip was refused")
        link.pump(20.0)                          # keep the link (and so the picture) up for a look
    finally:
        link.close()


if __name__ == "__main__":
    main()

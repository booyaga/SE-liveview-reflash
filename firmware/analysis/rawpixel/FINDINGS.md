# DRAWRAW: a raw-pixel host message (0x60) for the stock LiveView firmware

Stock image: `firmware\stock\firmware_20261225-214247_a.bin` (1.0.A.0.16, loaded at 0x08003000).
Everything here is static analysis and emulation. Nothing was flashed and no device was touched.

Files in this folder:

| File | What it is |
|---|---|
| `rawpixel.s` | Thumb-2 source of the new routine (256 bytes at 0x08035B40) |
| `patches.py` | `PATCHES` in `tools\build1.py` format (R1 = routine, R2 = the one hook); `python patches.py` re-assembles and checks |
| `test_rawpixel.py` | Emulator test, 85 checks; `python test_rawpixel.py` (add `-v` for display commands) |

## 1. The message

```
host -> watch   60 04 <len:4 BE>  x  y  w  h  <w*h pixels, 2 bytes each, RGB565, high byte first, row by row>
watch -> host   61 04 00 00 00 01 <result>      0 = drawn, 1 = bad arguments
```

- Accepted only if `w >= 1`, `h >= 1`, `x + w <= 128`, `y + h <= 128` and the payload is exactly `4 + 2*w*h`
  bytes. Anything else is rejected whole: reply `61 [01]`, nothing drawn, no mode change. I chose reject over
  clip because a clipped rectangle would need the pixel loop to skip input, and a host that sends a rectangle
  off the panel has a bug it should hear about.
- The receive buffer is 10000 bytes, so one message carries at most 4995 pixels (for example 128x39). A full
  128x128 picture is four messages (39 + 39 + 39 + 11 rows).
- The reply is sent after the pixels are on the panel, with no acknowledgement expected (noack = 1).
- If the watch is not in picture mode, DRAWRAW first does what `23 [0]` and `64 [0x64]` do (section 5), lets
  the stock main loop switch the panel on, and then draws. If the watch already is in picture mode, DRAWRAW
  does not touch the screen mode: a host that switched the screen off with `64 [0x60]` keeps it off.
- When the panel was dark, the stock power-up clears all of display RAM before the rectangle is drawn. When
  the panel was already on (clock or menu showing), nothing is cleared: whatever was on screen stays around the
  rectangle until the host paints over it. Stock `23 [0]` behaves the same.

## 2. How an id travels from the wire to its handler

All in the main task, function 0x08004AE0, whose loop head is 0x0800507A. Register r6 is the receive state.

| Step | Address | What happens |
|---|---|---|
| Read | 0x080056A0 | Bytes are read from RFCOMM (0x08028F78) into 0x200007D4 only when r6 is 0 or 1. Byte count: 0x2000F138 |
| State 0 | 0x0800586A | Needs 6 bytes and `buf[1] == 4`. At 0x08005898: if `len + 6 >= 10001` the buffer is dropped. Else r6 = 1 |
| State 1 | 0x080058B6 | Waits until `len + 6` bytes are in (5 s stall timeout at 0x080058E8). Then r6 = 2 and `b.w 0x0800507A` (0x080058CE..0x080058D2) |
| State 2 | 0x08005912 | `r1 = [0x2000F138]`, `r0 = 0x200007D4`, **0x0800591C `bl 0x08024340`** (parser; this is its only caller and no pointer to it exists in the image), result stored at `[sp,#0x28]` (0x08005920) |
| Parser | 0x08024340 | Checks length and `buf[1]`. Id 0x2C (acknowledgement) clears its entry in the table 0x2000EFE4 and returns -1. For any other id: if the table is empty, 0x2000F25F = 1 (0x080243B2..0x080243D8). Then the id list 0x080243DA..0x0802445E. **Unknown id: 0x08024798 returns -1.** Known id: returns the id (0x0802479E). Some ids are handled completely inside (64 at 0x080246C0, 66, 68, 40, 42, ...) |
| Picture-mode filter | 0x08005922..0x080059C8 | Only if 0x2000F250 != 0. Ids 1, 7, 13, 15, 23, 30, 36 go on to the dispatch. 19 is handled here (0x08005954: reply 20, decode 0x08014FD0, draw 0x0801BC8C). 21 is handled here (0x080059AE: fill 0x0801B53C, reply 22). **Everything else becomes -1 (0x080059C4)** |
| Dispatch | 0x080059CA..0x08005A14 | Compare chain on `[sp,#0x28]`; no match (including -1) goes to the consume code |
| Consume | 0x0800639E | Moves any following bytes to the front of the buffer, adjusts 0x2000F138, reads more, r6 = 0 |

`[sp,#0x28]` is read at 0x0800592C and 0x080059CA only, both after it has been written in the same pass.

Consequence for a new id: it is rejected in two places (parser list, picture-mode filter) and would need a third
change in the dispatch chain. Retargeting the single `bl` at 0x0800591C avoids all three.

## 3. The payload while a handler runs

- The whole message sits at 0x200007D4: id at +0, 0x04 at +1, length at +2..+5, payload from 0x200007DA.
  For DRAWRAW the pixels start at 0x200007DE.
- It stays there, unmodified, from the moment r6 becomes 2 until the consume code at 0x0800639E. Nothing reads
  from RFCOMM in state 2 (gate at 0x080056A0), and the transmit side uses its own buffer (0x20008D24).
- The link-down path (0x08005550..0x08005566) zeroes the byte count and the picture-mode flag but leaves r6
  alone and jumps to the loop head (0x080055E4) without reaching the parser. So after a reconnect the call
  site can run once with r1 = 0 and a stale message in the buffer. The stock parser returns -1 for that; the
  new routine re-checks the framing for the same reason.

## 4. Display routines

The firmware never calls the panel driver directly. `0x2000FE28` holds a pointer to the current driver table
of five function pointers: +0 pixel at (x, y), +4 set window, +8 start, +0xC put pixel, +0x10 end.
main() installs two layers on top of the base driver at 0x08004F5A..0x08004F70, unconditionally, so at run time
`[0x2000FE28]` = 0x2000FDFC (fade layer) -> clip layer -> base. They are removed only at power-off (0x08026898).

| Entry | Base driver | Convention |
|---|---|---|
| set window | 0x08010BD0 | r0 = x, r1 = y, r2 = w, r3 = h, `[sp,#0]` = direction byte (0 = row by row). Adds the scroll offsets 0x2000F0C4 / 0x2000F0C8, sends command 0x0A with eight nibbles and command 0x05 with the direction. Drives chip select (PA4) and D/C (PC10, low = command) itself and releases chip select |
| start | 0x08010D6C | No arguments. Chip select low, command 0x0C, D/C high, SPI1 to 16-bit frames (0x08033A7C). **Chip select stays low** |
| put pixel | 0x08010DDC | r0 = RGB565 word. Waits for TXE, writes SPI1 DR (0x4001300C) |
| end | 0x08010DEC | Waits for TXE and not busy, chip select high, SPI1 back to 8-bit frames |

- Clip layer (set window 0x0802B83E, put pixel 0x0802B8B8, table at 0x2000FDC4+0x1C): clips the window to the
  rectangle stored at 0x2000FDC4+0x54..+0x60 (0, 0, 128, 128 after start-up, 0x0802B744) and forwards only
  the pixels inside it. It keeps the last window and a position counter in the structure at 0x2000FDC4.
- Fade layer (put pixel 0x0802BB4A, table at 0x2000FDC4+0x38): changes pixel values only while the flags at
  0x2000F16C are set (menu transitions). With the flags clear the word passes through unchanged.
- The stock bitmap blit 0x0801B694 uses exactly this interface: direction 0 stored at `[sp]` (0x0801B74A),
  set window (`blx` 0x0801B764), start (0x0801B76E), one call per pixel (0x0801B87C), end (0x0801B89E).
- Nothing is held between messages. Between start and end, chip select is low and SPI1 is in 16-bit mode, so
  no other display or SPI1 call may come in between. DRAWRAW makes none.

DRAWRAW calls the same four table entries in the same order with the same argument layout as the blit, so it
inherits the stock behaviour, including clipping and scroll offsets, instead of making assumptions about them.

## 5. Picture mode and screen state

| Variable | Meaning | Proof |
|---|---|---|
| 0x2000F250 (byte) | Picture mode. Set to 1 by `23 [0]` at 0x08006066, cleared by `23 [n>0]` at 0x08006076 and by the link-down path at 0x08005562. These are the only writers. Read by the filter (0x08005922) and the display-state code (0x080051B6) |
| 0x2000FFA8 (byte) | Screen mode, written by message 64 at 0x080246C4, .data default 0x65. Bit 0 = automatic dim/off timers; bits 1-2: 0 = off, 1 = dim, 2 = on |
| 0x2000FFA4 (byte) | Display state, recomputed every pass at 0x080051B6..0x08005246. In picture mode: bit 3 set, bit 1 cleared, then from screen-mode bits 1-2: 0 -> 8, 1 -> bits 0 and 2, 2 -> bit 0 set and bit 2 cleared. `23 [0]` + `64 [0x64]` therefore gives 9 |
| 0x2000FFA5 (byte) | Previous display state. tick (0x0801D028) compares the two at 0x0801D2EE..0x0801D4B8 and acts on a change: from 0, the full panel power-up 0x080100FA (reset pulse on PD2, controller init, clear of all 128x160 display RAM, display on); from 8, only the panel supply. Then PB0 (12 V panel supply) high, message `7 [01]` to the host (registered for acknowledgement), brightness 0x0800FF48. Updated at 0x0801D4B0 |
| PB0 | Panel supply: high = screen lit | same code |

Other stores made by the `23 [0]` handler (0x0800600E..0x08006072), which DRAWRAW repeats one for one:
call 0x08007DBC (leaf; resets menu text state), byte 0x2000F0A0 = 0, word 0x2000F20C = 0, word 0x2000F11C = 0,
byte 0x2000F27C = 1, byte 0x2000F27E = 0 (menu size), byte 0x2000F262 = 1, byte 0x2000F250 = 1,
byte 0x2000FFA0 = 0. The conditional store at 0x0800603A..0x08006052 cannot happen for size 0.
DRAWRAW does not send the `41 [00]` reply of message 64.

## 6. The patch

Two entries, 260 bytes written, 258 of them different from stock. No RAM is used apart from 24 bytes of the
main task's stack.

**R2, the hook: 0x0800591C `1e f0 10 fd` -> `30 f0 10 f9`** (`bl 0x08024340` -> `bl 0x08035B40`).

**R1, the routine: 0x08035B40..0x08035C3F**, in flash that is 0xFF in the stock image (0x08035B34..0x0803E7FF,
36044 bytes, all 0xFF; the only literal in the image that points into or past that range is 0x0803E800, the
per-device page).

Why the hook is safe:

1. *Any id other than 0x60:* three instructions, `ldrb.w r12,[r0]` / `cmp.w r12,#0x60` / `beq`, then
   `b.w 0x08024340`. Only r12 and the flags change. r0-r3, r4-r11, sp and lr are exactly what the stock `bl`
   would have delivered, so the parser runs as before and returns straight to 0x08005920. r12 and the flags are
   not preserved across this call by the stock parser either. No stack is used. r0 is always 0x200007D4 here,
   so the byte load cannot fault.
2. *0x60, drawing:* `push {r3-r7, lr}`, 24 bytes. The stock parser is called first for its acknowledgement
   bookkeeping; it returns -1 for 0x60. Then framing and arguments are validated before any pixel is read:
   the loop reads exactly `2*w*h` bytes, which was proved equal to `len - 4`, with `len + 6` no larger than both
   the bytes received and 10000. The window is inside 128x128 before the driver sees it. Returns -1 with
   r4-r11 and sp restored, so the state machine consumes the message exactly as it does for any unknown id.
3. *0x60, not yet in picture mode:* after the stores of section 5 the routine pops its frame and jumps to the
   loop head 0x0800507A instead of returning. At that point sp and r4-r11 are the values main had at the call
   (checked in the emulator), r6 is still 2, and the message is still complete in the buffer. That is the state
   the stock loop is in on the pass after 0x080058D2 for every message, so the pass that follows is an ordinary
   one: it computes display state 9, tick powers the panel on, and the call site runs again. Now picture mode
   is set and the routine draws. This can happen once per message: only the link-down path clears the flag,
   and it also zeroes the byte count, which the framing check catches.
4. *Stack:* measured peak below main's frame is 136 bytes for DRAWRAW against 644 bytes for a small stock PNG.
   The main stack is 2200 bytes (0x2000CB5C..0x2000D3F4), main's own frame 376.
5. *Run time:* about 96 instructions per pixel through the three driver layers, the same per-pixel path as the
   stock blit. The largest DRAWRAW (4995 pixels) is under a third of a stock full-screen blit.

Compatibility with build 1: R1 and R2 do not overlap A1 (0x08005306), A5 (0x080247C4) or the version marker.
`tools\build1.build(stock, [A1, A5] + PATCHES)` builds; the test runs that combination.

## 7. What the test shows, and what is argued

Emulated (Unicorn): whole passes of the real main loop on a connected, idle watch: receive state machine,
parser call site, filter, dispatch, handlers, PNG decoder, blit, all three display layers, send routines and
tick with its screen handling. Host bytes enter through the firmware's RFCOMM read and leave through its write.

Replaced by Python (hardware, Bluetooth, kernel only): millisecond clock and delay, RFCOMM read/write and three
other Bluetooth-stack calls, key/touch chip (I2C), battery ADC, USB-power pin, RTC alarm queue, sleep entry.
SPI1 always reports ready.

Not emulated, therefore argued: start-up (RAM is set to what start-up leaves, plus a fabricated "connected"
state), the Bluetooth stack, interrupts, other tasks, the panel (a model of commands 0x0A, 0x05, 0x0C).

Result of `python test_rawpixel.py`: **85 of 85 checks passed**.

| Section | Shown |
|---|---|
| 1 | Seven rectangles in picture mode, host bytes arriving in 97-byte pieces: 128x39 strip, 7x5 at (33,71), 21x13 touching (127,127), single pixels at both corners, 1x128 column, the largest message (45x111). Window exact, pixels on SPI1 equal to pixels sent in order, chip select released, SPI1 back to 8-bit, reply `61 [00]` once, message consumed |
| 2 | Fifteen bad inputs: reply `61 [01]`, not one SPI1 write, mode unchanged. A valid draw still works afterwards |
| 3 | DRAWRAW as the only message, from screen off (two screen-mode values) and from the clock: one deferral, stock power-up then the rectangle, end state equal to stock given `23 [0]` + `64 [0x64]` (every RAM difference accounted for). Pass-by-pass check of the deferral. Stale message after a link drop is ignored. Four strips in one burst give a complete 128x128 picture |
| 4 | Stock DISPLAYBITMAP (16x12 palette PNG) still decodes and draws on the patched image; DRAWRAW with the same pixels gives the identical SPI stream. CLEARDISPLAY works |
| 5 | Ids 0x70, 0x08, 0x61, 0x5F: -1, nothing sent, consumed, in and out of picture mode, RAM equal to stock |
| 6 | Stock and patched images side by side over 44 host transmissions covering every accepted id except 26: identical sent bytes, display traffic, parser results, registers and all 64 kB of RAM after each one |
| 7 | Link watchdog: see section 8 |
| 8 | Seven deliberately broken variants of the routine (swapped pixel bytes, limits off by one, no length check, direction not cleared, wrong result, no deferral) are each caught |

Message 26 is left out of section 6 because its handler faults in the emulator on the unpatched image too
(a copy to an unmapped address at 0x08034A2E; the skipped start-up code presumably sets up the destination).
For 26 the hook is the same three-instruction pass-through as for every other id.

## 8. Things a host must know

- When the panel goes from dark to lit, the stock firmware sends `7 [01]` and expects `44 [07]` within 3 s,
  or it drops the link. DRAWRAW does not change that rule. The test shows all three cases: stock + DRAWRAW
  with a silent host drops the link after the picture is drawn; with one `44 [07]` it stays up; with build 1a
  (A1, A5) it stays up with no acknowledgement at all.
- From a dark watch, the reply `61 [00]` arrives only after the panel power-up.
- Result 0 means the pixels were handed to the driver. If the clip rectangle is narrowed at that moment
  (500 ms menu slide after a key press), part of the picture can be dropped, as with a stock bitmap.

## 9. Assumptions only a real watch can settle

1. The watch runs exactly this image and boots with the two changed pages (no image checksum was found in the
   notes; the build-1 marker flash settles this).
2. Colours: DRAWRAW passes each word to the panel unchanged, as the blit does. That standard RGB565 gives the
   right colours rests on the stock PNG path producing standard RGB565, which the emulator shows; a red, green
   and blue strip on the real panel confirms it.
3. The first picture after a dark panel: the draw follows the stock power-up within the same loop pass. The
   stock clock draw does the same, but whether the first frame is visible without a flash was not observable.
4. Real interrupts and other tasks during a 4995-pixel SPI burst. Same exposure as the stock blit; not emulated.
5. Bluetooth behaviour with four back-to-back 10000-byte messages (flow control while the watch draws) and
   the achievable frame rate.
6. The real state at connect. The test starts from a fabricated connected-idle state; on the watch the screen
   may be lit at connect, in which case old content stays around the first rectangle.
7. Sleep and sniff handling (stubbed) while a deferred message waits for one extra pass. The stock loop passes
   through the same state once per message, so no new state is created, but it was not exercised.
8. In the emulator, stock `23 [0]` then `64 [0x64]` from a dark panel with screen mode 0x61 takes display state
   0 -> 8 -> 9 and never runs the power-up routine, while DRAWRAW takes 0 -> 9 and does. Whether that difference
   is visible on the watch is unknown.
9. The meaning of the side stores copied from the `23 [0]` handler (0x2000F0A0, 0x2000F20C, 0x2000F11C,
   0x2000F27C, 0x2000F262, 0x2000FFA0) is not fully known; they are copied, and RAM equality with the stock
   path is shown, but only on the emulated paths.
10. Writing pixels while the panel supply is off (`64 [0x60]` then DRAWRAW) is what stock message 19 also does;
    that the picture is there when the screen is switched back on was not tested.

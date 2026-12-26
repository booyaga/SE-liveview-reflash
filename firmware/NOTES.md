# LiveView MN800 firmware notes

Stock dump (2026-12-25): `stock/firmware_20261225-214247_a.bin` (0x08003000, 249,856 bytes) and
`stock/boot_20261225-214247_a.bin` (0x08000000, 12,288 bytes). Each was read twice; both pairs match.
Version string: `SWID:1243-1288SWRV:1.0.A.0.16` (reports 0.0.6 over Bluetooth). Byte-identical to the
image in `reference/LiveView-Firmware/disassembly/liveview.txt` except per-device data.

## Layout
- 0x08000000 bootloader, ST DfuSe. Map string: `/0x08000000/06*002Ka,122*002Kg` (12 kB read-only, 244 kB writable).
  Stock bootloader "goes deaf" on USB (device still listed, every request fails with a pipe error): its update-mode
loop (0x08001682) watches only PC6, the USB-power sense line. A blip on PC6 makes it run its whole USB set-up again
(0x0800163C) with the pull-up left on, so the PC keeps using an address the watch forgot. Fix: replug the cable, no
buttons (confirmed 2026-12-25: it answered at once and three write passes then ran clean). Keep the watch still
while it is in update mode. The earlier "hangs when idle / when suspended" explanation was wrong.
- 0x08003000 application vector table; reset 0x08035801; code ends about 0x08035B34.
- The image ends at 0x08035B34 (code, then strings and PNG resources before it). 0x08035B34..0x0803E7FF is erased
  flash: 36 kB free. (An earlier note here said "4 kB free"; that was wrong.)
- 0x0803E800: `BDADDRESS:<12 hex digits>`, `S/N:<serial>` (per-device page; keep when flashing). This watch's
  values are in its dump and deliberately not written here.
- Bluetooth controller: ST STLC2500 (patch blob string at 0x0800926C). Stack has its own RFCOMM mux.
- Factory test mode strings near 0x080354D8 ("ALL TESTS OK", "Touch UP", "Check buzzer", "BT test").
- Image resources are ordinary PNGs (Paint.NET / Adobe ImageReady), so the decoder handles real-world PNGs.

## Protocol code (addresses in the stock image)
- 0x08024340 parse incoming message (r0 = buffer, r1 = length). Accepted ids: 1, 3, 5, 7, 10, 12, 13, 15, 19, 21,
  23, 26, 28, 30, 33, 36, 39, 40, 42, 44, 64, 66, 68, 0xFF. Ids 10, 12, 13, 15 and 0xFF are undocumented.
  Anything else (including 8) returns -1 but still counts as activity.
- 0x080247B4 send a message that expects an ACK; pending-ACK table at 0x2000EFE4 (19 entries).
- 0x08024890 / 0x080248C8 / 0x080248F6 send helpers (id in r0).
- 0x0800483C drop the link (closes channel 0x2000FF7C, clears the pending table). Callers:
  - 0x08005308: timer 0x2000F148 >= 3001 ms while flag 0x2000F25F == 0
  - 0x08015D92: counter 0x2000F283 reaches 11 (500 ms timer armed just before; not yet understood)
  - 0x0801D07E: RSSI-style check using the settings bytes below
- 0x08004AE0 main state machine (very large); 0x0801D028 periodic tick (r5 = elapsed ms).
- Settings structure 0x2000F0AC, 5 bytes, copied from a host message (matches SETMENUSETTINGS, id 36):
  [0] vibration time, [1] font size, [2] initial menu item, [3] a threshold compared against a signed
  value at 0x2000F0A5, [4] x128 ms loaded into timer 0x2000F178. Bytes 3 and 4 are undocumented.
- 0x2000F124: sleep hold-off counter. 0x2000F254 bit 1: connected.

## Observed behaviour (stock)
- Link dies about 11 s after the last display update unless message 8 is sent every 3 s.
- Screen mode (id 64) persists; byte 100 works, values with bit 0 set leave the screen dark.
- DISPLAYBITMAP after SETMENUSIZE(0) draws a "!" placeholder for my PNGs (format not yet solved).

## Static analysis results (2026-12-25, untested on the watch unless noted)
Detailed findings with proving addresses: `analysis/protocol/`, `analysis/linkdrop/`, `analysis/png/`,
`analysis/hardware/` (each has FINDINGS.md).

Flashing safety rules (from the bootloader code):
- The bootloader does NOT range-check erase/write addresses; only reads are checked. A flashing tool must
  itself refuse anything outside 0x08003000..0x0803E7FF. Never touch 0x08000000..0x08002FFF.
- Keep 0x0803E800 (BD address, serial) and 0x0803F000 (factory record; non-zero first word = factory test
  runs at every boot). Bond page is 0x08003800.
- An erased/invalid app (first word not a RAM address) makes the bootloader enter DFU unconditionally.
  After a watchdog reset the bootloader jumps to the app without checking buttons.
- Holding both buttons ~2 s while the app starts erases the bond page.

Key behaviour:
- Link drop = ACK watchdog at 0x08005308: after the watch sends anything expecting an ACK, the host must send
  44[id] and then some non-44 message within 3 s. Message 8 or 10 is a harmless follow-up; message 1 re-arms
  the watchdog because its reply expects an ACK. (The measured ~11 s is not fully explained by this.)
- Message 7 from the host with byte N holds the screen on for N seconds (max 255). Dim at 5 s, off at 20 s idle.
- Message 64: bit 0 = auto; with bit 0 clear the auto timers are off (why 100 works and 99/101 go dark).
- Message 68 returns the SWID version string as message 69.
- DISPLAYBITMAP: decoded size must be <= 19608 bytes, whole message <= 10000 bytes, else a built-in 48x48 "!"
  is drawn. Use an 8-bit palette PNG for 128x128, or RGB strips of <= 50 rows. Encoder: `analysis/png/lv_png.py`.
- NAVIGATION (29) carries button/touch presses and long presses; double press is dead code.
- Hardware: Bluetooth STLC2500 on SPI2 (CS PB12, IRQ PB8, reset PC4); OLED on SPI1; buttons, touch and the
  power latch are one I2C chip at 0x2C (IRQ PC13); LEDs PA1/PB5/PA9; vibrator PC0; PC6 low = USB power.

## Confirmed on the real watch (2026-12-25, stock firmware, over COM4 with `tools/lv.py`)
- ACK rule: answering every watch message with 44[id] then message 10 kept the link up for 90 s with no other
  traffic. The watch sends nothing between screen changes, so no periodic keep-alive is needed.
- Message 68 -> 69 `SWID:1243-1288SWRV:1.0.A.0.16`.
- Panel only: full brightness ~5 s, dim until ~20 s, off ~22 s (watch then sends 7 [00]).
- Message 7 [60]: full brightness ~40 s, dim, off at ~57 s. So hold N = full for about N-20 s; re-send to extend.
- Bitmap mode: SETMENUSIZE(0) leaves the screen OFF and screen mode read back as 0x61; send 64 [100] to light it.
  128x128 palette PNG (1.6 kB) drawn in 0.25 s; RGB gradient as 3 strips in 0.45 s. Both displayed correctly.
- Navigation in bitmap mode: touch up/down/left/right and the right button arrive as 29 with codes 1/4/7/10/13,
  item 0, menu 10. Short power press is not sent as navigation; the watch sends 7 [00] / 7 [01] (screen off/on).
  Held touch: the short code arrives at once (sometimes twice), then from ~1 s the long code (2/5/8/11) repeats
  about every 0.4-0.5 s until release. A host wanting one "long press" must de-duplicate the repeats.
  Right-button hold (code 14 per the code) has not been observed yet.

## Build 1 (patched stock) - state on 2026-12-25
- Free flash: 0x08035B34..0x0803E7FF is all 0xFF (36,044 bytes) inside the safe range, plus 1,127 bytes at
  0x08003399. The earlier "about 4 kB free" was wrong (that is the space after the device pages).
- Two copies of the SWID string: 0x08004000 (the bootloader has a literal pointing at it; left alone) and
  0x08035634 (what message 68 sends; the marker patch changes this one).
- Patches so far (`tools/build1.py`, outputs in `firmware/build1/`):
  - M  0x0803564B "A.0.16" -> "C.0.00" (variant marker) or "C.0.01" (variant 1a)
  - A1 0x08005306 `01 D3` -> `01 E0`: never reach drop_link from the 3 s ACK watchdog
  - A5 0x080247C4 `22 D1` -> `22 E0`: send_raw never registers a pending ACK (table of 20 would fill and then
    block all sends for a host that never ACKs) and never re-arms the timer
- `tools/emu_check.py` runs those routines in Unicorn for stock and each build; stock reproduces the drop and
  the 20-message limit, 1a shows neither. `tools/rude_host_test.py` is the same test on the real watch:
  stock = "Write timeout" after the silent period (measured), reachable again 2 s later.
- Screen needs no patch in picture mode: 64 [0x60] off, [0x62] dim, [0x64] full, and it stays on with no hold
  message (75 s measured). Bits 5-7 ("dim level") made no visible difference.
- A host stall of more than 3 s (for example a blocking camera call) is enough to lose a stock link.
- Not patched yet, ideas: pairing-mode power-off after 180 s only when not on external power (hook 0x0800533A,
  power check 0x08033FE4); picture mode as the default on connect; a raw-pixel message.
- The dump's pairing page was empty (`00 00 00 00 FF..`); at the DFU session on 2026-12-25 23:48 its first word
  read 1 (one stored device), so the watch wrote its bond record after the dump. The flasher leaves that page alone. The watch was still reachable after 45 min idle on USB power.

## Flasher (reviewed 2026-12-25; first real writes 2026-12-25 23:48)
First writes on the watch: marker -> stock -> marker, each pass 6.6 s / 1142 USB requests, every page and the whole
area verified, bootloader and per-watch pages unchanged, then `--leave` (the USB device disappears; the watch needs
its power button to start). Whole-flash backups from before each pass are in `firmware/backups/`.
`tools/dfuse_flash.py` starts over by itself after a USB dropout (up to 6 times) and names the failing request.
`tools/version_check.py` asks the running watch for its version over Bluetooth.
After the power button was pressed the running watch answered `SWID:1243-1288SWRV:1.0.C.0.00` (marker image), kept
its pairing with the PC, and a normal 20 s session (panel text, vibrate, screen hold) worked as on stock.

### Build 1a on the watch (2026-12-25 23:54, `build1/liveview_1a.bin`, patches M + A1 + A5)
- Running watch answers `SWID:1243-1288SWRV:1.0.C.0.01`; pairing kept.
- `tools/rude_host_test.py`: nothing acknowledged, 8 s silence, link still up (stock: link gone after 3 s).
- 120 s of complete PC silence after a normal session, including an unanswered `devicestatus 00` when the screen
  went off at 23 s: link still up, version and panel answered afterwards. Panel text and vibrate work as on stock.
- With nothing acknowledged the watch repeats its time request (38) once after 6 s; harmless.
- Reconnecting straight after closing the port is unreliable (gap 0–0.5 s: open takes 7–20 s, fails, or the first
  request gets no answer; gap 1–2 s: works but the open takes 6–8 s; gap 4 s: opens in 2–3 s). Same after polite
  and rude sessions, so probably link teardown and not the patch; not compared against stock. Leave 4 s or more
  between connections, or keep the port open.

### Build 1b ON THE WATCH since 2026-12-26 00:12 (4 pages rewritten in 8.8 s, verified; backup of 1a in `backups/`)
- Running watch answers `SWID:1243-1288SWRV:1.0.C.0.02`; pairing kept.
- Raw-pixel message confirmed on the panel (`tools/rawpixel_demo.py`): full screen in 4 messages in 1.14 s, all
  results 0; a rectangle sticking out is refused (result 1); 28 separate 16x16 updates in 3.76 s (0.13 s each,
  mostly the wait for each reply). One message was enough to light the screen from a fresh connection.
- Colour order confirmed by webcam at manual exposure -8: red, green and blue bars each strongest in their own
  channel. Photos: `analysis/rawpixel_first.png` (auto exposure, bright bars clipped), `analysis/rawpixel_bars_exp8.png`.
- This watch's OLED has aged (owner's observation, 2026-12-26): colours and brightness are off, white reads bluish.
  Judge colour tests on it by channel order, not by shade or brightness.
- The link survived several seconds of blocking camera calls in the same session (this lost the link on stock).

### Build 1b as built: `build1/liveview_1b.bin`, version 1.0.C.0.02
1a plus two additions, 289 bytes different from stock, pages 0x8005000, 0x8005800, 0x8024000, 0x8035000, 0x8035800.
- R1/R2 raw-pixel message 0x60 (design, proofs and limits: `analysis/rawpixel/FINDINGS.md`; source `rawpixel.s`).
  Payload x, y, w, h, then w*h RGB565 pixels high byte first; at most 4995 pixels per message; reply 0x61 [0] drawn,
  [1] refused. The first one switches to picture mode with the screen on. R2 retargets the parser's only call
  (0x0800591C); R1 is 256 bytes at 0x08035B40. My own checks: single caller confirmed, the picture-mode flag has
  exactly the five references the design lists, disassembly read against the source, helper 0x08024204 is a leaf.
- P1/P2 pairing mode no longer powers the watch off after 180 s while on USB power (P2: 0x0800532E becomes a jump
  to P1, 22 bytes at 0x08035C40, which asks the stock power check 0x08033FE4). On battery: stock behaviour.
  Flag 0x2000F12C (1 = pairing mode), start time 0x2000F134, both set at 0x08005026.
- Checks: `tools/test_build1b.py` 21/21 (pairing timeout on/off USB power, 1a behaviour, raw-pixel on the complete
  image), `analysis/rawpixel/test_rawpixel.py` 85/85, `tools/emu_check.py` all builds pass.
- To try after flashing: `tools/rawpixel_demo.py` (test picture, refusal, timing of small updates).
- Only the real watch can settle: colour order, the first frame after the panel powers up, Bluetooth throughput for
  four 10 kB messages, pairing mode beyond 180 s (needs the pairing removed to test).

Independent review against the bootloader code: `analysis/flasher_review/REVIEW.md`. Facts that shape the tool:
- GETSTATUS runs a pending download (in its status stage). Never start with GETSTATUS: ABORT first, inspect with
  GETSTATE (no side effects). ABORT is ignored in dfuDNBUSY; CLRSTATUS twice gets out without running it.
- Flash errors are never reported (bStatus stays 0) and are sticky until the MCU restarts. Read-back is the only check.
- Words are programmed in ascending order, so the word at 0x08003000 (all the bootloader checks) must be written
  on its own, last: page 0 is written with that word blank, the whole area verified, then 4 bytes committed.
- Erase also moves the address pointer. Block 1 and unknown commands are silently ignored. A 4-byte block programs
  exactly one word.
- A vendor ".dfu stream" mode (block 0 longer than 0x11C bytes starting "DfuSe\x01") erases the whole application
  area and swallows every later download until it completes or the MCU restarts. Our tools cannot enter it.
- dfu-util with the 0x3D000-byte dump would erase the per-watch pages (the descriptor string calls them writable).
- `tools/bootloader_model.py` is the reviewer's model of the bootloader written from its code;
  `tools/test_dfuse_flash.py` runs the flasher against it (power loss at every flash step, USB failure at every
  request, pending downloads, sticky errors, stream mode, wrong bootloader): 19/19 pass.

## Claude status display (2026-12-26, needs build 1b)
- `liveview_daemon.py` keeps COM4 open, listens on 127.0.0.1:8765 and draws the most urgent state of all Claude
  sessions with message 0x60: needs you > working > done > idle (idle = screen off, 64 [0x60]). Only changed 8x8
  tiles are sent. `--set STATE` sets a state by hand, `--preview DIR` writes the screens as PNGs, GET /status.
- `claude-hooks.json`: Claude Code http hooks that POST each event to /hook; `install_hooks.py` merges them into a
  settings file (`--check`, `--remove`). `tools/test_daemon.py`: 15 checks with a stand-in watch, no hardware.
- Confirmed on the watch: all three screens, by hand and through POST /hook; screen off and back on. The picture
  memory survives 20 s of screen off, and drawing while the screen is off works (the unchanged title was still
  there when the screen came back), so nothing is redrawn after 64 [0x64].
- Message 68 is used as a keep-alive after 30 s of silence; message 1 at the start makes the watch ask the time.
- On this watch the top rows of the panel are much brighter than the middle and bottom, so the state sits on top.
- Not tried on the watch yet: button presses in this mode (the daemon shows a clock card for 8 s on any button and
  treats 7 [00] / 7 [01] as the power button switching the screen), a link lost in mid-run, the vibration itself
  (the messages are sent; nobody was at the watch to feel them).
- Claude Code facts used: http hooks POST the event JSON, an empty 200 answer means "no decision"; SessionStart
  cannot be an http hook; a user interrupt fires Interrupt, not Stop; PermissionRequest fires when a permission
  dialog would show, and nothing fires when the user answers it, so "needs you" lasts until that tool finishes.

## Tools
- `tools/dfuse_flash.py` guarded flasher (dry run by default).
- `tools/lv.py` host link class (ACK rule, time reply, navigation reply, panel encoder).
- `tools/dfuse_dump.py [--wait]` read-only dump. `tools/fw.py` disassembly queries (str, xref, callers, dis, func, imm).

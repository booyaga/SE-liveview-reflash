# LiveView MN800 stock-firmware protocol — static analysis

Image `firmware_20261225-214247_a.bin` @ 0x08003000. All addresses are in that image.
"Proven" = read directly from the listed instructions. "Inferred" = reasoned from context.
Public names come from `reference/adq/liveview/LiveViewMessages.py`.

## 1. Wire framing (proven, 0x08024340)

Every host→watch message: `id(1) | 0x04 | len(4, big-endian) | payload[len]`.

Parser `0x08024340(buf=r0, len=r1)`:
- `len >= 6` else return -1 (0x08024348).
- `buf[1] == 0x04` else -1 (0x08024354). This header-length byte **must** be 4.
- `0x08024204` reads the 4-byte **big-endian** length at `buf[2..5]` into r5 (= total payload bytes expected incl. the 6-byte header region used as base); require `len >= r5` else -1 (0x08024368).
- Raw message is copied to **0x200007D4**; parsed scalar fields go to the struct at **0x2000EEE0**.
- Returns the message id (`buf[0]`) on success, -1 on reject. The main loop reads it at 0x0800591c and dispatches.

ACK handling is inside the parser (0x08024372): if `id == 0x2C` (44, MSG_ACK) it walks the 19-entry pending-ACK table at **0x2000EFE4** looking for `buf[6]` (the acked id), clears that slot, zeroes the ack timer 0x2000F148, and returns -1 (an ACK is never dispatched). For any non-ACK accepted message, if the pending table is completely empty it sets flag **0x2000F25F = 1** (0x080243D2) ("nothing outstanding").

## 2. Accepted ids and where the payload goes (proven)

The switch at 0x080243DA routes each id to a payload decoder; "simple" ids only store the id and leave payload at 0x200007D4+6 for the state machine.

| id | dec | decoder @ | payload parsed into |
|----|-----|-----------|---------------------|
| 1,7,10,13,15,21,23,36,39,0xFF | 1,7,10,13,15,21,23,36,39,255 | 0x0802479E | none (id only; SM reads raw buf) |
| 5,12,26,33 | 5,12,26,33 | 0x080245B2 | full "UI panel" struct → 0x2000EEE0 |
| 19 | 19 | 0x08024460 | bitmap header → 0x2000EEE0 |
| 28 | 28 | 0x080244BE | full UI struct (variant) → 0x2000EEE0 |
| 30 | 30 | 0x08024490 | result byte → 0x2000FFA0 |
| 40 | 40 | 0x080246DC | 3×u16 (colour,delay,on) |
| 42 | 42 | 0x0802474A | 2×u16 (delay,on) |
| 64 | 64 | 0x080246C0 | 1 byte → 0x2000FFA8 |
| 66 | 66 | 0x080246D0 | none |
| 68 | 68 | 0x080244B0 | none |
| 44 | 44 | (ACK, handled above) | — |

Anything else → -1 (0x08024798). Note the NOTES claim "8 returns -1": correct, 8 is not in the switch.

### 2a. Simple-id payload layouts (parsed by the state machine, not the parser)
- **DISPLAYTEXT (3)**, **DISPLAYPANEL (5)**: see UI struct §3.
- **DEVICESTATUS (7)** — SM 0x08005B48: `payload[0]` (= raw buf[6]) is **seconds**; watch stores `buf[6] * 1000` into **0x2000F144** (the display/idle timeout in ms) and replies DEVICESTATUS_ACK (8). This is why id 7 is accepted *from the host*: the host uses it to set the screen-timeout. (The watch also *sends* id 7 itself — see §5.)
- **GETTIME_RESP (39)** — SM 0x08005A50: `buf[6..9]` big-endian = epoch time → RTC via 0x8028D90; `buf[0xA]` = "not 24-hour" flag → 0x2000FF74; bumps keep-awake counter 0x2000F124.
- **SETMENUSETTINGS (36)** — SM 0x08005A18: copies up to 5 bytes from `buf[6..]` (0x200007DA) into the settings struct **0x2000F0AC** (truncates to 5). Fields confirmed in §6.
- **NAVIGATION_RESP (30)** — parser 0x08024490: signed `buf[6]` (host's result, e.g. RESULT_EXIT) → 0x2000FFA0; if non-zero, clears timer 0x2000F20C. Consumed by the nav sender (§5).
- **10, 12, 15, 13, 0xFF**: see §4.

## 3. The shared "UI panel" struct (proven, decoder 0x080245B2 → 0x2000EEE0)

Used by DISPLAYPANEL(5), id 12, GETMENUITEM_RESP(26), SETSTATUSBAR(33); the big-endian layout matches `EncodeDisplayPanel`/`EncodeGetMenuItemResponse`:

| off in payload | field | → EEE0 |
|---|---|---|
| 0 | flag byte (isAlertItem etc.) | +0 |
| 1..2 | u16 count A | +2 |
| 3..4 | u16 unreadCount | +4 |
| 5..6 | u16 index | +6 |
| 7 | id byte (e.g. 80 for panel) | +8 |
| 8 | plaintext(0)/bitmap(1) flag | +0x29 |
| 9..10 | u16 len(string1) | +0xA ; ptr +0xC |
| … | u16 len(string2); ptr | +0x10 / +0x14 |
| … | u16 len(string3); ptr | +0x18 / +0x1C |
| … | trailing byte | +0x28 |
| … | remaining bytes = bitmap: len +0x20, ptr +0x24 |

GETALERT_RESP(28, decoder 0x080244BE) is the same idea but with an extra length prefix on the bitmap (4-byte) matching `EncodeGetAlertResponse`; SM handler 0x08005E12 copies the three strings into work buffers at 0x20004AB0 / 0x200042DC and renders the alert.

**DISPLAYBITMAP (19)** decoder 0x08024460: `buf[6]`=x→EEE0+2, `buf[7]`=y→EEE0+4, `buf[8]`=flag→EEE0+0x29 (the "byte 2 is important" value), bitmap ptr=buf+9→EEE0+0x24, bitmap len=`total-9`→EEE0+0x20. Matches `EncodeDisplayBitmap(x,y,1)+bitmap`.

## 4. The undocumented ids

- **10 (0x0A)** — accepted, returns id, **no SM handler** (not in either dispatch chain at 0x08005928 / 0x080059CA). Pure keep-alive/activity ping. Watch does nothing and sends nothing.
- **12 (0x0C)** — accepted and **fully parsed as a UI-panel struct** (0x080245B2), but **no SM handler** reads it. Effectively a no-op/alias of DISPLAYPANEL whose result is discarded. (Inferred: dead/leftover case.)
- **13 (0x0D)** — SM 0x08005B6E: replies with **id 14 (0x0E, undocumented ACK)**, timestamps 0x2000F154, then a state handshake on flag byte **0x2000FFA4**: if bit0 set and `buf[7]==3`, store `buf[8]`→0x2000F275; otherwise toggles 0x2000FFA4 bits 0/1 (values 0 and 2) and, for a `buf[8]==0x0D` sub-case, rewrites bits. **Inferred**: a display/notification acknowledge-and-mode handshake tied to the 0x2000FFA4 brightness/alert flag word. Exact external meaning not determined.
- **15 (0x0F)** — SM 0x08005AB0: requires `buf[5]!=0`; builds a 32-bit value from `buf[7]`-indexed bytes `[8..B]` (big-endian) and passes it to 0x8028D90 (same routine GETTIME uses to set the RTC), then if `1 <= buf[7] <= 9` copies 5 bytes from 0x200007DC into table **0x2000FF4C[buf[7]]** and clears 0x2000F20C. **Inferred**: sets an indexed timer/clock-related slot (likely per-item alarm/countdown data). Not certain.
- **0xFF (255)** — SM 0x08005B66 → `0x080041E8`: writes halfword **2** into 0x2000F034+2 and calls the scheduler 0x80342D0. **Inferred**: posts internal event code 2 (a soft "re-init / redraw / wake" signal; the DISPLAYPANEL path uses the same routine). No reply, no payload used.
- **7** accepted from host: see §2a (sets screen timeout). 
- **68 (0x44)** — parser 0x080244B0: no payload; immediately replies **id 69 (0x45)** carrying the 29-byte string at 0x08035634 `"SWID:1243-1288SWRV:1.0.A.0.16"` (helper 0x08024890). An undocumented "get firmware version" request. Proven.

## 5. Messages the WATCH sends (proven)

Send helpers: header+id via 0x0802422E, payload via 0x08024254, flush via 0x080247B4.
- `0x080248F6(id)` — send **without** ACK registration (used for ACKs/RESPs).
- `0x080248C8(id)` — send **and register** for ACK in table 0x2000EFE4.
- `0x08024890(id,ptr,len,flag)` — send arbitrary buffer.
- `0x080247B4` adds the id to the pending-ACK table and clears flag 0x2000F25F / timer 0x2000F148; if the RFCOMM channel 0x2000FF7C is -1 it no-ops.

| id | dec | name | sent from | when / payload |
|----|-----|------|-----------|----------------|
| 2 | 2 | GETCAPS_RESP | 0x08005C18 | reply to GETCAPS(1). 10-byte caps + version string (see §7) |
| 4 | 4 | DISPLAYTEXT_ACK | 0x08006008 | reply to DISPLAYTEXT(3) |
| 6 | 6 | DISPLAYPANEL_ACK | 0x0800627E | reply to DISPLAYPANEL(5) |
| 7 | 7 | DEVICESTATUS | 0x0801D336/3D8/40C/498 | on screen-state change; payload byte = 1(ON)/0(OFF)/2(MENU). Gated by connected bit (0x2000F254 bit1) |
| 8 | 8 | DEVICESTATUS_ACK | 0x08005B5E | reply to DEVICESTATUS(7) |
| 14 | 14 | (undoc ACK) | 0x08005B72 | reply to id 13 |
| 20 | 20 | DISPLAYBITMAP_ACK | 0x08005958 | reply to DISPLAYBITMAP(19) — only in menu-size-0 mode |
| 22 | 22 | CLEARDISPLAY_ACK | 0x080059BE | reply to CLEARDISPLAY(21) — only in menu-size-0 mode |
| 27 | 27 | GETALERT | 0x080249F4 (callers in 0x08015C8C) | watch asks host for an alert's content |
| 29 | 29 | NAVIGATION | 0x08024924 (callers 0x08015A30/0x08015C8C) | **button/touch event**; payload `0,3,nav,menuItemId,menuId` (see §8). Only sent if 0x2000FFA0 != -2 |
| 34 | 34 | SETSTATUSBAR_ACK | 0x08005E0C | reply to SETSTATUSBAR(33) |
| 38 | 38 | GETTIME | 0x080052EC | keep-alive: every ~5 s when connected (timer 0x2000F14C ≥ 0x1389) |
| 35 | 35 | GETMENUITEMS | 0x080159F2 (and 0x08006094 after SETMENUSIZE≠0) | watch asks host for the menu |
| 41 | 41 | SETLED_ACK | 0x080246DC | reply to SETLED(40) |
| 43 | 43 | SETVIBRATE_ACK | 0x0802474A | reply to SETVIBRATE(42) |
| 67 | 67 | GETSCREENMODE_RESP | 0x080246D0 | reply to GETSCREENMODE(66); payload = stored 0x2000FFA8 byte |
| 69 | 69 | (undoc version resp) | 0x080244B8 | reply to id 68; the SWID string |

## 6. SETLED / SETVIBRATE (proven, handled entirely in the parser)
- **SETLED (40)**: payload = u16 colour `0x80246DC`, u16 delay, u16 on-time (all big-endian). `0x080242EC(colour,delay,on)` → PWM scheduler 0x8028AC0. Replies 41. (Public packs colour as `((r&0x31)<<10)|((g&0x31)<<5)|(b&0x31)`.)
- **SETVIBRATE (42)**: payload = u16 delay, u16 on-time. `0x0802431C(on,delay)` → 0x8028AC0. Replies 43.

## 7. GETCAPS_RESP contents (proven, 0x08005C18, struct at 0x20002EE4)
width=0x80(128), height=0x80(128), statusBarW=0x13(19), statusBarH=0x13, viewW=0x30(48), viewH=0x30, announceW=0x13, announceH=0x13, textChunkSize=0x32(50), idleTimer=0. Followed by the length-prefixed software-version string read from 0x2000FF58.

## 8. Buttons / clicks (proven)
Yes, the watch registers and reports input. Button/touch events are sent as **NAVIGATION (id 29)** by 0x08024924, built in 0x08015A30 / 0x08015C8C (the input/menu layer). Payload bytes `[0]=0, [1]=3, [2]=nav code, [3]=menuItemId, [4]=menuId(10 menu / 20 alert)`. Per the public decoder, nav code 1..15 encodes (action,type): action = (nav-1)%3 (Press/Long/Double), type = (nav-1)/3 (Up/Down/Left/Right/Select); nav 32 = MenuSelect. The host must reply NAVIGATION_RESP (30) with a RESULT_* code (stored to 0x2000FFA0). Long-press/double-press are therefore distinguishable at the host.

## 9. Screen-on / timeout / brightness levers (the practical answer)

- **Host-set idle timeout**: DEVICESTATUS (id 7) payload byte = seconds → `0x2000F144 = sec*1000` ms (0x08005B48). The tick 0x0801D028 (0x0801D20E) counts activity time 0x2000F120 against this; the screen dims/blanks when it elapses. Send id 7 with a large value (max effective 25000 ms, capped at const 0x61A8) to lengthen on-time, or drive activity to keep it awake.
- **Brightness / auto-dim**: SETSCREENMODE (id 64) stores one byte to **0x2000FFA8** (0x080246C0). Public layout: `byte = (brightness<<1) | auto`; brightness 48/49/50 = off/dim/max (`BRIGHTNESS_*` are the ASCII of '0'/'1'/'2' → raw values 0/1/2 after shift). The SM (0x080051E0–0x080062FC) and tick read 0x2000FFA8 to drive the backlight; GETSCREENMODE (66) echoes it back as id 67. **These two messages only take effect in menu-size-0 (direct-draw) mode** (NOTES; the public code comments agree).
- **Keep-awake counter 0x2000F124**: bumped by +100 each tick when connected and idle-of-acks (0x0801D750 via 0x0801D1D6), and by GETTIME_RESP. Floor of 10 enforced at 0x0801D1B0.
- **Link keep-alive / drop**: when connected (0x2000F254 bit1) and no outstanding ACK (0x2000F25F≠0), the watch sends GETTIME every ≥5001 ms and resets 0x2000F14C (0x080052EC). When an ACK *is* outstanding, if ack timer 0x2000F148 ≥ 3001 ms (0xBB9) it drops the link via 0x0800483C (0x08005308). So the host must ACK promptly and the ~5 s GETTIME cadence (or any traffic) keeps the channel alive. Two other drop paths exist (0x08015D92 counter, 0x0801D07E RSSI/threshold using settings byte[3]).

## 10. SETMENUSIZE (id 23) and the mode flag 0x2000F250 (proven, 0x0800600E)
- `buf[6]` = menu item count → 0x2000F27E.
- **If count == 0**: sets **0x2000F250 = 1** and 0x2000F262 = 1, clears 0x2000FFA0. In this mode the sub-dispatch at 0x08005928 activates, so **DISPLAYBITMAP(19) draws** (ACK 20) and **CLEARDISPLAY(21) clears** (ACK 22). This is the "direct canvas" mode the public notes require before bitmap/clear/screenmode work.
- **If count != 0**: clears 0x2000F250, clears 0x2000FFA4 bit3, and calls 0x080159D0 → sends **GETMENUITEMS (35)** to pull the menu from the host.
- SETMENUSIZE is never ACKed (consistent with the public comment).

## 11. Settings struct 0x2000F0AC (proven, from SETMENUSETTINGS id 36)
`[0]` vibration time (×50/2 ms, used at 0x08005FF2), `[1]` font size (stored, unused in draw paths observed), `[2]` initial menu item (→0x2000F204 if < menu count), `[3]` RSSI/link threshold compared against signed 0x2000F0A4/A5 in the tick (0x0801D048 → link drop 0x0800483C), `[4]` ×128 ms → vibration/animation timer 0x2000F178 (0x0801D098). Bytes 3,4 are the undocumented ones.

## 12. Key RAM map
| addr | meaning |
|---|---|
| 0x200007D4 | raw incoming message |
| 0x2000EEE0 | parsed-field struct |
| 0x2000EFE4 | 19-entry pending-ACK table |
| 0x2000F0AC | 5-byte settings (id 36) |
| 0x2000F120 | ms since last display activity |
| 0x2000F124 | keep-awake / sleep hold-off counter |
| 0x2000F144 | host-set screen timeout (ms) |
| 0x2000F148 | outstanding-ACK timer (drop at 3001 ms) |
| 0x2000F14C | GETTIME keep-alive timer (fire at 5001 ms) |
| 0x2000F178 | vibration/animation timer (settings[4]×128) |
| 0x2000F250 | direct-draw mode (SETMENUSIZE 0) |
| 0x2000F254 bit1 | connected |
| 0x2000F25F | no outstanding ACKs |
| 0x2000F27E | menu item count |
| 0x2000FFA0 | last NAVIGATION_RESP result (−2 = idle) |
| 0x2000FFA4 | display/brightness/alert flag word |
| 0x2000FFA8 | screen mode byte (SETSCREENMODE 64) |

## 13. Not determined
- Exact external semantics of ids 13 (+ack 14) and 15, and the bit meanings of 0x2000FFA4.
- Whether id 0xFF has any host-visible effect beyond the internal event.
- The PNG/bitmap pixel format expected by DISPLAYBITMAP (separate decoder, not analysed here).

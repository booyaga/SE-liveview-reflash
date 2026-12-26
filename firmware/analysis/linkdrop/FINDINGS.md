# LiveView MN800 stock firmware: link drop, screen, sleep, connectability

Static analysis only of `stock/firmware_20261225-214247_a.bin` (base 0x08003000). Nothing here was run on
hardware; the patches are verified only by re-disassembling the patched bytes.

Labels: **[P]** = read directly from the code at the address given. **[I]** = inference. **[?]** = not determined.

Files in this folder: `pc.py` (condensed listing generator: merges literal loads, applies `syms.txt` names),
`bytes.py` (bytes at an address), `syms.txt` (working names), and annotated listings
`main_task_08004AE0.txt`, `tick_0801D028.txt`, `drop_link_0800483C.txt`, `power_mgmt_08026BE0.txt`,
`parse_send_08024340.txt`, `gap_event_cb_080064EC.txt`.

## 0. Names used below

| Address | Name | Meaning |
|---|---|---|
| 0x2000F254 | `link` | bit0 = ACL up (set in GAP events 4/6/0x0A, cleared in 5), bit1 = RFCOMM channel open (0x08029424 / 0x0802945C) |
| 0x2000EFE4 | `pending_ack[20]` | ids of watch messages still waiting for a host ACK |
| 0x2000F25F | `ack_idle` | 1 = nothing outstanding; 0 = waiting for the host |
| 0x2000F148 | `ack_timer` | ms accumulated while `ack_idle == 0` |
| 0x2000F260 | `sniff_pending` | -1 while a sniff/unsniff request waits for its mode-change event |
| 0x2000FFA4 / A5 | `disp` / `disp_prev` | bit0 = host content (menu / panel), bit1 = clock, bit2 = dimmed, bit3 = host screen mode |
| 0x2000FFA8 | `screen_mode` | byte of message 64 (section 2.2) |
| 0x2000F250 | `host_screen` | 1 after SETMENUSIZE(0) (0x0800606A) |
| 0x2000F154 / F120 | `last_activity` / `idle_ms` | `idle_ms = now - last_activity` (0x0801D1F0) |
| 0x2000F144 | `host_awake_ms` | stay-awake countdown set by host message 7 |
| 0x2000F124 | `holdoff` | ms the MCU must stay awake |
| 0x2000F140 | `sniff_holdoff` | ms before sniff may be requested |
| 0x2000F12C | `pairing_mode` | 0 = normal, 1 = pairing mode active, 2 = requested by button at boot |
| 0x2000F25E | `hc_asleep` | HCI transport sleep enabled |
| 0x2000F255 | `touch_irq` | button/touch controller interrupt pending |

Functions: 0x0800483C `drop_link`, 0x08004AE0 main task, 0x0801D028 `tick`, 0x08026BE0 `power_mgmt(flags)`,
0x08026B14 `exit_sniff`, 0x080064EC GAP event callback, 0x080293D4 RFCOMM event callback, 0x08024340 parser,
0x080247B4 `send_raw(buf, no_ack)`, 0x0801D750 `holdoff_min(ms)`, 0x08026898 power-off sequence,
0x08028AC0 add RTC alarm (h, m, s, ms, cb, arg; RTC runs at 128 Hz).

## 1. The "about 11 s" drop

### 1.1 What the code proves: the ACK watchdog

**[P]** Sending. `send_raw` (0x080247B4) with r1 == 0 ("expects ACK") stores the message id in the first free
slot of `pending_ack` (0x080247F0) and, if `ack_idle` was 1, sets `ack_idle = 0` and `ack_timer = 0`
(0x080247F8..0x0802480A). If `ack_idle` was already 0 the timer is *not* restarted.
Messages sent this way (all others are sent with r1 = 1 and expect nothing):

| id | Message | Call site |
|---|---|---|
| 2 | GETCAPS_RESP (the reply to host message 1) | 0x08005CDA |
| 7 | DEVICESTATUS: [1] screen on from off (0x0801D336), [0] screen off (0x0801D3D8, 0x0801D40C), [2] entered menu mode (0x0801D498) | via 0x080248C8 |
| 38 | GETTIME, while `ack_idle != 0` and no time is set, every 5001 ms (0x080052C6..0x080052F6, constant at 0x080052E0) | 0x080052EC |
| 29 | NAVIGATION (button events) | 0x08015C30, 0x08015F06, 0x08015F92 via 0x08024924 |
| 35 | GETMENUITEMS | 0x080159F2 |
| 27 | GETALERT | 0x0801616A.. via 0x080249F4 |

**[P]** Receiving (0x08024372..0x080243D8).
- Message 44 (0x2C) whose first payload byte equals a pending id: that slot is cleared and `ack_timer = 0`
  (0x0802439C..0x080243AA). `ack_idle` is **not** changed.
- Any other message id, known or not: if every slot is empty, `ack_idle = 1` (0x080243B2..0x080243D8).
  If any slot is still occupied nothing changes.

**[P]** Timer. `tick` adds the elapsed ms to `ack_timer` on every pass, except while `sniff_pending == -1`
(0x0801D106..0x0801D122). It is zeroed at RFCOMM open (0x08005674) together with `ack_idle = 0` (0x0800567A),
so a fresh connection starts in the "waiting" state.

**[P]** Drop. Main loop, 0x080052B2..0x08005308: if RFCOMM is up and `ack_idle == 0` and
`ack_timer >= 3001` (`movw r1,#0xbb9` at 0x08005300) then `drop_link()`.

**[P]** While RFCOMM is up and `ack_idle == 0`, `tick` calls `holdoff_min(100)` every pass (0x0801D1C2..0x0801D1D8),
so the MCU does not sleep through the 3 s.

So the rule is: **after any watch message that expects an ACK, the host has to (1) send message 44 with that
id and then (2) send one further message that is not 44, with at most 3 s between the steps.** Step 2 is what
sets `ack_idle` back to 1. The same applies to the first 3 s after RFCOMM opens (step 2 only).

### 1.2 Why message 8 helps and message 1 does not

**[P]** Message 8 is not in the parser's id list (0x080243DA..0x0802445E), so the parser returns -1 and the main
loop does nothing with it (0x08005A14 -> 0x0800639E). Its only effect is the generic one above: with an empty
table it sets `ack_idle = 1`. It produces no reply. It is a pure "I am here" marker.

**[P]** Message 1 gets the same generic effect, but its handler (0x08005C18) then sends GETCAPS_RESP with
r1 = 0 (0x08005CD4..0x08005CDA). That immediately puts id 2 in the table and sets `ack_idle = 0` again. Every
ping therefore *arms* the watchdog. If the host does not send 44[2] the entry stays, no later message can set
`ack_idle`, and the link is dropped 3.0 s after the first un-ACKed reply. If the host does send 44[2], the timer
restarts from 0 but `ack_idle` stays 0, so the link is dropped unless another non-44 message arrives within
3 s. Pings spaced more than 3 s apart kill the link; pings under 3 s apart with ACKs would not.

**[P]** Re-sending the panel works for the same reason as message 8: the reply (6) is sent with r1 = 1
(0x0800627A..0x0800627E), and the handler also resets `last_activity` (0x0800635C), which is why the screen stays lit.

### 1.3 The 11 s figure itself

**[P]** No 10 to 12 s constant exists on any link-drop path (immediates searched: only 3001, 5001, 11 retries,
RSSI). After a panel a silent watch sends nothing until the screen turns off at `idle_ms >= 20001`, when it sends
DEVICESTATUS[0]. The panel handler copies `disp` into `disp_prev` (0x08006354), so showing a panel does not
itself produce a DEVICESTATUS message; dimming at 5 s changes only bit2 and sends nothing (0x0801D380).

**[I]** The 11 s is therefore host timing + 3.0 s + teardown, most likely "last ping answered at about 5 s, its
ACK restarts the timer, drop at about 8 s, next ping at about 10 s goes unanswered". `drop_link` closes RFCOMM
first (0x080048C0), so the host should see an orderly RFCOMM disconnect about 3.0 s after its last message 44.
That is the check that would confirm this.

**[?]** If the link also dies at about 11 s with a host that sends *nothing at all* after the panel exchange and
has ACKed and followed up everything, the cause is not `drop_link`; it would have to be at controller level
(sniff / transport sleep, section 3), which this image does not let me settle. With such a host the code
predicts the link survives until DEVICESTATUS[0] at about 20 s, and after a correct ACK + message 8, indefinitely.

### 1.4 The other two callers of drop_link

**[P]** 0x08015D92, in the menu draw function 0x08015C8C. Entered when menu mode is on (`disp` bit0), the menu is
not ready (0x2000F265 == 0), no items have arrived for the current level (0x2000F208[level] != 1) and RFCOMM is
up (0x08015D04..0x08015D30). Each such entry switches the display back to the clock, sets 0x2000F27B = 1, calls
`holdoff_min(500)`, increments 0x2000F283, and at 11 (`cmp r0,#0xb` at 0x08015D8E) drops the link; otherwise it
waits 500 ms. The counter is cleared only by a successful pass (0x08015DBA) and is not cleared by a disconnect, so
it accumulates across connections. It counts *attempts to open a menu the host does not serve*, not seconds.

**[P]** 0x0801D07E, in `tick`. Active only if settings byte 3 (from host message 36) is non-zero
(0x0801D048..0x0801D050). When `rssi_timer` expires (settings byte 4 x 128 ms, 0x0801D098..0x0801D0A6) the watch
issues HCI Read_RSSI (opcode 0x1405, 0x08004ABC); when the result arrives (GAP event 0x0F, 0x08006AB0) and
`-settings[3] >= rssi`, it drops the link (0x0801D066..0x0801D07E). `drop_link` zeroes the 5 settings bytes
(0x08004894).

## 2. Complete condition list

### 2.1 Disconnect

| # | Condition | Where | Constants |
|---|---|---|---|
| D1 | ACK watchdog (1.1) | 0x08005308 | 3001 ms at 0x08005300 |
| D2 | 11 failed menu opens (1.4) | 0x08015D92 | 11 at 0x08015D8E; 500 ms at 0x08015DB0 |
| D3 | RSSI below host threshold (1.4) | 0x0801D07E | settings[3], settings[4] x 0x80 ms (0x0801D09E) |
| D4 | Power-off sequence 0x08026898 (closes RFCOMM 0x080268EE, HCI disconnect 0x08026982) | callers below | |
| D4a | button index 5 held more than 1000 ms | 0x0802BDE8..0x0802BDF2 | 0x3E8 |
| D4b | battery under 3150 mV with PC1 and PC6 both inactive | 0x08015752..0x0801575E | 0xC4E at 0x08015756 |
| D4c | pairing mode not ended after 180001 ms | 0x0800530C..0x0800533A | literal 0x0002BF21 at 0x080057A0 |
| D5 | Watchdog reboot 0x08004830 | 0x080051AE (BT stack error flags 0x2000F25C & 3), 0x08005452 (service channel could not be reopened), 0x08004876 (RSSI read stuck 31 x 50 ms inside drop_link), fault handlers 0x0802D3D4.. | |
| D6 | Boot with battery under 3200 mV and no power | 0x08004BEC..0x08004D5A | 0xC80 at 0x08004BFE |

**[P]** `drop_link` itself: flushes RX, clears settings, `ack_timer`, `pending_ack`; closes both RFCOMM channels;
deregisters the RFCOMM server (0x0800494C); `holdoff_min(2000)`; if ACL is up and a bonded device record exists
(0x2000F00C[0] != 0) forces an HCI disconnect (0x080049CE) and waits up to 100 x 64 ms; if no record exists it only
waits 1000 ms and leaves the ACL up (0x08004A28); then waits 1500 ms (0x08004A30).

### 2.2 Screen on, dim, off

All in `tick`, 0x0801D242..0x0801D4B8, skipped entirely in pairing mode (0x0801D202..0x0801D20A).

- **[P]** Auto block gate: 0x0801D00E returns 0 (block skipped) only when `disp` bit3 is set and `screen_mode`
  bit0 is 0.
- **[P]** Dim: (`disp` bit0 or bit1) and `idle_ms >= 5001` sets bit2 (0x0801D296..0x0801D2C6, constant at 0x0801D2B0).
- **[P]** Undim: bit2 and `idle_ms < 5000` clears it (0x0801D278..0x0801D294, constant at 0x0801D27E).
- **[P]** Off: bit2 and `idle_ms >= 20001` clears bits 0 to 2 (0x0801D25A..0x0801D276, constant at 0x0801D260).
- **[P]** Brightness call 0x0800FF48: 2 = full, 1 = dim, or `(screen_mode >> 5) * 15` in host screen mode
  (0x0801D348..0x0801D37C).
- **[P]** `last_activity` is refreshed by: a panel (0x0800635C), host message 13 (0x08005B7A), button activity
  (0x0802BCB4, 0x0802BFAC, 0x08015A8A), the pairing screen (0x0801D1EA). Messages 1 and 8 do not touch it.
- **[P]** Host override: host message 7 with one payload byte N sets `host_awake_ms = N * 1000` and is answered
  with message 8 (0x08005B48..0x08005B5E). While it is non-zero, `idle_ms` is replaced by
  `25000 - host_awake_ms`, or 0 if 25000 or more remain (0x0801D20E..0x0801D240, 0x61A8 at 0x0801D21E). It counts
  down at the end of every tick (0x0801D6C4..0x0801D6DC). N = 255 gives about 235 s at full brightness, dim until
  about 250 s, then off. It does not switch a dark screen on.
- **[P]** Button: index 5 short press turns the screen off from the clock (0x0802BEF0..0x0802BF00) or from the menu
  (0x0802BF72..0x0802BF84); index 4 or 5 turns it on (0x0802BEA6..0x0802BECE).
- **[P]** Link loss with host content showing falls back to the clock (0x080054BC..0x080054F0, 0x080055E6..0x08005610),
  and every pass without RFCOMM clears `host_screen` and `disp` bit3 (0x08005562..0x08005572).
- **[P]** Host screen mode (`host_screen == 1`): every main-loop pass forces `disp` from `screen_mode` bits 1-2:
  0 = off (`disp = 8`), 1 = on and dim, 2 = on full (0x080051B6..0x08005246). `screen_mode` bits: bit0 = let the
  auto dim/off timers run, bits 1-2 = state, bit3 = use the deeper off state (0x0801D5D2), bit4 = clear on panel
  (0x080062FC), bits 5-7 = dim level. With bit0 = 1 the timers write the state back into bits 1-2
  (0x08005258..0x080052B0), so the mode decays to off; this matches "values with bit 0 set leave the screen dark"
  and "100 works" (0x64 = full, timers disabled). In this mode the main loop ignores message 5 and several others
  (filter at 0x08005922..0x080059C8).
- **[P]** DEVICESTATUS is sent on these transitions only: 0x0801D336, 0x0801D3D8, 0x0801D40C, 0x0801D498.

### 2.3 MCU sleep

- **[P]** Only STOP mode is used: 0x08034D90 clears PDDS/LPDS, sets LPDS and SLEEPDEEP, then WFI; single caller
  0x08026E70. No standby entry exists. "Off" is 0x08034298, a command (value 2) written over I2C1 (0x08030448)
  followed by an endless loop. **[I]** That device is the button/touch and power controller and the command cuts power.
- **[P]** Gate in `tick` (0x0801D51A..0x0801D532): PC6 not low, `holdoff == 0`, `touch_irq == 0`. Then, if the
  screen is on, an RTC alarm is queued for the next dim/off check (5000 or 15000 ms after `last_activity`, else
  500 ms; 0x0801D548..0x0801D5B2) and `power_mgmt(8)` is called, or `power_mgmt(9)` when the screen is off.
- **[P]** Inside `power_mgmt` (0x08026D50..0x08026EE8): requires `hc_asleep != 0`, 0x2000FFA7 == 0, no unread RX
  data (0x2000F13C == 0), no touch interrupt. If ACL is up and the link is not in sniff with an interval of at
  least 0x4B0 slots (750 ms) and fewer than 10 sniff failures, an RTC alarm of at most 2000 ms is queued first
  (0x08026D8C..0x08026DF2). STOP is entered only if EXTI line 8 is not pending and `holdoff` is still 0
  (0x08026E48..0x08026E70). After wake the tick clock is advanced from the RTC (0x08026E7C..0x08026EAC) and
  `holdoff_min(2000)` (woken by Bluetooth) or `holdoff_min(200)` is applied (0x08026EB4..0x08026EC6).
- **[P]** `holdoff` sources: 300 ms on every GAP event (0x080064F2), 2000 ms on RFCOMM data (0x08029498), 100 ms
  per tick while waiting for an ACK (0x0801D1D6), 10 ms while RX data or animations are pending (0x0801D1B0),
  1000 ms per tick on the pairing screen (0x0801D86A), 500 / 2000 ms in `drop_link`. It is not counted down while
  `host_awake_ms != 0` (0x0801D5EA..0x0801D5F0), so host message 7 also keeps the MCU awake.
- **[P]** Pairing mode never sleeps (tick jumps past the sleep block at 0x0801D20A).
- **[P]** Sniff: requested by `power_mgmt(0x40)` from `tick` when `sniff_holdoff == 0` (0x0801D4BA..0x0801D4E8).
  Parameters at 0x08035A6C: max 0x0800, min 0x0200 slots, attempt 5, timeout 0. `sniff_holdoff` is set to 2000 ms
  by every RFCOMM data event (0x08029486), every `exit_sniff` call and connect (10000 ms if the connection was made
  in pairing mode, 0x0800684A). `exit_sniff` runs on every tick with `idle_ms < 2000` and an unchanged screen
  (0x0801D2C8..0x0801D2EA).
- **[P]** HCI transport sleep is switched on once by `power_mgmt(0x80)` from the main loop
  (0x0800519C -> 0x08026D0E..0x08026D38, call 0x0801C85C(0xA00)). Nothing ever switches it off (no caller passes
  flag 0x20). **[?]** The meaning of 0xA00 (stored at transport+0x28, minimum 0x32).

### 2.4 Connectable / discoverable

- **[P]** Set only from the main loop (0x0800507A..0x0800519A) and tracked in 0x2000F253 bits 1-2 by GAP event 7
  (0x08006628): ACL up -> mode 0 through 0x0801C4D2; no ACL and `pairing_mode == 0` -> mode 2 (connectable only)
  through 0x0801C512 at 0x08005100; `pairing_mode != 0` -> mode 3 (discoverable and connectable) at 0x0800515A.
  No timer, screen state or sleep state enters this decision.
- **[P]** Pairing mode starts at boot if there is no bonded device record or the button was held
  (0x08004E08..0x08004EB2, 0x08004FEE..0x0800503C), ends when a link is made (0x08005680, 0x08006A32..0x08006A44)
  or after 180001 ms (D4c).
- **[P]** Both wrappers pass a NULL scan-parameter block (0x0801C502, 0x0801C542), so page-scan interval and window
  are stack or controller defaults. **[?]** Their values.

## 3. Page scan while asleep, and wake-up

- **[P]** The firmware does not change the accessible mode when it sleeps. Scanning is left to the controller
  while the MCU is in STOP.
- **[P]** Wake sources, from the vector table and handlers: EXTI line 8, Bluetooth transport wake (handler
  0x0802D4DE, calls the transport at 0x0802341E, marks the wake as Bluetooth); EXTI line 13, button/touch
  controller (0x0802D594, sets `touch_irq`); EXTI lines 1 and 6, the two power inputs (0x0802D478, 0x0802D53C);
  RTC alarm, line 17 (0x0802D620).
- **[?]** Why the watch can be unreachable for 30 s to minutes after a drop. Nothing in the application disables
  scanning. Candidates I could not confirm: controller page-scan duty in transport sleep; the ACL being left up
  when no bonded record exists (2.1); the reboot at 0x08005452 if the service channel cannot be reopened when the
  host reconnects. A button press only wakes the MCU, which points at the controller/transport side.

## 4. External power

- **[P]** 0x08033FE4: PC6 low = external power present. 0x08033FCC: PC1 low = charging. Evidence: LED red while
  PC1 is low, green while only PC6 is low (0x0801D9E4..0x0801DA2A); both suppress the boot low-battery shutdown
  (0x08004BEC..0x08004BF8).
- **[P]** Differences on power: the MCU never enters the sleep block (0x0801D51A..0x0801D520), the battery icon is
  refreshed every 250 ms instead of 5250 ms (0x0801D786..0x0801D7A4), no low-battery power-off (D4b, D6).
- **[P]** No difference in: dim (5 s), off (20 s), the ACK watchdog, sniff requests, transport sleep, connectability.

## 5. Patches

File offset = address - 0x08003000. All are in place; each new byte pair was disassembled to confirm the target.
None was tried on a watch. I did not check whether the bootloader verifies an application checksum.

### (a) Never drop an established link

| Id | Address (file offset) | Original | New | Effect |
|---|---|---|---|---|
| A1 | 0x08005306 (0x02306) | `01 D3` blo | `01 E0` b 0x0800530C | ACK watchdog never fires (D1) |
| A2 | 0x08015D92 (0x12D92) | `EE F7 53 FD` bl drop_link | `00 BF 00 BF` | 11th failed menu open no longer drops (D2); the following code still marks the menu ready and clears the counter |
| A3 | 0x0801D07C (0x1A07C) | `14 DB` blt | `14 E0` b 0x0801D0A8 | RSSI drop disabled (D3); optional, the host can simply leave settings byte 3 at 0 |
| A4 (optional) | 0x080247FE (0x217FE) | `05 D0` beq | `05 E0` b 0x0802480C | sending no longer clears `ack_idle` |

Side effects. A1 alone: if the host does not ACK and follow up, `ack_idle` stays 0, so the watch never sends
GETTIME and never sleeps while connected (0x0801D1D6); irrelevant on external power, a battery drain otherwise.
A4 removes that. With or without patches, the table holds 20 ids; once full, every ACK-expecting send is silently
skipped (0x080247E0..0x080247EE), so a host that never sends message 44 stops receiving button and status events
after 20 of them. A2: I am unsure how the menu behaves once it is marked ready without items. D4 and D5 (power
button, battery, stack faults) are left alone on purpose.

No patch is needed if the host follows the rule in 1.1: after every watch message send 44[id] and then message 8,
and do not use message 1 as a keep-alive.

### (b) Screen

Without a patch: host message 7 [255] every 200 s or so keeps a lit screen lit (2.2); in host screen mode,
message 64 with bit0 = 0 and bits 1-2 = 2 does the same for as long as RFCOMM is up.

| Id | Address (file offset) | Original | New | Effect |
|---|---|---|---|---|
| B1 | 0x0801D6C4 (0x1A6C4) | `13 48` ldr | `0B E0` b 0x0801D6DE | `host_awake_ms` no longer counts down: message 7 [N >= 25] holds the screen until message 7 [0] |
| B2 | 0x0801D266 (0x1A266) | `07 D3` blo | `07 E0` b 0x0801D278 | never auto-off |
| B3 | 0x0801D2B6 (0x1A2B6) | `07 D3` blo | `07 E0` b 0x0801D2C8 | never auto-dim (with B2: stays at full brightness) |
| B4 | 0x0801D260 (0x1A260) | `44 F6 21 61` movw #0x4E21 | `4F F6 FF 71` movw #0xFFFF | off after 65.5 s instead of 20 s (the largest value this instruction holds) |

Side effects. B1: the flag survives a link loss and can then only be cleared by reconnecting or restarting; while
set the MCU does not sleep and, because `idle_ms` is 0, `exit_sniff` runs every tick so the link never enters
sniff. B2/B3 apply to the clock too: any button press lights the screen until the power button is pressed
(battery, OLED wear). The power button still turns the screen off in all cases.

### (c) Stay connectable

The application already keeps the watch connectable whenever it is on, not connected and not in pairing mode
(2.4), so there is no timeout to remove. Patches that may help reachability, all uncertain because the cause in
section 3 is not established:

| Id | Address (file offset) | Original | New | Effect |
|---|---|---|---|---|
| C1 | 0x0801D520 (0x1A520) | `63 D1` bne | `63 E0` b 0x0801D5EA | MCU never enters STOP, as on external power today |
| C2 | 0x08026D18 (0x23D18) | `0F D5` bpl | `0F E0` b 0x08026D3A | HCI transport sleep never enabled; this also blocks STOP, which requires it (0x08026D5A) |
| C3 | 0x0800532C (0x0232C) | `07 DB` blt | `07 E0` b 0x0800533E | pairing mode no longer ends after 3 minutes with a power-off |

Side effects. C1 and C2 cost battery life; C1 changes nothing when the watch is on external power. C2: unsure
how the STLC2500 behaves if the host never enables the sleep protocol; treat as experimental. C3: the watch
stays awake and discoverable until something connects.

## 6. Other things found on the way

- **[P]** Host message 13 (0x08005B6E): answered with 14, resets `last_activity`; if the screen is off it turns it
  on (0x08005BBC..0x08005BE8); in menu mode with payload byte 1 = 3 it injects key code payload byte 2
  (0x08005B8E..0x08005BA0).
- **[P]** Button presses do register: `buttons_poll` 0x0802BBA8 reads six inputs, and key codes go to the host as
  NAVIGATION (29) from 0x08015C30. The watch then waits up to 5001 ms for NAVIGATION_RESP (0x08015B7E..0x08015B9C).
- **[P]** A warm restart (watchdog reset with backup register 4 = 0xA5A5) restores the screen state and clock from
  backup registers (0x08004B1A..0x08004B92, 0x08004DC4..0x08004DF0).

## 7. Not determined

- The exact composition of the 11 s (needs the host-side packet log; see 1.3).
- Whether any controller-level effect (sniff, transport sleep) can kill a correctly handled link.
- The cause of the post-drop unreachable period.
- Page-scan parameters, the meaning of 0xA00, which pins EXTI lines 8 and 13 are, the identity of the I2C device.
- Whether the bootloader checks the application image before starting it.

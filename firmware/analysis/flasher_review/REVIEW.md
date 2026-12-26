# Review of `tools/dfuse_flash.py` against the LiveView bootloader's code

Static analysis only. No USB device or COM port was touched, no existing file was modified, and the only
project script that was run is the offline `tools/test_dfuse_flash.py` (15/15 pass). `dfuse_flash.py` was
imported (never its `main`) by the offline experiments in this folder.

Subject: `firmware/stock/boot_20261225-214247_a.bin`, 12288 bytes, loaded at 0x08000000,
sha256 `c261670e2bad37806ebe3566ab41107b915192deae28a7c797fa56b5527285d7` (copy `_b` is identical).
Every address below is in that binary. The reference listing `reference/LiveView-Firmware/disassembly/bootloader.txt`
was compared byte for byte with the dump: 11560 bytes covered, 0 mismatches (the uncovered part,
0x08002D28..0x08002FFF, is the initialised-data image and blank flash). One decoding error in that listing
matters: it prints 0x080029CC as a literal pool (`462059b9`); it is code, `ldr r1,[r7,r6]` / `mov r0,r4`, the
head of the programming loop.

## Verdict in one paragraph

Starting from a reset of the watch into update mode (RAM re-initialised) and with no other program talking to
it, nothing the flasher sends can make this bootloader erase or program outside 0x08003000..0x0803E7FF, enter the
vendor stream mode, or touch option bytes. The protocol the flasher
speaks (states, block numbers, address formula, two GETSTATUS per download, leave sequence) matches the code.
The defects found are about the application image and about failure handling, not about the bootloader or the
per-device pages: (1) the stated guarantee "an interrupted run leaves an image the bootloader refuses to start" is
false for the last block, (2) `to_idle()` begins with a request that executes a pending download, so even a dry
run can write, (3) flash errors are never reported and become sticky, which the retry logic does not account for,
plus smaller items. All are listed in section 9 with scenarios. Erase and program have still never run on the
real watch; everything here is what the code says, plus STM32F1 flash behaviour taken from ST's manuals.

## 0. Map of the bootloader

It is ST's USB-FS-Device library with the DfuSe demo class layer, modified. RAM is re-initialised on every reset
(Reset_Handler 0x08002B64 -> 0x08002AD4; table at 0x08002A90: clear 0x490 bytes at 0x20000400, copy 0x264 bytes
from 0x08002D28 to 0x20000890). Initial stack pointer 0x20000400.

| RAM | meaning | written at |
|---|---|---|
| 0x20000400.. | `MAL_Buffer` (download data lands here, 1024 bytes used) | data stage, 0x08000CD2 |
| 0x20000808 | `Device_Info` (+1 bRequest, +2/+3 wValue hi/lo, +6/+7 wLength lo/hi, +8 ControlState) | 0x08000778 |
| 0x20000830 | `DeviceStatus[6]`: bStatus, bwPollTimeout[3], bState, iString | several |
| 0x20000838 | `DeviceState` | several |
| 0x2000093C | `wBlockNum` | 0x08000CA2 (DNLOAD), 0x08000C02 (UPLOAD), cleared 0x08000A4C, 0x08000B78 |
| 0x20000940 | `wlength` | 0x08000CAC, 0x08000C0C, cleared 0x08000A4A, 0x08000B7A, stream code |
| 0x20000944 | `Manifest_State` | 0x08000B16 (=1), 0x08000D7C (=0) |
| 0x20000948 | `Pointer`, initial value 0x08003000 (flash 0x08002DE0) | **only** 0x08000A7C |
| 0x2000094C | vendor stream mode flag | **only** 0x08000DD4 (=1), 0x08000F26 (=0) |
| 0x20000930..37, 38, 39, 3A, 3B, 58, 5C, 60, 64 | stream parser state (element header, "big block 0" flag, elements left, leftover count, header count, element address / offset / remaining, 4 saved bytes) | 0x08000DB4.. |

Property table at 0x200009A0 (flash 0x08002E38): Init 0x080008FC, Reset 0x08000920, Status_In 0x080009D8
(empty), **Status_Out 0x080009DA**, Data_Setup 0x08000A80, NoData_Setup 0x08000AF0, descriptors, max packet 0x40.

Flash driver: FLASH_Unlock 0x08002098, FLASH_ErasePage 0x080020A8, FLASH_ProgramWord 0x080020E4,
FLASH_GetStatus 0x0800213C, FLASH_WaitForLastOperation 0x08002168. Wrappers: erase 0x080026B4 -> 0x08002998,
write 0x080026B8 -> 0x080029A4, read 0x080026BC, poll-time 0x080026DC.

Call sites of erase: 0x08000A2E (erase command) and 0x08000DE0 (vendor stream). Call sites of program:
0x08000A44 (data block) and 0x08000F86 (vendor stream, reached from 0x08000F04 / 0x08000F42). There are no
others, and no pointer to any of these functions exists anywhere in the binary (searched every byte offset).

DFU functional descriptor (RAM 0x20000A4A): bmAttributes 0x09 (download, will-detach, **not** manifestation
tolerant; upload bit is clear although upload works), wTransferSize 0x0400. Memory-layout string:
`@Internal Flash  /0x08000000/06*002Ka,122*002Kg`, i.e. it advertises everything from 0x08003000 to 0x0803FFFF,
**including the per-device pages**, as erasable and writable. Tools that trust that string (dfu-util `-s`) will
erase 0x0803E800.. if given a file that long; `dfuse_dump.py`'s firmware dump is that long (0x3D000 bytes).

## 1. The DFU state machine

Requests must have bmRequestType & 0x7F == 0x21 (0x08000A8C, 0x08000AFC), otherwise STALL. wIndex is not checked.

Requests with a data stage (0x08000A80):

| request | accepted in | effect at SETUP time |
|---|---|---|
| DNLOAD, wLength > 0 | dfuIDLE(2), dfuDNLOAD-IDLE(5) (0x08000AAE..B4); else STALL | state = dfuDNLOAD-SYNC(3) immediately (0x08000AB6); each data packet is copied to `MAL_Buffer + offset`; `wBlockNum = wValue`, `wlength = wLength` (0x08000C94). No length limit is checked. |
| UPLOAD, wLength > 0 | dfuIDLE(2), dfuUPLOAD-IDLE(9) (0x08000A9A..A0); else STALL | block 0: returns 00 21 41, overwrites `MAL_Buffer[0..2]`; block >= 2: state 9, data read straight from `Pointer + (wValue-2)*1024` if that is 0x08xxxxxx..0x0Bxxxxxx (0x080026BC); block 1: state becomes 0x0F and nothing is returned. Also overwrites `wBlockNum`/`wlength` (0x08000C02, 0x08000C0C). |
| GETSTATUS | any state | see below |
| GETSTATE | any state | returns `DeviceState`, changes nothing (0x08000CDC) |

Requests without a data stage (0x08000AF0):

| request | effect |
|---|---|
| DNLOAD, wLength 0 | states 2 and 5 only (0x08000B0E..B14): `Manifest_State = 1`, state = dfuMANIFEST-SYNC(6). Any other state: STALL. wValue is ignored. |
| UPLOAD, wLength 0 | any state: state = dfuIDLE (0x08000B24). |
| CLRSTATUS | state 10 -> dfuIDLE, status OK. **Any other state -> dfuERROR with bStatus 0x0E** (0x08000B3E..B46). |
| ABORT | states 2, 3, 5, 6, 9 -> dfuIDLE, status OK, `wBlockNum = 0`, `wlength = 0` (0x08000B5A..B7A). In states 4, 7, 8, 10, 0x0F it is accepted and does nothing. |

GETSTATUS (copy routine 0x08000CF0). The library calls the routine twice per request (once from 0x08000AD8 to
get the length, once from 0x080004D0 to get the data), so the transition happens before the reply is built:

* state 3 and `wlength != 0`: state = dfuDNBUSY(4); poll time from 0x080026DC.
* state 3 and `wlength == 0`: state = dfuDNLOAD-IDLE(5), poll 0.
* state 6 and `Manifest_State == 1`: state = dfuMANIFEST(7), poll 1 ms.
* anything else: unchanged.

**When the operation runs.** After the six status bytes have been sent the control state is WAIT_STATUS_OUT
(0x080004B0). The host's zero-length status packet arrives in Out0_Process (0x08000838), which calls
Process_Status_OUT (0x0800085E..64) = 0x080009DA. That function acts only if bRequest is GETSTATUS and:

* state is dfuDNBUSY: runs the pending erase / set-pointer / program, then `wlength = wBlockNum = 0`,
  state = dfuDNLOAD-SYNC, poll bytes 0 (0x08000A48..5A);
* state is dfuMANIFEST: 0x08000D78, see section 5.

So nothing happens during the DNLOAD data stage; the operation runs in the status stage of the **first
GETSTATUS** after the download, inside the USB interrupt handler, and is finished before the bootloader looks at
another request. The first GETSTATUS itself already answers dfuDNBUSY; the second answers dfuDNLOAD-IDLE.

What GETSTATUS reports:

| step | bStatus | bState | poll |
|---|---|---|---|
| first GETSTATUS after an erase command (block 0, byte 0 = 0x41) | 0 | 4 | 100 ms |
| first GETSTATUS after set-pointer or a data block | 0 | 4 | 104 ms |
| (either, if the "big block 0" flag 0x20000938 is set) | 0 | 4 | 10000 ms |
| second GETSTATUS | 0 | 5 | 0 |

Poll times come from the table at 0x08002B94, row 2 (`Pointer >> 26 == 2`), {100, 104}. bStatus is 0 in every
case: the only code that ever stores a non-zero bStatus is the CLRSTATUS-in-a-non-error-state path (0x08000B44).

ABORT and CLRSTATUS do not touch `Pointer` (its only writer is 0x08000A7C). ABORT in state 3 cancels a pending
operation by zeroing `wlength`/`wBlockNum`. CLRSTATUS does not clear them, but leaves a state from which they
cannot be executed. A USB bus reset (0x08000920) changes none of the DFU variables. In dfuDNBUSY (GETSTATUS data
sent, status stage never arrived) ABORT is ignored and the next GETSTATUS completes the operation; only CLRSTATUS
twice (4 -> 10 -> 2) gets out without running it.

## 2. Erase

0x080009F2..0x08000A32, reached with `wBlockNum == 0` and stream mode off:

```
cmd = MAL_Buffer[0]
cmd == 0x00                 -> nothing
cmd == 0x21 && wlength == 5 -> Pointer = le32(MAL_Buffer+1)                      (0x08000A14..1C)
cmd == 0x41 && wlength == 5 -> Pointer = le32(MAL_Buffer+1); erase(Pointer)      (0x08000A22..2E)
anything else               -> nothing, and it is still reported as success
```

* A 1-byte 0x41 does **nothing** (`cmp r2,#5` at 0x08000A26). There is no mass-erase command. 0x92 or any other
  command byte does nothing. The flasher's comment "a 1-byte 0x41 would be a different command" is wrong for this
  bootloader, harmlessly.
* The erase command also **moves the address pointer** to the erased address (0x08000A2A calls 0x08000A68).
* No range check: 0x080026B4 is a bare branch to 0x08002998, which calls FLASH_ErasePage with the host's
  address. `0x41 00 00 00 08` would erase the page the bootloader is running from.
* The address is not aligned in software. It is written unchanged to FLASH_AR (0x080020C4) with PER set; the
  STM32F1 flash controller erases the whole 2 kB page containing it (hardware behaviour, not code).
* The only path that erases something the host did not name is the vendor stream (section 4): pages
  0x08003000..0x0803E000 inclusive, i.e. up to 0x0803E7FF (loop 0x08000DDC..0x08000DEC, `blo` against 0x0803E800).
* FLASH_ErasePage's result is discarded (0x0800299E returns 0).

## 3. Program

0x08000A34..0x08000A44:

```
if wBlockNum >= 2:  write(Pointer + ((wBlockNum - 2) << 10), wlength)
```

and 0x080029A4:

```
if (len & 3): fill MAL_Buffer[len .. (len & 0xFFFC)+4) with 0xFF
for (i = 0; i < len; i += 4): FLASH_ProgramWord(addr + i, *(u32 *)(MAL_Buffer + i))     ; result ignored
return 0
```

* Block 0 is a command (section 2). **Block 1 is silently ignored** (`cmp r0,#2 / blo` at 0x08000A36) and reported
  as success. Blocks >= 2 are programmed at `Pointer + (n-2)*1024`.
* Blocks are independent: no sequence counter, no "next expected block". Block 3 before block 2 is fine.
* A short block programs exactly ceil(len/4) words; the only padding is 0xFF bytes in the last word, in RAM.
  A 4-byte block programs one word.
* Words are programmed in ascending address order, low halfword then high halfword (0x08002126, 0x0800210C).
* No range check (0x080026B8 is a bare branch).
* Nothing else is written: no length, checksum, marker or "valid" flag anywhere in flash, at download or at
  manifest time.
* **Errors are neither re-checked nor reported.** FLASH_ProgramWord's return value is dropped at 0x080029D0,
  the wrapper returns 0, nothing reads flash back, bStatus stays 0.
* **Errors are sticky.** FLASH_ErasePage and FLASH_ProgramWord both begin with FLASH_GetStatus and do nothing
  unless it returns "complete" (0x080020B6, 0x080020F2). GetStatus (0x0800213C) returns an error while PGERR or
  WRPRTERR is set in FLASH_SR. FLASH_SR is read there and written nowhere in the binary. So after the first
  programming error (a halfword that was not 0xFFFF and is not being written to 0x0000, or a write-protected
  page) every later erase and program is silently skipped until the MCU is reset, while GETSTATUS keeps saying OK.

## 4. The vendor ".dfu stream" mode

One entry point: 0x08000DD2..0x08000DD4 inside 0x08000DB4. That function is called from one place,
0x080009FA, i.e. in the status stage of the first GETSTATUS after a download, and only when
`wBlockNum == 0` or the stream flag is already set (0x080009F2..0x080009F8). With the flag clear it enters stream
mode only if **all** of these hold:

* `wBlockNum == 0`,
* `wlength > 0x11C` (0x08000DC0 `cmp #0x11C` / `bls` return),
* `MAL_Buffer[0..5] == 44 66 75 53 65 01` ("DfuSe", version 1; constant at 0x08002BFC, compare at 0x08000DC6).

It then sets the flag, takes the element count from `MAL_Buffer[281]`, **erases 0x08003000..0x0803E7FF**, drops
the 285-byte DfuSe/target prefix and parses the rest as elements (8-byte header: address, size; then data), calling
the unchecked program routine with the address from the file. While the flag is set, **every** later download,
whatever its block number, is fed to that parser instead of being treated as a command or data block
(0x080009FE..0x08000A02), and the flag clears only when the last element is complete (0x08000F1A..26) or on reset.
ABORT, CLRSTATUS and USB reset do not clear it.

Can the flasher enter it by accident? **No.** Its block-0 downloads are always 5 bytes (fails `> 0x11C`), and its
1024-byte data blocks carry wBlockNum 2 or 3, for which 0x08000DB4 is not even called while the flag is clear. The
content of the firmware being written is irrelevant.

What the flasher cannot do is detect that the flag is already set (by an unfinished vendor-style download
earlier in the same power session). In that state its commands are swallowed with status OK; see finding 7.

## 5. Leaving

`Dfu.leave()` sends: `to_idle()`, set-pointer 0x08003000, zero-length DNLOAD with wValue 2, GETSTATUS, GETSTATUS.

* Zero-length DNLOAD: accepted in dfuIDLE and dfuDNLOAD-IDLE only (the flasher is in dfuDNLOAD-IDLE after the
  set-pointer), state = dfuMANIFEST-SYNC. In every other state it is STALLed and nothing changes.
* First GETSTATUS: answers bState 7 (dfuMANIFEST), poll 1 ms. In its status stage 0x08000D78 runs: because the
  manifestation-tolerant bit is clear (descriptor byte 0x09), state = dfuMANIFEST-WAIT-RESET and the code jumps
  to 0x08001C14, which writes 0x05FA0004 to SCB->AIRCR (system reset) and loops.
* Second GETSTATUS fails because the device is gone; the flasher swallows that.

No flash access on this path. The set-pointer is unnecessary (the bootloader does not jump to the pointer) but
harmless. If no GETSTATUS followed, the watch would simply stay in dfuMANIFEST-SYNC; ABORT would return it to idle.
After the reset `main` runs again from scratch (section 6).

## 6. State that survives, and the application check

`main` is 0x080015B8:

```
0x0800160C  if RCC_CSR.WWDGRSTF or RCC_CSR.IWDGRSTF:            goto try_app      (button check skipped)
0x08001698  if PC6 reads high:                                  goto try_app
0x080016A0  button loop (PC13, PC1, an I2C peripheral): one outcome -> try_app (0x08001770), the other -> dfu (0x08001780)
try_app 0x0800161E:
            if ((*(u32 *)0x08003000) & 0x2FFE0000) == 0x20000000:
                MSP = *(u32 *)0x08003000; call *(u32 *)0x08003004          (0x0800162C..0x0800163A)
dfu 0x0800163C:
            DeviceState = dfuIDLE, bStatus = OK; clocks (FLASH_Unlock first, 0x08001B52); USB init; draw the screen
            wait for PC6 high -> drive PA10 low -> wait for PC6 low -> back to dfu
```

* The validity check is exactly the one quoted: `(word at 0x08003000 & 0x2FFE0000) == 0x20000000`
  (literals at 0x08001790 and 0x08001794). Nothing else is examined: not the reset vector, no length, no CRC.
  An erased page 0 (0xFFFFFFFF) fails it, and the bootloader then falls into DFU mode.
* The bootloader keeps **nothing in flash**. All DFU variables are RAM and are re-initialised at reset.
* One piece of state does survive resets and changes its behaviour: the watchdog reset flags in RCC_CSR. The
  bootloader reads them and never clears them (no write to RCC_CSR anywhere; RCC_DeInit 0x08001998 does not
  touch it). While either is set, every reset goes straight to `try_app` without looking at the buttons. The
  stock application contains code for both watchdogs (literals 0x40003000 and 0x40002C00 in the firmware dump)
  and a routine that clears the flags (0x0802DA48), but a damaged application may never reach it.
* The bootloader does not relocate the vector table, so a fault in an application that has not yet done so lands
  in the bootloader's HardFault handler, an endless loop at 0x08002B7E.

## 7. Does the bootloader write flash or option bytes by itself?

No.

* The only flash-controller registers referenced are FLASH_ACR (0x08002078, 0x08002082: latency and prefetch),
  FLASH_KEYR (0x08002098: unlock), FLASH_SR (0x0800213C: read only), FLASH_CR and FLASH_AR (erase / program
  routines). FLASH_OPTKEYR, FLASH_OBR, FLASH_WRPR and the option-byte addresses 0x1FFFF8xx do not occur in the
  binary (searched all 16-bit-aligned words; there are no MOVT instructions). Without OPTKEYR the option bytes
  cannot be changed.
* Start-up without DFU: GPIO and one RCC read, then the jump. No flash register is touched.
* DFU entry: FLASH_Unlock and ACR setup only.
* USB reset (0x08000920): endpoint setup only.
* Erase and program are reachable only through the four call sites in section 0, all driven by host downloads.

## 8. The flasher against all of the above

What matches the code (each also exercised offline against a model written from the code, `experiments.py` A, G, H):

* DNLOAD only from dfuIDLE / dfuDNLOAD-IDLE: every `_download` follows `to_idle()` or a completed `_download`.
* Two GETSTATUS per download, first one runs it, second reports dfuDNLOAD-IDLE. The 100 ms sleep between them
  is the bootloader's own poll time and exceeds what an erase (<= 40 ms) or 1 kB program (<= ~36 ms) takes.
* Set-pointer `21 + address`, erase `41 + address`, both 5 bytes, block 0.
* Program address `pointer + (block - 2) * 1024`; block 3 before block 2 is accepted.
* The pointer is set explicitly before every program and every read, so the bootloader moving it on erase (which
  the flasher does not track in `self.pointer`) does not matter.
* `check_range` is applied to the real erase address and to the real page address before each program; block
  numbers are 2 and 3 and blocks are 1024 bytes, so the highest byte programmed is page + 2047 <= 0x0803E7FF.
  Page size 2 kB is right for this part (and agrees with the descriptor string).
* UPLOAD only from dfuIDLE / dfuUPLOAD-IDLE, ABORT afterwards.
* Pairing page: `plan()` copies the watch's own 0x08003800..0x08003FFF into the target, so that page compares
  equal and is never erased or programmed unless `--with-bonds`. Nothing found wrong here.
* Bytes of the image beyond 0x0803E7FF are dropped; a full-flash dump or a .dfu file is refused by `looks_like_app`.
* Page 0 is erased first and that erase is verified before anything else is changed, so a watch whose flash
  cannot be written (locked controller, write protection, sticky error) is left exactly as it was.
* Leave sequence (section 5).

## 9. Findings, most severe first

### F1. The last block makes the image startable with its first word, not its last (design intent not met)

Flasher: `program_page` sends the upper 1 kB, then the lower 1 kB, "so a page's first words land last".
Bootloader: within a block, words are programmed in ascending order (0x080029CC loop). The word at 0x08003000,
the only thing the validity check looks at, is the **first** word of the last block. In the stock image the upper
1 kB of page 0 is entirely 0xFF and all of page 0's content (0x08003000..0x08003398) is in the lower 1 kB, so
"upper first" protects nothing.

Scenario: the MCU loses power or resets while the last block is being programmed, after the first word. Offline
model, power cut at each of the 3076 erase/halfword steps of a two-page update: 459 consecutive cut points leave
an image that passes the bootloader's check and is neither the old nor the new image, the first of them with
stack pointer 0x20000400 and reset vector 0xFFFFFFFF. That is roughly 20 to 30 ms of every `--write` run. When
the bootloader next tries the application it calls 0xFFFFFFFF and ends in its HardFault loop at 0x08002B7E.
Holding both buttons with the cable in still reaches update mode, because that check comes first, unless a
watchdog reset flag is set: then every reset goes straight into the broken image until a power-on reset.
A watch whose battery no longer holds charge is powered by the cable alone, so there "power loss" is a pulled
cable or a port glitch. Otherwise the bootloader finishes the block on battery (the whole block is already in its
RAM), which makes this unlikely but not impossible.

`test_dfuse_flash.py` test 8 ("cable pulled ... never leaves a startable half-written image") only cuts between
whole operations and cannot see this.

The two images waiting in `firmware/build1/` (`liveview_1a.bin`, `liveview_marker.bin`, both 0x3B800 bytes) have a
page 0 identical to stock, so this applies to them unchanged: page 0 will be erased and rewritten although it
does not differ, and its rewrite is exactly the block described here.

Fix supported by the code: write page 0 with its first word left blank (send the lower block from 0x08003004,
1020 bytes, or with FF FF FF FF in front), verify the whole area, then program the 4-byte word at 0x08003000 as
its own block. The low halfword goes first and leaves the word unstartable (0xFFFF0400), so the commit is a
single halfword program. `proposed_fix_demo.py` does this against the model: 0 bad cut points in 3078.

### F2. `to_idle()` starts with GETSTATUS, which executes a pending download; a dry run can write flash

Flasher: `to_idle()` calls `status()` first; the docstring promises the dry run "write[s] nothing".
Bootloader: GETSTATUS in dfuDNLOAD-SYNC with `wlength != 0` runs the pending operation (0x08000D06 ->
0x080009DA). The state is set to dfuDNLOAD-SYNC at SETUP time, before any data has arrived.

Scenario: a `--write` run dies between a DNLOAD and its first GETSTATUS (USB error in the data stage, Ctrl-C,
killed process). The watch keeps the block number, length and whatever part of the block reached `MAL_Buffer`.
The next run of this tool, or of `dfuse_dump.py`, which has the same `to_idle`, programs it with its very first
request. Offline model (`experiments.py` C): the download of page 0's last block dies after one 64-byte packet;
a following **dry** run changes flash, turns an unstartable watch into a startable one whose page 0 is not the
target, prints "dry run, nothing written" and exits. The same mechanism would complete an operation left
behind by any other tool.

Fix supported by the code: send ABORT first (accepted in every state, cancels in state 3: 0x08000B5A..7A), and
inspect the state with GETSTATE, which has no side effects (0x08000CDC). Demonstrated in `proposed_fix_demo.py`.

### F3. Flash errors are invisible and sticky; the retry loop and the messages assume otherwise

Flasher: `_download` raises on `st != 0`; `flash()` retries a page three times and then says page 0 is erased.
Bootloader: bStatus is never set by a failed erase or program, and after the first PGERR/WRPRTERR every later
erase/program is skipped until reset (section 3).

Scenario (`experiments.py` E, one page write protected): the first failing page stops the run after three futile
attempts with page 0 erased; 1538 erase/program calls were silently skipped. Running the tool again without
re-entering update mode fails the same way, now on page 0, because nothing can be written until the MCU resets.
Nothing outside the application area is affected and the watch stays in update mode, so this fails safe, but the
user is not told that only a replug clears it, and the `st != 0` test gives a false impression that the
bootloader reports failures. Read-back is the only real check, and the flasher does do it.

### F4. Three paths leave a startable image that failed, or never got, verification

* Final whole-area verify fails: `FlashError` is raised with page 0 written and valid. The watch will start an
  image known to differ from the target.
* Any exception between programming page 0 and reading it back (USB error during the read): page 0 stays
  programmed and unverified, and the final verify never ran.
* After a failed page-0 verify the flasher erases page 0 but does not check that erase, and the message
  ("page 0 is erased") asserts it. With a sticky error (F3) that erase is skipped.

Writing the first word last (F1) removes all three.

### F5. USB errors and Ctrl-C are not handled

`main` catches only `FlashError`. A `usb.core.USBError` (STALL, timeout, device gone) or `KeyboardInterrupt`
ends in a traceback with no statement of what state the watch is in, and can leave the pending download of F2.

### F6. A truncated image is accepted

`plan()` pads a short file with 0xFF. `looks_like_app` checks 8 bytes. Scenario (`experiments.py` F): a 4 kB
fragment of the stock image is "flashed successfully"; the result passes the bootloader's check and contains no
code at its reset vector. A length check (the file must cover at least its own reset vector, or be exactly
0x3B800 / 0x3D000 bytes) would stop it.

### F7. The flasher never checks which bootloader it is talking to, or that set-pointer takes effect

This review applies to one binary. The flasher does not compare 0x08000000..0x08002FFF with it before writing.
The same read would prove that set-pointer works. If the stream flag of section 4 is already set, set-pointer and
erase commands are consumed by the stream parser and acknowledged with status OK, and the parser programs the
flasher's own command bytes at the stale element address. Scenario (`experiments.py` D): the flasher stops at
"two reads of the watch differ", but by then the bootloader has programmed 8 bytes of command data at
0x08003000. I could not construct a case in which this reaches the bootloader or the per-device pages (headers
formed from the flasher's command bytes point at unmapped addresses and hang the watch in the HardFault loop),
and the flag cannot be set by the flasher. A reset of the watch removes the precondition. Unplugging and
replugging is only a reset if the watch really powered down: the loop at 0x08001682..0x08001696 re-enters DFU
mode without re-initialising RAM.

### F8. Smaller points

* End-of-run check covers 64 bytes of 0x0803E800. The other 6 kB of per-device pages and the bootloader are not
  compared, and the flasher's own backup does not include them (the stock dump does).
* Page 0 is erased twice per run (once up front, once in the loop). Harmless.
* `leave()` reports "restart requested" without confirming that the watch left.
* Comment at `erase_page`: a 1-byte 0x41 is not "a different command" here, it is ignored.
* The identity line printed by `flash()` shows the watch's Bluetooth address and serial number.
* Shared state: the address pointer is one RAM variable. Any other program that talks to the watch at the same
  time (a forgotten `--wait` instance, dfu-util) shares it. In the interleavings I traced the result is a STALL or
  "device stayed busy", not a misplaced write, but nothing in the flasher guards against a second talker.

## 10. Where the simulated bootloader in `test_dfuse_flash.py` differs from the real one

| FakeWatch | real code |
|---|---|
| erase does not move the pointer | erase sets `Pointer` to the erased address (0x08000A2A) |
| unknown block-0 command, wrong length, or block 1 raises Tripwire | silently ignored, reported as success |
| no vendor stream mode | section 4 |
| interruption only between whole operations; a block is atomic | words programmed one by one, ascending; the first word of page 0 makes the image startable (F1) |
| no sticky error state | after one PGERR/WRPRTERR all erase/program are skipped until reset (F3) |
| DNLOAD becomes pending only when complete | state 3, block number and length are latched at SETUP; the buffer may be partly old (F2) |
| ABORT from any state -> idle | only from 2, 3, 5, 6, 9; ignored in 4, 7, 8, 10, 0x0F |
| CLRSTATUS always -> idle | only from dfuERROR; from any other state it *enters* dfuERROR with bStatus 0x0E |
| zero-length DNLOAD: device gone at once | dfuMANIFEST-SYNC; reset happens in the status stage of the next GETSTATUS; STALL outside states 2 and 5 |
| wrong-state DNLOAD / UPLOAD raises Tripwire | STALL (pyusb `USBError`) |
| poll time 5 ms | 100 ms erase, 104 ms otherwise, 10 s with the big-block flag |
| UPLOAD block 0 / 1 not modelled; no address test | block 0 returns the command list and overwrites `MAL_Buffer[0..2]`; block 1 sets state 0x0F; addresses outside 0x08000000..0x0BFFFFFF read from address 0 |
| length not a multiple of 4: programmed as halfwords | padded to a word with 0xFF |
| GETSTATUS and UPLOAD leave `wBlockNum`/`wlength` alone | UPLOAD overwrites both |

What it gets right: operation runs at the first GETSTATUS and the reply is dfuDNBUSY; the address formula; the
halfword programming rule; page alignment of erase; the application check.

## 11. Could not be determined from static analysis

* Option bytes (write protection, read protection, hardware watchdog). They are not in the dumps and the
  bootloader has no code to read or change them. If any application page were write protected, F3 is what happens.
* Behaviour taken from ST's manuals rather than from this code: page granularity of erase via FLASH_AR; the
  "must read 0xFFFF unless writing 0x0000" rule and that the write is suppressed; that the CPU stalls on flash
  fetches while the controller is busy; what the USB peripheral does with a SETUP packet that arrives while the
  interrupt handler is still programming; whether writing the unlock keys a second time (re-entering DFU mode
  through the 0x08001696 loop without a reset) is ignored or locks the controller. If it locks, the flasher stops
  at "page 0 did not erase" with nothing changed.
* What PC6, PA10 and PC13 are. From the code PC6 low looks like "cable present" and PA10 like a power latch,
  which would mean the watch switches itself off when the cable is pulled in update mode.
* Whether the stock application clears the watchdog reset flags early enough to matter for F1.
* Actual timings. The figures above are datasheet programming times, not measurements.
* Whether another program can open the watch at the same time as the flasher on this PC (depends on the
  installed USB driver).
* Whether short blocks, erase and program behave on the watch as the code reads. None of them has been run.

## 12. Files in this folder

* `REVIEW.md` this document.
* `bldis.py`, `boot_capstone.txt` my own disassembly of the dump (capstone, Thumb-2).
* `model_bootloader.py` the DFU layer and flash driver re-expressed in Python from the code, with addresses.
* `experiments.py` runs the unmodified flasher against that model (scenarios A to H quoted above).
* `proposed_fix_demo.py` the ABORT-first `to_idle` and commit-word-last flow, against the model only.

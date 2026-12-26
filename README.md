# SE-liveview-reflash

Tools to dump, patch and reflash the Sony Ericsson LiveView (MN800, 2010) over USB, and a first use for the
result: the watch as a status display for [Claude Code](https://claude.com/claude-code).

The LiveView was abandoned by Sony long ago and drops its Bluetooth link unless the phone app keeps talking to it.
This repository makes it useful again from a PC:

- **A guarded flasher for the watch's own USB bootloader** (`tools/dfuse_dump.py`, `tools/dfuse_flash.py`). The
  bootloader is ST DfuSe with quirks that make generic tools risky here: it checks no addresses, reports no flash
  errors, and its descriptor calls the per-watch pages writable. The flasher was written from the bootloader's
  code, enforces the limits itself, and is tested against a model of that bootloader, including power loss at
  every step (`tools/bootloader_model.py`, `tools/test_dfuse_flash.py`).
- **A firmware patcher** (`tools/build1.py`). It builds a lightly modified stock firmware from **your own** watch's
  dump: the link no longer drops, and a new raw-pixel message draws straight to the screen.
- **What was learned from the firmware** (`firmware/NOTES.md`, `firmware/analysis/`): flash layout, how the
  bootloader behaves, the protocol as the firmware implements it (including undocumented messages), hardware
  pins, the PNG limits behind the "!" placeholder, and what was confirmed on a real watch.
- **Emulator checks** (`tools/emu_check.py`, `tools/test_build1b.py`): the patched routines run in a CPU emulator
  and are compared with stock before anything is flashed.
- **A host link and the status display** (`tools/lv.py`, `liveview_daemon.py`, `claude-hooks.json`,
  `install_hooks.py`): working, needs you, done, driven by Claude Code's hooks over Bluetooth from Windows.

| working | needs you | done | on the watch |
|---|---|---|---|
| ![working](docs/screens/working.png) | ![needs you](docs/screens/needs-you.png) | ![done](docs/screens/done.png) | ![photo](docs/screens/on-the-watch-needs-you.png) |

**No Sony firmware is in this repository.** You dump your own watch and the patcher changes 289 bytes of it.

## Status and warnings

- Everything here has been run on **one** watch, with stock firmware `1.0.A.0.16`, from Windows 10. The patcher
  refuses any dump whose checksum is not that exact version.
- Flashing can leave a watch unusable. The flasher is built to make that unlikely (see below) and the bootloader
  itself is never written, but you do this at your own risk. Keep your dump: it is your way back to stock.
- The code and notes in this repository are under the MIT licence (see `LICENSE`). That does not cover Sony's
  firmware, which is not included.

## What the patched firmware ("build 1b") changes

It reports version `1.0.C.0.02`. Compared with stock:

- **The watch no longer hangs up.** Stock drops the Bluetooth link when a message goes unanswered for 3 seconds,
  and stops sending after 20 unanswered messages.
- **A raw-pixel message (0x60).** Payload `x, y, w, h`, then `w*h` pixels, RGB565, high byte first; at most 4995
  pixels per message. Reply `0x61 [0]` drawn, `[1]` refused. No PNG encoding, and small areas update in about
  0.13 s. A full screen is four messages (about 1.1 s).
- **Pairing mode stays on while on USB power.** Stock switches the watch off after 180 s.

Every patch, with the instructions before and after, is listed by `python tools/build1.py --list`.

## Requirements

Windows with Bluetooth, Python 3.9 or later, and:

```
pip install pyserial pyusb libusb-package capstone unicorn
```

The status daemon needs only `pyserial`. The rest is for dumping, building, flashing and the emulator checks.

## 1. Flash the watch

1. Put the watch in update mode: connect the USB cable, then hold both buttons until the screen says `DFU`.
2. Give the DFU device (USB `0FCE:F0FA`) the WinUSB driver with [Zadig](https://zadig.akeo.ie/). Needed once.
3. Dump the flash. This only reads:
   ```
   python tools/dfuse_dump.py
   ```
   The dump goes to `firmware/stock/` and contains your watch's Bluetooth address and serial number. Keep it private.
4. Build the images into `firmware/build1/`:
   ```
   python tools/build1.py
   ```
5. Dry run, which shows the pages that differ and changes nothing, then the real write:
   ```
   python tools/dfuse_flash.py firmware/build1/liveview_1b.bin
   python tools/dfuse_flash.py firmware/build1/liveview_1b.bin --write
   python tools/dfuse_flash.py --leave
   ```
6. Press the watch's power button to start it.

If the bootloader stops answering part-way, unplug and replug the cable without touching the buttons and run the
same command again. To go back to stock, flash your dump the same way.

What the flasher does to stay safe:

- It reads the bootloader first and refuses to continue if it is not the known one.
- It only ever erases or writes `0x08003000..0x0803E7FF`. The bootloader below and the per-watch pages above are
  compared before and after. The bootloader does not check addresses itself.
- It saves a backup of the whole flash before the first erase.
- It writes only pages that differ, reads everything back, and programs the one word that makes the firmware
  startable last. Until then the watch stays in update mode, so an interrupted run can be repeated.

`python tools/test_dfuse_flash.py` runs the flasher against a model of the bootloader, including power loss at
every step.

## 2. Use it: the Claude Code status display

1. Pair the watch in Windows Bluetooth settings and note its outgoing COM port (the daemon assumes `COM4`).
2. Start the daemon:
   ```
   python liveview_daemon.py
   ```
   Use `--com COM5` for another port. `python liveview_daemon.py --set working` sets a state by hand, and
   `http://127.0.0.1:8765/status` shows what it thinks is going on.
3. Add the hooks to Claude Code:
   ```
   python install_hooks.py --check
   python install_hooks.py
   ```
   This adds hooks to `~/.claude/settings.json` that POST every hook event to the daemon on this computer. Those
   events include prompt text and tool input; the daemon listens on `127.0.0.1` only and keeps nothing.
   `python install_hooks.py --remove` takes them out again.

What you see:

| State | Screen | Alert |
|---|---|---|
| Working | ring of dots, time since your prompt | none |
| Needs you | red disc with "!", and why (permission, question, plan ready) | two buzzes |
| Done | green check, time it finished | one buzz |
| Idle | screen off | none |

With several sessions the most urgent one is shown. The screen dims 15 s after each change.
`python tools/test_daemon.py` checks the daemon against a stand-in watch, without hardware.

Known gaps: the daemon does not start by itself, and "needs you" stays until the tool you approved has finished,
because Claude Code sends no event when a permission prompt is answered.

## Other things in here

- `tools/lv.py`: a host link class that also works with stock firmware (it follows the acknowledgement rule that
  keeps a stock watch connected).
- `tools/fw.py`: disassembly queries on your dump (strings, cross-references, callers).
- `tools/emu_check.py`, `tools/test_build1b.py`: run the patched routines in a CPU emulator and compare with stock.
  They need `firmware/analysis/hardware/data_init.bin`, which `firmware/analysis/hardware/unpack_data.py` makes
  from your dump.
- `firmware/NOTES.md`: flash layout, the protocol as the firmware implements it, hardware pins, what was confirmed
  on the watch and what was not.

## Credits

This builds on work others published years ago:

- **Rob Brown**, [RobBrownNZ/LiveView-Firmware](https://github.com/RobBrownNZ/LiveView-Firmware): a disassembly
  listing of the stock firmware and Bluetooth logs. It was the starting point for finding things in the firmware.
- **GottZ**, [GottZ/olvfw](https://github.com/GottZ/olvfw): an open firmware for the LiveView on ChibiOS, and a
  source of hardware details.
- **Andrew de Quincey**: the first open implementation of the LiveView protocol (`LiveViewMessages.py` and
  `LiveViewServer.py`, in the adqmisc archive). The message format and ids used here come from it.

None of their code is included here.

The reverse engineering, the firmware patches, the flasher, the daemon and this text were written by **Claude**
(Anthropic's Claude Code, model Claude Fable 5.2). The watch's owner supplied the watch, the direction, the
button presses and the testing.

Not affiliated with Sony or Anthropic. "LiveView" is Sony's product name.

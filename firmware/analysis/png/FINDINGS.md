# LiveView MN800 stock firmware: PNG decoder and the DISPLAYBITMAP path

Image: `stock/firmware_20261225-214247_a.bin` at 0x08003000 (SWRV 1.0.A.0.16). Static analysis only;
nothing here was tried on the watch. Addresses are in that image. "Proven" means read directly from
the disassembly; "inferred" and "not determined" are marked.

## 1. Answer in one paragraph

The decoder is not picky about the PNG encoding at all. It rejects on **decoded size**:
`width * height * channels` must be <= the output buffer size the caller passes. For DISPLAYBITMAP
(message 19) that size is 0x4C98 = 19608 bytes. A 128x128 RGB image needs 49152 bytes and RGBA 65536,
so the decoder swaps in a built-in 48x48 PNG (white box, dark "!") and decodes that instead. That is
the only way the "!" is ever produced. Fix: send 8-bit palette or greyscale (128x128 = 16384 bytes),
or send RGB in strips of at most 50 rows, and keep each message <= 10000 bytes.

## 2. Code path from message 19 to the panel (proven)

| step | address | what happens |
|---|---|---|
| receive | 0x080056D2, 0x080057C4 | RFCOMM bytes appended to the RX buffer 0x200007D4; read size is `0x2710 - count` |
| frame check | 0x0800588E..0x080058AE | payload length (big-endian at +2) + 6 must be < 0x2711, else the buffer count is zeroed (message dropped) |
| stall timeout | 0x080058E8..0x08005908 | an incomplete message is discarded after 5000 ms without new bytes |
| parse | 0x08024460..0x0802448E | id 19: x -> 0x2000EEE2, y -> 0x2000EEE4, flag -> 0x2000EF09, PNG pointer = buffer+9 -> 0x2000EF04, length = payload length - 9 -> 0x2000EF00 (that is the true PNG length minus 6) |
| gate | 0x08005922 | the id 19 branch is only reached if byte 0x2000F250 is non-zero; it is set at 0x08006066 by SETMENUSIZE when the size is 0 |
| ACK | 0x08005954 | message 20 is sent **before** decoding, so an ACK says nothing about the image |
| flag | 0x0800595C..0x08005966 | the third payload byte must be exactly 1, otherwise nothing is drawn |
| decode | 0x08005968..0x08005982 | `decode(png, out=0x20003AB0, len, outsize=0x4C98, &ihdr_ptr 0x2000F128)` -> 0x08014FD0 |
| draw | 0x08005986..0x080059A8 | if the result is negative nothing is drawn; otherwise `0x0801BC8C(x, y, pixels, ihdr, 0)` -> blit 0x0801B694 with w, h taken from IHDR |

## 3. Decoder 0x08014FD0 (LodePNG-derived unfilter and Huffman code, custom chunk walk)

Signature: `r0` PNG (must be writable RAM), `r1` output buffer, `r2` length, `r3` output buffer size,
`[sp]` pointer that receives the address of the IHDR copy. Returns 1, or -1 / -2 on error.
State lives at 0x2000B964: IHDR copy +0x120, palette count +0x140, palette +0x144 (768 bytes),
bit reader +0x13C/+0x444/+0x448/+0x44C, Huffman trees +0x470 and +0xB34.

Proven checks, in order:

1. Length >= 16, 8-byte signature equals the table at 0x08032C80 (0x08014FFE..0x0801501E).
2. First chunk must be `IHDR` with length >= 13 (0x08015090..0x08015098). It is copied to RAM.
3. IHDR filter-method byte must be 0 (0x080150B2). The compression-method byte is not looked at.
4. Channel count from the colour type, table at 0x080150C6: 0->1, 2->3, 3->1, 4->2, 6->4, 7->2, 1 and 5 -> 0.
5. **Size check** (0x080150E0..0x08015124): if `outsize >= width*height*channels` continue. Otherwise:
   if `outsize <= 0x900` return -1; else if enough input remains (PNG >= 144 bytes for message 19),
   copy the 129-byte resource at 0x08032D40 over the input and restart decoding it (0x08014FEA);
   else return -1. Bit depth is not part of this check.
6. Chunk loop (0x08015150): the type is compared against exactly four values (0x080151BA..0x080151D8):
   `IDAT`, `IEND`, `PLTE`, `bKGD`. Everything else, including `tRNS`, is skipped. **No CRC is ever read.**
   - `IDAT`: data is appended in place at the start of the PNG buffer (0x08015268), so multiple IDAT
     chunks are supported and the input buffer is destroyed.
   - `PLTE`: length must be a multiple of 3 with 1..256 entries, else -1 (0x080151DC..0x080151FA).
   - `IEND`: ends the walk; decoding starts.
   - The walk subtracts only 8 from the remaining length per chunk, and when the length test fails it
     loops instead of returning (0x0801514C..0x08015154). A PNG with no IEND hangs the watch. Valid
     PNGs never hit this.
7. zlib header (0x08015294..0x080152B6): only `CMF & 0x0F == 8` is tested. The window-size nibble,
   FCHECK and FLEVEL are ignored. If FDICT is set the code skips 8 bytes and carries on without a
   dictionary, which cannot work.
8. Inflate (0x080152CC..0x08015662): stored (0x0801533E; NLEN not verified; returns -2 if it would
   overflow), fixed (0x08014A64) and dynamic (0x080146D0) blocks; block type 3 -> -1. Back-references
   copy from the output buffer itself, so any distance up to 32768 works regardless of CMF. Distance
   code >= 30 -> -1. A literal written at position >= outsize -> -1 (0x080153FC). Match copies are not
   bounds-checked. **No Adler-32 check.**
9. Unfilter 0x08014EC0: `channels * bitdepth` must be non-zero; interlace byte must be 0, else -1
   (0x08014F90). Each row goes through 0x08014AEC into a 512-byte stack buffer, so a row may not
   exceed 512 bytes. Filter types 0..4 are all implemented; any other value -> -1 (0x08014EBA).
   Result: tightly packed `width*height*channels` bytes at the start of the output buffer.

Colour type 7 is a non-standard mode that packs RGB888 to two bytes per pixel during inflate
(0x08015404..0x08015458). Its row-compaction loop (0x08014EFE..0x08014F14) accumulates a wrong offset
and neither blit has a case for type 7, so it is unusable. Why it exists: not determined.

## 4. Blit 0x0801B694 and the display (proven unless marked)

- Bytes per pixel = `channels * bitdepth >> 3` (0x0801B6F6..0x0801B706). With bit depth 1, 2 or 4 this
  is 0 and every pixel reads the first byte, so **only 8-bit images render**.
- Per colour type (table 0x0801B7D2): 0 grey; 2 RGB; 3 palette lookup through 0x080144F8 (index beyond
  the palette -> black); 6 uses the RGB bytes and never reads alpha; 4 uses the grey value as its own
  alpha (v*v/255), which is wrong. The palette is global decoder state, shared by all images.
- Conversion at 0x0801B858: `(R>>3)<<11 | (G>>2)<<5 | B>>3`, i.e. RGB565.
- Destination rectangle is (x, y, IHDR width, IHDR height), clipped by 0x0802B914 (default clip
  0,0,128,128 from .data) and to 128 (0x0801B732, 0x0801B740). x and y are unsigned bytes.
- Output goes through a driver table reached via 0x2000FE28 (initial value 0x2000FEE4, unpacked from
  the .data image; see `datainit.py`): set window 0x08010BD1, start 0x08010D6D, put pixel 0x08010DDD,
  end 0x08010DED. Set-window sends command 0x0A with eight nibbles (x0, x1, y0, y1), then command 0x05
  with a direction byte; start sends 0x0C and switches SPI1 (0x40013000) to 16-bit frames; each pixel
  is one 16-bit write to SPI1 DR. **There is no frame buffer in RAM, and partial updates at (x, y)
  are the native mode**: only the window is touched.
- Set-window adds an offset from 0x2000F0C4/0x2000F0C8 and wraps x at 128 and y at 160.
  Inferred: the panel RAM is 128x160 and the offset is used for scrolling.
- Not determined: the controller type. The code shows only the command bytes above; nothing names
  S6E13B3.

## 5. Buffers and limits (proven)

| item | value | evidence |
|---|---|---|
| RX buffer | 0x200007D4, 10000 bytes | 0x080056D2 |
| largest message, header included | 10000 bytes | 0x08005898..0x080058A0 |
| largest PNG in message 19 | 9991 bytes | 10000 - 6 - 3 |
| decode buffer for message 19 | 0x20003AB0, 19608 bytes (= 129 x 152) | 0x0800596E, 0x08005978 |
| decode buffer for every other image call I checked | 4096 bytes | `mov r3,#0x1000` at 0x08004C56, 0x080077B8, 0x080077EE, 0x080078AA, 0x08008848, 0x08008918, 0x08008A0C, 0x08008A90, 0x08008B6A, 0x08008C7A, 0x08009164, 0x080091C4, 0x080158CE |
| DISPLAYPANEL (message 5) image | 4096 bytes, drawn centred | 0x08008C4C..0x08008CD2 |
| row buffer | 512 bytes on the stack | 0x08014EC4, 0x08014FB0 |
| placeholder | 0x08032D40, 129 bytes, 48x48 palette, 2 colours | 0x08014FEC |

What fits in message 19 (8-bit only; also `height*(width*channels+1) <= 19608` for the inflated stream):

| format | max pixels | examples |
|---|---|---|
| palette (type 3) or grey (type 0) | 19608 | 128x128 fits |
| RGB (type 2) | 6536 | 128x50, 80x80 |
| RGBA (type 6, alpha ignored) | 4902 | 70x70 |

128x51 RGB passes the size check (19584) but inflates to 19635 bytes: depending on whether the last
bytes come from literals or a match it is rejected or overruns the buffer by 27 bytes. Use 50 rows.

Images over 4096 decoded bytes sent to the other paths (menu icons, panel, status bar) get the "!"
too: RGB up to 36x36, palette up to 64x64.

Not traced: the size passed by the callers at 0x08007440..0x08007652 (`[r4,#0x68]`) and
0x08007BBA..0x080084A8 (`[r,#0x24]`), which are fields of a structure, not constants.

Inferred: the 19608-byte object at 0x20003AB0 has other fields from 0x20004AB0 (alert data, used at
0x08005E5A and in 0x08015C8C). A message-19 image larger than 4096 decoded bytes overwrites them.
That looks intended in bitmap mode but I did not check what reads them afterwards.

## 6. Survey of the PNGs (script: `png_survey.py`)

30 PNGs are embedded (plus a bare signature table at 0x08032C80). D/F/S = dynamic/fixed/stored block.

| where | bytes | WxH | ct | bd | il | CMF FLG | IDAT | blocks | max dist | filters | PLTE | w*h*ch | other chunks |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 0x0800D5E0 | 3820 | 24x24 | 3 | 8 | 0 | 78 DA | 1 | DF | 552 | 0 | 256 | 576 | pHYs iCCP cHRM |
| 0x0800E4CC | 1307 | 36x24 | 3 | 8 | 0 | 38 4F | 1 | D | 818 | 0 | 256 | 864 | sRGB gAMA cHRM tEXt |
| 0x08010F54 | 297 | 128x1 | 2 | 8 | 0 | 28 53 | 1 | D | 123 | 1 | - | 384 | sRGB gAMA cHRM tEXt |
| 0x08011080 | 494 | 15x19 | 2 | 8 | 0 | 38 4F | 1 | D | 276 | 0,1 | - | 855 | sRGB gAMA cHRM tEXt |
| 0x08011270 | 3783 | 23x20 | 3 | 8 | 0 | 78 DA | 1 | DF | 361 | 0 | 256 | 460 | pHYs iCCP cHRM |
| 0x0801331C | 602 | 30x39 | 3 | 8 | 0 | 78 DA | 1 | DFF | 372 | 0 | 57 | 1170 | tEXt |
| 0x08013578 | 505 | 19x19 | 3 | 8 | 0 | 78 DA | 1 | DFF | 120 | 0 | 66 | 361 | tEXt |
| 0x08013774 | 1211 | 43x43 | 3 | 8 | 0 | 48 4B | 1 | D | 1144 | 0 | 256 | 1849 | - |
| 0x08013C30 | 2211 | 43x43 | 3 | 8 | 0 | 78 DA | 1 | FFF | 1848 | 0 | 256 | 1849 | tEXt iTXt |
| 0x080187D4 | 3955 | 102x69 | 3 | 8 | 0 | 78 DA | 1 | DFF | 6181 | 0 | 256 | 7038 | tEXt iTXt |
| 0x0801FED0 | 2659 | 48x48 | 6 | 8 | 0 | 78 DA | 1 | DFF | 8685 | 1,2,4 | - | 9216 | tEXt |
| 0x08022DA8 | 307 | 19x9 | 3 | 8 | 0 | 78 DA | 1 | DFF | 110 | 0 | 30 | 171 | tEXt |
| 0x08022EDC | 284 | 17x9 | 3 | 8 | 0 | 78 DA | 1 | DFF | 85 | 0 | 26 | 153 | tEXt |
| 0x08027604 | 1665 | 24x24 | 3 | 8 | 0 | 78 DA | 1 | DFF | 552 | 0 | 123 | 576 | tEXt iTXt |
| 0x0802A134 | 1474 | 19x19 | 3 | 8 | 0 | 78 DA | 1 | FFF | 253 | 0 | 115 | 361 | tEXt iTXt |
| 0x0802E0C8 | 795 | 19x19 | 3 | 8 | 0 | 78 DA | 1 | FFF | 326 | 0 | 154 | 361 | tEXt |
| 0x0802E6F4 | 701 | 19x19 | 3 | 8 | 0 | 78 DA | 1 | FFF | 327 | 0 | 129 | 361 | tEXt |
| 0x0802EC70 | 693 | 19x19 | 3 | 8 | 0 | 78 DA | 1 | FFF | 275 | 0 | 124 | 361 | tEXt |
| 0x0802EF28 | 690 | 19x19 | 3 | 8 | 0 | 78 DA | 1 | FFF | 326 | 0 | 125 | 361 | tEXt |
| 0x0802F490 | 685 | 19x19 | 3 | 8 | 0 | 78 DA | 1 | FFF | 253 | 0 | 123 | 361 | tEXt |
| 0x08030154 | 614 | 19x19 | 3 | 8 | 0 | 78 DA | 1 | FFF | 296 | 0 | 109 | 361 | tEXt |
| 0x08031394 | 453 | 19x19 | 3 | 8 | 0 | 78 DA | 1 | DFF | 296 | 0 | 68 | 361 | tEXt |
| 0x0803155C | 449 | 19x19 | 3 | 8 | 0 | 78 DA | 1 | FFF | 296 | 0 | 68 | 361 | tEXt |
| 0x08031720 | 451 | 19x19 | 3 | 8 | 0 | 78 DA | 1 | FFF | 296 | 0 | 68 | 361 | tEXt |
| 0x08031A98 | 423 | 19x19 | 3 | 8 | 0 | 78 DA | 1 | FFF | 296 | 0 | 63 | 361 | tEXt |
| 0x08032420 | 375 | 19x19 | 3 | 8 | 0 | 78 DA | 1 | FFF | 296 | 0 | 51 | 361 | tEXt |
| 0x08032D40 | 129 | 48x48 | 3 | 8 | 0 | 78 DA | 1 | FFF | 1813 | 0 | 2 | 2304 | - |
| 0x08033030 | 291 | 19x19 | 3 | 8 | 0 | 78 DA | 1 | FFF | 296 | 0 | 32 | 361 | tEXt |
| 0x08033154 | 291 | 19x19 | 3 | 8 | 0 | 78 DA | 1 | FFF | 296 | 0 | 32 | 361 | tEXt |
| 0x08033278 | 279 | 15x19 | 2 | 8 | 0 | 38 4F | 1 | D | 735 | 0 | - | 855 | sRGB gAMA cHRM tEXt |
| test36.png | 337 | 36x36 | 2 | 8 | 0 | 48 89 | 1 | D | 3693 | 1,2,4 | - | 3888 | sBIT pHYs |
| test128.png | 1199 | 128x128 | 2 | 8 | 0 | 78 9C | 1 | D | 23885 | 1,2,4 | - | 49152 | sBIT pHYs |

What the accepted set has in common: 8-bit, non-interlaced, types 2 and 3, one IDAT. Everything else
varies (window nibble 2, 3, 4 and 7; fixed and dynamic blocks; filters 0, 1, 2, 4; many ancillary
chunks), which matches the code ignoring all of it.

Three entries need a note:
- 0x080187D4 (102x69, 7038 bytes) is the boot logo; it is decoded with its own large buffer
  (0x08016602..0x08016616, buffer 0x200007D4 of 0x90C7 bytes from 0x08004DB2).
- 0x0801FED0 (48x48 RGBA) is never decoded on the watch; it is sent out over Bluetooth in 500-byte
  pieces (0x08029294).
- **test128.png would get the "!" on this firmware** (49152 > 19608, and > 4096). In the reference
  `LiveViewServer.py` it is loaded but never sent; every call uses `testPng` (test36). So there is no
  evidence it ever worked. test36.png is 3888 bytes decoded and fits even the 4096-byte paths.

`fw_model.py` is a Python model of the decoder and blit written from the disassembly. It decodes all
30 embedded PNGs identically to a standards decode, classifies test36 as OK and test128 plus my
128x128 RGB/RGBA test images as placeholder. It is a cross-check of my reading, not an emulation.

## 7. Recipe (encoder: `lv_png.py`)

A PNG the watch will draw from message 19:
- signature, `IHDR`, optional `PLTE`, one `IDAT`, `IEND`; nothing else needed;
- bit depth 8; colour type 3 (1..256 palette entries), 0, or 2; interlace 0;
- ordinary `zlib.compress` output (no preset dictionary); any level; any filter type 0..4;
- `width*height*channels <= 19608` and `height*(width*channels+1) <= 19608`;
- file <= 9991 bytes; message payload is `x, y, 1, PNG`; SETMENUSIZE(0) first.

Full screen:
- up to 256 colours: one 128x128 palette PNG, if it compresses to <= 9991 bytes;
- otherwise RGB strips of <= 50 rows at (0, y), one message each. `lv_png.encode_tiles()` does this,
  masks pixels to RGB565 precision first (the blit discards those bits anyway) and shrinks strips
  until each fits. Random noise needs 5 strips; a gradient needs 3 of about 200 bytes.

Small images for the other messages (5, 26, 33): same rules with 4096 instead of 19608.

```python
import struct, zlib

def lv_png(w, h, rgb):                      # rgb: w*h*3 bytes; needs h*(w*3+1) <= 19608
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    rows = b"".join(b"\x00" + rgb[y*w*3:(y+1)*w*3] for y in range(h))
    assert w * h * 3 <= 19608 and len(rows) <= 19608
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))
    assert len(png) <= 9991
    return png
```

## 8. Confidence and open points

- That the "!" comes from the size check at 0x08015122, and that 128x128 RGB/RGBA can never pass it:
  high. It is a direct read of the code, the placeholder resource renders as a white box with "!",
  and it explains all three failed attempts without any other assumption.
- That the recipe images will display correctly: fairly high, untested. The remaining risk is
  something outside the decoder that I did not read, such as the watch being busy long enough during
  decode and SPI output to upset the link, or the overwritten area from 0x20004AB0 mattering.
- Send strips one at a time and wait for each message-20 ACK. Back-to-back messages are handled by
  the buffer shuffle at 0x0800639E, but I did not analyse flow control below it.

Not determined: decode and draw time; the controller identity; the purpose of colour type 7; the
buffer sizes of the two structure-driven callers listed in section 5.

## 9. Files in this folder

- `lv_png.py` encoder (`encode_png`, `encode_tiles`, `display_bitmap_message`); `python lv_png.py` self-test.
- `fw_model.py` decoder/blit model; `python fw_model.py FILE.png` predicts what the watch does.
- `png_survey.py` produces the table in section 6. `datainit.py` unpacks the .data init image.
  `peek.py` hex dump. `findvt.py` function-pointer table scan.
- `dec_08014fd0.txt`, `parser_08024340.txt`, `blit_0801b694.txt`, `draw_0801bc8c.txt`, `huff.txt`: listings.

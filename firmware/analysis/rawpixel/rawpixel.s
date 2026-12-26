@ rawpixel.s - host message 0x60 "DRAWRAW" for the Sony Ericsson LiveView MN800, stock firmware 1.0.A.0.16
@
@ Thumb-2, assembled with keystone at 0x08035B40 (erased flash after the stock image). No literal pool, no RAM
@ of its own: 24 bytes of stack only. Every numeric branch target is an absolute address in the stock image.
@ patches.py holds the assembled bytes; `python patches.py` re-assembles this file and compares.
@
@ Message:  60 04 <len:4, big-endian>  x  y  w  h  <w*h pixels, 2 bytes each, RGB565 big-endian, row by row>
@ Reply:    61 04 00 00 00 01 <result>   0 = drawn, 1 = bad arguments (nothing drawn, mode unchanged)
@
@ Entered by the one patched instruction, 0x0800591C `bl 0x08024340` -> `bl 0x08035B40`, i.e. in place of the
@ message parser:  r0 = receive buffer 0x200007D4, r1 = bytes in it, lr = 0x08005921, r6 (caller) = 2.

drawraw_hook:
    ldrb.w  r12, [r0]               @ message id. r12 is the only register touched on this path
    cmp.w   r12, #0x60
    beq     drawraw
    b.w     0x08024340              @ any other id: the stock parser, entered with r0-r3, sp and lr as before

drawraw:
    push    {r3, r4, r5, r6, r7, lr}    @ [sp] (the r3 slot) is scratch: 5th argument of set-window, then the reply byte
    mov     r4, r0                  @ r4 = message
    mov     r5, r1                  @ r5 = bytes in the buffer
    bl      0x08024340              @ stock parser, for its acknowledgement bookkeeping (0x080243B2..0x080243D8).
                                    @ 0x60 is not in its list: it sends nothing and returns -1 (0x08024798)

    @ framing. The state machine has already established all of this (0x0800586A..0x080058D0); it is checked
    @ again here so that this routine by itself never reads past the received bytes, and so that a message left
    @ in the buffer by a link drop (the link-down path zeroes the byte count, 0x08005550) is ignored
    cmp     r5, #6
    blo     done
    ldrb    r0, [r4, #1]
    cmp     r0, #4
    bne     done
    adds    r0, r4, #2
    bl      0x08024204              @ r0 = payload length (leaf routine, uses r0-r3)
    movw    r1, #9994               @ 10000-byte buffer less the 6-byte header
    cmp     r0, r1
    bhi     done
    adds    r1, r0, #6
    cmp     r1, r5
    bhi     done

    @ arguments: 1 <= w, 1 <= h, x + w <= 128, y + h <= 128, payload exactly 4 + 2*w*h bytes
    movs    r6, #1                  @ r6 = result; 1 = bad arguments
    cmp     r0, #4
    blo     reply
    ldrb    r2, [r4, #8]            @ w
    ldrb    r3, [r4, #9]            @ h
    cmp     r2, #0
    beq     reply
    cmp     r3, #0
    beq     reply
    ldrb    r1, [r4, #6]            @ x
    adds    r1, r1, r2
    cmp     r1, #128
    bhi     reply
    ldrb    r1, [r4, #7]            @ y
    adds    r1, r1, r3
    cmp     r1, #128
    bhi     reply
    mul     r7, r2, r3              @ r7 = pixel count, 1..16384
    lsls    r1, r7, #1
    adds    r1, r1, #4
    cmp     r1, r0
    bne     reply

    @ picture mode?
    movw    r5, #0xF000
    movt    r5, #0x2000             @ r5 = 0x2000F000
    ldrb.w  r0, [r5, #0x250]        @ 0x2000F250: 1 after SETMENUSIZE(0)
    cmp     r0, #0
    bne     draw

    @ Not in picture mode. Do what the handlers of message 23 [0] (0x0800600E..0x08006072) and of message
    @ 64 [0x64] (0x080246C0..0x080246C4) do, same calls and same stores, without their replies.
    bl      0x08007DBC              @ first call of the 23 handler (stops the menu text animations); leaf, r0-r2
    movs    r0, #0
    movs    r1, #1
    strb.w  r0, [r5, #0x0A0]        @ 0x2000F0A0 = 0     (0x08006012)
    str.w   r0, [r5, #0x20C]        @ 0x2000F20C = 0     (0x0800601A)
    str.w   r0, [r5, #0x11C]        @ 0x2000F11C = 0     (0x08006020)
    strb.w  r1, [r5, #0x27C]        @ 0x2000F27C = 1     (0x08006028)
    strb.w  r0, [r5, #0x27E]        @ menu size 0        (0x0800602E)
    strb.w  r1, [r5, #0x262]        @ 0x2000F262 = 1     (0x0800605E)
    strb.w  r1, [r5, #0x250]        @ picture mode on    (0x08006066)
    strb.w  r0, [r5, #0xFA0]        @ 0x2000FFA0 = 0     (0x0800606E)
    movs    r0, #0x64
    strb.w  r0, [r5, #0xFA8]        @ screen mode 0x64: on, full brightness, dim/off timers disabled
    @ Draw nothing yet: the panel may be powered down. Leave the message in the buffer and go to the head of
    @ the main loop with the caller's frame and r4-r11 restored. The receive state (r6) is still 2, which is
    @ the state the stock loop is in on the pass before it parses any message. During that pass the loop sets
    @ the display state from the screen mode (0x080051B6) and tick switches the panel on (0x0801D2EE); then the
    @ parser call site runs again, this routine is re-entered, finds picture mode set and draws.
    pop     {r3, r4, r5, r6, r7, lr}
    b.w     0x0800507A

draw:
    movs    r0, #0
    str     r0, [sp]                @ 5th argument of set-window (direction byte): 0, as the blit passes (0x0801B748)
    ldrb    r0, [r4, #6]            @ x
    ldrb    r1, [r4, #7]            @ y
    ldrb    r2, [r4, #8]            @ w
    ldrb    r3, [r4, #9]            @ h
    movw    r5, #0xFE28
    movt    r5, #0x2000             @ r5 = 0x2000FE28: pointer to the current display driver, as the blit uses it
    ldr     r6, [r5]
    ldr     r6, [r6, #4]
    blx     r6                      @ set window (x, y, w, h, 0)
    ldr     r0, [r5]
    ldr     r0, [r0, #8]
    blx     r0                      @ start: command 0x0C, chip select stays low, SPI1 switched to 16-bit frames
    adds    r4, #10                 @ r4 = first pixel
pixel:
    ldrb    r0, [r4], #1
    ldrb    r1, [r4], #1
    orr.w   r0, r1, r0, lsl #8      @ RGB565, high byte first
    ldr     r1, [r5]
    ldr     r1, [r1, #12]
    blx     r1                      @ one pixel
    subs    r7, r7, #1
    bne     pixel
    ldr     r0, [r5]
    ldr     r0, [r0, #16]
    blx     r0                      @ end: chip select high, SPI1 back to 8-bit frames
    movs    r6, #0                  @ result: drawn

reply:
    strb.w  r6, [sp]
    mov     r1, sp
    movs    r0, #0x61
    movs    r2, #1
    movs    r3, #1
    bl      0x08024890              @ send(id 0x61, &result, 1 byte, no acknowledgement expected)
done:
    mvn     r0, #0                  @ -1: nothing left for the state machine to do; it consumes the message (0x0800639E)
    pop     {r3, r4, r5, r6, r7, pc}

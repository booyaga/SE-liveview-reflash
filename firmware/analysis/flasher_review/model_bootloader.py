"""Model of the LiveView DFU bootloader written from its CODE (boot_20261225-214247_a.bin), not from ST's demo.

Offline only: no USB, no COM port. Every behaviour below carries the address of the code it was read from.
It is a model of the DFU class layer + flash driver + the STM32F1 flash rules the driver relies on:

  * FLASH_ErasePage 0x080020A8 / FLASH_ProgramWord 0x080020E4 start with FLASH_GetStatus (0x0800213C); if
    FLASH_SR shows PGERR or WRPRTERR they return without doing anything. Nothing in the bootloader ever writes
    FLASH_SR, so those flags are sticky until reset.
  * a halfword can be programmed only if it reads 0xFFFF (or the new value is 0x0000); otherwise PGERR.
  * erase acts on the 2 kB page that contains the address written to FLASH_AR.

`power_budget` counts halfword programs and page erases; when it runs out PowerLoss is raised with flash left
exactly as far as the real loop (ascending words, low halfword first) would have got.
"""
import struct

FLASH_BASE, FLASH_SIZE, PAGE = 0x08000000, 0x40000, 0x800
IDLE, DNLOAD_SYNC, DNBUSY, DNLOAD_IDLE, MANIFEST_SYNC, MANIFEST, MANIFEST_WAIT_RESET, UPLOAD_IDLE, ERROR = 2, 3, 4, 5, 6, 7, 8, 9, 10
DNLOAD, UPLOAD, GETSTATUS, CLRSTATUS, GETSTATE, ABORT = 1, 2, 3, 4, 5, 6


class Stall(IOError):
    """The bootloader answered the request with a STALL handshake (pyusb would raise USBError)."""


class PowerLoss(IOError):
    pass


class Gone(IOError):
    """Device has reset (manifest) or hard-faulted and no longer answers."""


class ModelBootloader:
    def __init__(self, boot, app_area_and_device_pages):
        self.mem = bytearray(boot + app_area_and_device_pages)
        assert len(self.mem) == FLASH_SIZE
        self.reset_ram()
        self.sr_pgerr = self.sr_wrprterr = False
        self.wrp_pages = set()           # page addresses that are write protected (option bytes), for experiments
        self.power_budget = None         # number of halfword programs / page erases before power is lost
        self.gone = None
        self.log = []                    # ("erase", page) / ("prog", addr, nbytes) / ("skip-erase", a) / ("skip-prog", a)
        self.partial_data_stage = None   # (bytes_delivered) -> next DNLOAD data stage dies after that many bytes

    # .data/.bss are re-initialised by Reset_Handler (0x08002B64 -> SetupRAM 0x08002AD4, table 0x08002A90)
    def reset_ram(self):
        self.state = IDLE                # 0x20000838; main() 0x0800163C sets dfuIDLE, status OK
        self.status = [0, 0, 0, 0, IDLE, 0]   # 0x20000830
        self.buf = bytearray(0x408)      # MAL_Buffer 0x20000400
        self.wBlockNum = 0               # 0x2000093C
        self.wlength = 0                 # 0x20000940
        self.manifest_state = 0          # 0x20000944
        self.pointer = 0x08003000        # 0x20000948, initial value in .data (flash 0x08002DE0)
        self.stream_mode = 0             # 0x2000094C
        self.hdr = bytearray(8)          # 0x20000930..37 element header being collected
        self.big0 = 0                    # 0x20000938 "block 0 longer than 256 bytes" -> 10 s poll time
        self.elems_left = 0              # 0x20000939
        self.leftover = 0                # 0x2000093A
        self.hdr_n = 0                   # 0x2000093B
        self.elem_addr = 0               # 0x20000958
        self.elem_off = 0                # 0x2000095C
        self.elem_rem = 0                # 0x20000960
        self.save4 = bytearray(4)        # 0x20000964

    # ---------------------------------------------------------------- flash driver
    def _spend(self):
        if self.power_budget is not None:
            if self.power_budget == 0:
                self.gone = "power"
                raise PowerLoss("power lost")
            self.power_budget -= 1

    def _flash_status_ok(self):          # FLASH_GetStatus 0x0800213C: PGERR -> 2, WRPRTERR -> 3, else 4
        return not (self.sr_pgerr or self.sr_wrprterr)

    def flash_erase_page(self, addr):    # 0x080020A8; address goes to FLASH_AR unmodified (0x080020C4)
        if not self._flash_status_ok():
            self.log.append(("skip-erase", addr))
            return
        if not (FLASH_BASE <= addr < FLASH_BASE + FLASH_SIZE):
            return                       # FPEC ignores it; not modelled further
        page = addr & ~(PAGE - 1)
        if page in self.wrp_pages:
            self.sr_wrprterr = True
            return
        self._spend()
        o = page - FLASH_BASE
        self.mem[o:o + PAGE] = b"\xff" * PAGE
        self.log.append(("erase", page))

    def _prog_half(self, addr, value):
        if not (FLASH_BASE <= addr < FLASH_BASE + FLASH_SIZE - 1):
            self.gone = "hardfault"      # write to an unmapped address: BusFault -> HardFault loop 0x08002B7E
            raise Gone("hard fault")
        page = addr & ~(PAGE - 1)
        if page in self.wrp_pages:
            self.sr_wrprterr = True
            return False
        o = addr - FLASH_BASE
        cur = self.mem[o] | self.mem[o + 1] << 8
        if cur != 0xFFFF and value != 0:
            self.sr_pgerr = True
            return False
        self._spend()
        self.mem[o], self.mem[o + 1] = value & 0xFF, value >> 8
        return True

    def flash_program_word(self, addr, word):   # 0x080020E4; return value is ignored by the caller (0x080029D0)
        if not self._flash_status_ok():
            self.log.append(("skip-prog", addr))
            return
        if self._prog_half(addr, word & 0xFFFF):            # 0x08002126 strh r4,[r5]
            self._prog_half(addr + 2, word >> 16)           # 0x0800210C..0x08002114

    def mal_erase(self, addr):           # 0x080026B4 -> 0x08002998: no address check at all
        self.flash_erase_page(addr)

    def mal_write(self, addr, length):   # 0x080026B8 -> 0x080029A4: no address check at all
        if length & 3:                   # 0x080029AC: pad MAL_Buffer with 0xFF up to a multiple of 4
            top = (length & 0xFFFC) + 4
            for i in range(length, top):
                self.buf[i] = 0xFF
        self.log.append(("prog", addr, length))
        for i in range(0, length, 4):    # 0x080029CC..0x080029DA ascending, word by word
            self.flash_program_word(addr + i, struct.unpack_from("<I", self.buf, i)[0])

    # ---------------------------------------------------------------- vendor .dfu stream, 0x08000DB4
    def _stream(self):
        b = self.buf
        if not self.stream_mode:
            if self.wlength <= 0x11C:                       # 0x08000DC0 cmp #0x11C / bls -> return
                return
            if bytes(b[0:6]) == b"DfuSe\x01":               # 0x08000DC6 memcmp with 0x08002BFC, 6 bytes
                self.stream_mode = 1
                self.elems_left = b[281]                    # 0x08000DD6
                a = 0x08003000
                while a < 0x0803E800:                       # 0x08000DDC..0x08000DEC
                    self.mal_erase(a)
                    a += PAGE
                self.big0 = 0
                n = self.wlength - 285
                b[0:n] = b[285:285 + n]
                self.wlength = n
            if not self.stream_mode:
                return
        else:
            self.big0 = 0
        while True:
            if self.wlength == 0:
                break
            if self.leftover:                               # 0x08000E34
                n = self.wlength
                b[self.leftover:self.leftover + n] = bytes(b[0:n])
                b[0:self.leftover] = self.save4[0:self.leftover]
                self.wlength += self.leftover
                self.leftover = 0
            if self.elem_rem == 0:                          # 0x08000E62
                if self.hdr_n < 8:
                    take = min(8 - self.hdr_n, self.wlength)
                    self.hdr[self.hdr_n:self.hdr_n + take] = b[0:take]
                    self.hdr_n += take
                    n = self.wlength - take
                    b[0:n] = bytes(b[take:take + n])
                    self.wlength = n
                if self.hdr_n == 8:
                    self.elem_addr, self.elem_rem = struct.unpack("<II", self.hdr)
                    self.elem_off = 0
                    self.elems_left = (self.elems_left - 1) & 0xFF
            if self.wlength == 0:                           # 0x08000EDA
                break
            if self.elem_rem == 0:
                continue
            if self.wlength < self.elem_rem:                # 0x08000EE4
                if self.wlength & 3:
                    self.leftover = self.wlength & 3
                    self.wlength -= self.leftover
                    self.save4[0:self.leftover] = b[self.wlength:self.wlength + self.leftover]
                self.mal_write((self.elem_addr + self.elem_off) & 0xFFFFFFFF, self.wlength)   # 0x08000F80
                self.elem_off += self.wlength
                self.elem_rem -= self.wlength
                self.wlength = 0
                break
            keep = None                                     # 0x08000F2A
            if self.elem_rem & 3:
                k = self.elem_rem & ~3
                keep = bytes(b[k:k + 4])
            self.mal_write((self.elem_addr + self.elem_off) & 0xFFFFFFFF, self.elem_rem)
            if keep is not None:
                k = self.elem_rem & ~3
                b[k:k + 4] = keep
            n = self.wlength - self.elem_rem
            b[0:n] = bytes(b[self.elem_rem:self.elem_rem + n])
            self.wlength = n
            self.elem_rem = 0
            self.elem_off = 0
            self.hdr_n = 0
        if self.elem_rem == 0 and self.elems_left == 0:     # 0x08000F1A
            self.stream_mode = 0

    # ---------------------------------------------------------------- DFU_Status_Out, 0x080009DA
    def _status_out(self):
        if self.state == DNBUSY:
            do_write = False
            if self.wBlockNum != 0 and not self.stream_mode:        # 0x080009F2..0x080009F8
                do_write = True
            else:
                self._stream()                                      # 0x080009FA
                if not self.stream_mode:                            # 0x080009FE
                    if self.wBlockNum != 0:                         # 0x08000A04
                        do_write = True
                    else:
                        cmd = self.buf[0]
                        if cmd == 0x21 and self.wlength == 5:       # 0x08000A14..0x08000A1C
                            self.pointer = struct.unpack_from("<I", self.buf, 1)[0]
                        elif cmd == 0x41 and self.wlength == 5:     # 0x08000A22..0x08000A2E
                            self.pointer = struct.unpack_from("<I", self.buf, 1)[0]
                            self.mal_erase(self.pointer)
            if do_write and self.wBlockNum >= 2:                    # 0x08000A34..0x08000A44
                self.mal_write((self.pointer + ((self.wBlockNum - 2) << 10)) & 0xFFFFFFFF, self.wlength)
            self.wlength = 0                                        # 0x08000A48
            self.wBlockNum = 0
            self.state = DNLOAD_SYNC
            self.status[1:5] = [0, 0, 0, DNLOAD_SYNC]
        elif self.state == MANIFEST:                                # 0x08000A5E -> 0x08000D78
            self.manifest_state = 0
            # Config_Descriptor[20] = 0x09: bitManifestationTolerant clear -> dfuMANIFEST-WAIT-RESET + NVIC reset
            self.state = MANIFEST_WAIT_RESET
            self.gone = "reset"                                     # 0x08001C14 SYSRESETREQ

    # ---------------------------------------------------------------- GETSTATUS copy routine, 0x08000CF0
    def _getstatus_copy(self):
        if self.state == DNLOAD_SYNC:
            if self.wlength != 0:
                self.state = DNBUSY
                self.status[4] = DNBUSY
                if self.big0:                                       # MAL_GetStatus 0x080026DC
                    poll = 10000
                elif self.wBlockNum == 0 and self.buf[0] == 0x41:
                    poll = 100                                      # table 0x08002B94 entry [2][0]
                else:
                    poll = 104                                      # table entry [2][1]
                self.status[1:4] = [poll & 0xFF, poll >> 8, 0]
            else:
                self.state = DNLOAD_IDLE
                self.status[1:5] = [0, 0, 0, DNLOAD_IDLE]
        elif self.state == MANIFEST_SYNC:
            if self.manifest_state == 1:
                self.state = MANIFEST
                self.status[1:5] = [1, 0, 0, MANIFEST]
            # manifestation tolerant branch not reachable (attribute bit clear)

    # ---------------------------------------------------------------- the control endpoint
    def ctrl_transfer(self, rt, req, value, index, data, timeout=None):
        if self.gone:
            raise Gone(self.gone)
        if rt & 0x7F != 0x21:
            raise Stall("not a class/interface request")
        if rt & 0x80:
            length = data
            if req == GETSTATUS:                    # any state
                self._getstatus_copy()              # called with Length 0 from DFU_Data_Setup 0x08000AD8 ...
                self._getstatus_copy()              # ... and again from DataStageIn 0x080004D0
                out = bytes(self.status[:min(length, 6)])
                self._status_out()                  # host status stage -> Out0_Process -> 0x080009DA
                return out
            if req == GETSTATE:
                return bytes([self.state])
            if req == UPLOAD:
                if length == 0:                     # NoData path 0x08000B24: any state -> dfuIDLE
                    self.state = IDLE
                    self.status[1:5] = [0, 0, 0, IDLE]
                    return b""
                if self.state not in (IDLE, UPLOAD_IDLE):           # 0x08000A9A..0x08000AA0
                    raise Stall(f"UPLOAD in state {self.state}")
                self.wBlockNum, self.wlength = value, length        # 0x08000BF4..0x08000C0C (shared variables!)
                if value == 0:
                    self.state = IDLE if length >= 4 else UPLOAD_IDLE
                    self.status[1:5] = [0, 0, 0, self.state]
                    self.buf[0:3] = b"\x00\x21\x41"
                    return bytes(self.buf[0:3][:length])
                if value >= 2:
                    self.state = UPLOAD_IDLE
                    self.status[1:5] = [0, 0, 0, UPLOAD_IDLE]
                    addr = (self.pointer + ((value - 2) << 10)) & 0xFFFFFFFF
                    if addr & 0xFC000000 != 0x08000000:             # MAL_Read 0x080026BC returns 0
                        addr = FLASH_BASE                           # reads from address 0 = alias of flash start
                    o = addr - FLASH_BASE
                    return bytes(self.mem[o:o + length])
                self.state = 0x0F                                   # 0x08000C7A (ST's own slip: a status code)
                self.status[1:5] = [0, 0, 0, 0x0F]
                raise Stall("UPLOAD block 1")
            raise Stall(f"IN request {req}")
        # host to device
        payload = bytes(data) if data else b""
        if req == DNLOAD and payload:
            if self.state not in (IDLE, DNLOAD_IDLE):               # 0x08000AAE..0x08000AB4
                raise Stall(f"DNLOAD in state {self.state}")
            self.state = DNLOAD_SYNC                                # at SETUP time, 0x08000AB6
            self.status[4] = DNLOAD_SYNC
            self.wBlockNum, self.wlength = value, len(payload)      # 0x08000C96..0x08000CAC
            n = len(payload)
            if self.partial_data_stage is not None:
                n = min(n, self.partial_data_stage)
                self.partial_data_stage = None
                self.buf[0:n] = payload[0:n]
                if value == 0 and n > 256:
                    self.big0 = 1
                raise IOError("transfer died in the data stage")
            self.buf[0:n] = payload
            if value == 0 and n > 256:                              # 0x08000CC8..0x08000CD0
                self.big0 = 1
            return n
        if req == DNLOAD:                                           # zero length, 0x08000B0A
            if self.state not in (IDLE, DNLOAD_IDLE):
                raise Stall(f"zero-length DNLOAD in state {self.state}")
            self.manifest_state = 1
            self.state = MANIFEST_SYNC
            self.status[1:5] = [0, 0, 0, MANIFEST_SYNC]
            return 0
        if req == CLRSTATUS:                                        # 0x08000B30
            if self.state == ERROR:
                self.state = IDLE
                self.status[0:6] = [0, 0, 0, 0, IDLE, 0]
            else:
                self.state = ERROR
                self.status[0:6] = [14, 0, 0, 0, ERROR, 0]
            return 0
        if req == ABORT:                                            # 0x08000B56
            if self.state in (IDLE, DNLOAD_SYNC, DNLOAD_IDLE, MANIFEST_SYNC, UPLOAD_IDLE):
                self.state = IDLE
                self.status[0:6] = [0, 0, 0, 0, IDLE, 0]
                self.wBlockNum = 0
                self.wlength = 0
            return 0
        raise Stall(f"OUT request {req}")

    # ---------------------------------------------------------------- what main() does with the application
    def app_startable(self):             # 0x0800161E..0x0800162A
        return (struct.unpack_from("<I", self.mem, 0x3000)[0] & 0x2FFE0000) == 0x20000000

    def app(self):
        return bytes(self.mem[0x3000:0x3E800])

    def outside(self):
        return bytes(self.mem[:0x3000]) + bytes(self.mem[0x3E800:])

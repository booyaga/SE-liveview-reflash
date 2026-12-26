"""Ask the watch for its firmware version over Bluetooth.

  python tools/version_check.py [COM4]

Follows the acknowledge rule (44 [id], then message 10) for everything the watch sends.
"""
import struct
import sys
import time

import serial

PORT = sys.argv[1] if len(sys.argv) > 1 else "COM4"


def frame(msg_id, payload=b""):
    return struct.pack(">BBL", msg_id, 4, len(payload)) + payload


def main():
    for attempt in range(5):
        try:
            port = serial.Serial(PORT, 115200, timeout=0.05, write_timeout=4)
            break
        except serial.SerialException as e:
            print(f"attempt {attempt + 1}: could not connect ({str(e)[:60]})", flush=True)
            time.sleep(4)
    else:
        sys.exit("RESULT: could not reach the watch")
    buf, version, end = b"", None, time.time() + 6
    try:
        port.write(frame(68, b"\x00"))
        while time.time() < end and version is None:
            buf += port.read(256)
            while len(buf) >= 6:
                msg_id, _, n = struct.unpack(">BBL", buf[:6])
                if len(buf) < 6 + n:
                    break
                payload, buf = buf[6:6 + n], buf[6 + n:]
                if msg_id != 44:
                    port.write(frame(44, bytes([msg_id])) + frame(10))
                if msg_id == 69:
                    version = payload.decode("latin-1")
        print("RESULT:", version if version else "connected, but no version reply")
    except serial.SerialException as e:
        print(f"RESULT: link failed ({e})")
    finally:
        port.close()


if __name__ == "__main__":
    main()

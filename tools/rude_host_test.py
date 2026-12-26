"""Does the watch hang up on a host that never acknowledges anything?

  python tools/rude_host_test.py [COM4]

Connects, sends one capabilities request, never acknowledges the answer, stays silent for 8 s, then asks for
the firmware version. Stock firmware drops the link 3 s after its unanswered message; build 1a must still answer.
"""
import struct
import sys
import time

import serial

PORT = sys.argv[1] if len(sys.argv) > 1 else "COM4"


def frame(msg_id, payload=b""):
    return struct.pack(">BBL", msg_id, 4, len(payload)) + payload


def read_frames(port, seconds, t0, buf=b""):
    out, end = [], time.time() + seconds
    while time.time() < end:
        buf += port.read(256)
        while len(buf) >= 6:
            msg_id, _, n = struct.unpack(">BBL", buf[:6])
            if len(buf) < 6 + n:
                break
            out.append((time.time() - t0, msg_id, buf[6:6 + n]))
            buf = buf[6 + n:]
    return out


def main():
    for attempt in range(4):
        try:
            port = serial.Serial(PORT, 115200, timeout=0.05, write_timeout=4)
            break
        except serial.SerialException:
            print("open failed, retrying"); time.sleep(3)
    else:
        sys.exit("RESULT: could not reach the watch")
    t0 = time.time()
    try:
        port.write(frame(1, b"\x050.0.3"))
        got = read_frames(port, 8.0, t0)
        for t, i, p in got:
            print(f"{t:5.1f}s watch sent message {i} ({len(p)} bytes); not acknowledged")
        if not got:
            sys.exit("RESULT: no answer to the first request")
        print(f"{time.time()-t0:5.1f}s silent period over, asking for the version")
        port.write(frame(68, b"\x00"))
        reply = [p for t, i, p in read_frames(port, 5.0, t0) if i == 69]
        if reply:
            print("RESULT: link still up, version", reply[0].decode("latin-1"))
        else:
            print("RESULT: no reply, the watch has dropped the link")
    except serial.SerialException as e:
        print(f"{time.time()-t0:5.1f}s RESULT: link failed ({e})")
    finally:
        port.close()


if __name__ == "__main__":
    main()

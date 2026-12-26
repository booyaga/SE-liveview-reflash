"""Probe a Sony Ericsson LiveView over the PC's own Bluetooth (Windows, Python 3.9+).

  python liveview_probe.py                    list paired Bluetooth devices
  python liveview_probe.py <name or address>  try to connect and say hello

It tries each RFCOMM channel in turn. On the first one that accepts, it sends
the LiveView "get capabilities" request and prints whatever the watch answers.
Nothing is written to the watch beyond that one request.
"""
import argparse
import re
import socket
import struct
import subprocess
import sys
import time

# Message layout as in Andrew de Quincey's LiveViewMessages.py:
#   1 byte message id, 1 byte header length (4), 4 bytes payload length (big endian), payload
MSG_GETCAPS = 1
MSG_GETCAPS_RESP = 2
MSG_ACK = 44
CLIENT_SOFTWARE_VERSION = b"0.0.3"


def encode(msg_id, payload):
    return struct.pack(">BBL", msg_id, 4, len(payload)) + payload


def paired_devices():
    """Return {address: name} for devices Windows has paired, e.g. '00:11:22:AA:BB:CC'."""
    cmd = (
        "Get-PnpDevice -Class Bluetooth | "
        "ForEach-Object { $_.InstanceId + '|' + $_.FriendlyName }"
    )
    out = subprocess.run(
        ["powershell", "-NoProfile", "-Command", cmd],
        capture_output=True, text=True, check=True,
    ).stdout
    devices = {}
    for line in out.splitlines():
        m = re.match(r"BTHENUM\\DEV_([0-9A-F]{12})\\[^|]*\|(.*)", line.strip(), re.I)
        if m:
            raw = m.group(1).upper()
            addr = ":".join(raw[i:i + 2] for i in range(0, 12, 2))
            devices[addr] = m.group(2).strip()
    return devices


def resolve(target, devices):
    if re.fullmatch(r"([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}", target):
        return target.upper().replace("-", ":")
    matches = [a for a, n in devices.items() if target.lower() in n.lower()]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        sys.exit(f"No paired device with '{target}' in its name. Run without arguments to list them.")
    sys.exit(f"'{target}' matches several devices: {', '.join(matches)}. Use the address.")


def hexdump(data):
    return " ".join(f"{b:02x}" for b in data)


def describe(data):
    """Split a received buffer into LiveView messages where it parses as such."""
    pos = 0
    while len(data) - pos >= 6:
        msg_id, hdr_len, length = struct.unpack(">BBL", data[pos:pos + 6])
        if hdr_len != 4 or pos + 6 + length > len(data):
            break
        payload = data[pos + 6:pos + 6 + length]
        label = {MSG_GETCAPS_RESP: "capabilities", MSG_ACK: "ack"}.get(msg_id, "unknown")
        print(f"    message id {msg_id} ({label}), {length} byte payload: {hexdump(payload)}")
        if msg_id == MSG_GETCAPS_RESP and length >= 10:
            w, h, sw, sh = payload[0:4]
            print(f"      screen {w}x{h}, status bar {sw}x{sh}")
            text = bytes(b for b in payload[9:] if 32 <= b < 127).decode("ascii")
            if text:
                print(f"      readable tail: {text!r}")
        pos += 6 + length
    if pos < len(data):
        print(f"    unparsed: {hexdump(data[pos:])}")


def try_channel(addr, channel, connect_timeout, read_seconds):
    s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
    s.settimeout(connect_timeout)
    started = time.time()
    try:
        s.connect((addr, channel))
    except OSError as e:
        s.close()
        print(f"  channel {channel:2d}: no ({e.__class__.__name__}: {e}) after {time.time() - started:.1f}s")
        return False

    print(f"  channel {channel:2d}: CONNECTED after {time.time() - started:.1f}s")
    try:
        hello = encode(MSG_GETCAPS, bytes([len(CLIENT_SOFTWARE_VERSION)]) + CLIENT_SOFTWARE_VERSION)
        s.sendall(hello)
        print(f"    sent get-capabilities: {hexdump(hello)}")
        s.settimeout(1.0)
        received = b""
        deadline = time.time() + read_seconds
        while time.time() < deadline:
            try:
                chunk = s.recv(4096)
            except socket.timeout:
                continue
            if not chunk:
                print("    watch closed the connection")
                break
            received += chunk
            print(f"    received {len(chunk)} bytes: {hexdump(chunk)}")
        if received:
            describe(received)
        else:
            print(f"    connected, but nothing came back in {read_seconds:.0f}s")
    except OSError as e:
        print(f"    error after connecting: {e}")
    finally:
        s.close()
    return True


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("target", nargs="?", help="part of the device name, or its address AA:BB:CC:DD:EE:FF")
    ap.add_argument("--channels", default="1-30", help="RFCOMM channels to try, e.g. 1-30 or 1,4,7 (default 1-30)")
    ap.add_argument("--timeout", type=float, default=8.0, help="seconds to wait for each connect (default 8)")
    ap.add_argument("--read", type=float, default=6.0, help="seconds to listen after connecting (default 6)")
    ap.add_argument("--all", action="store_true", help="keep trying channels after the first that connects")
    args = ap.parse_args()

    if not hasattr(socket, "AF_BLUETOOTH"):
        sys.exit("This Python has no Bluetooth socket support.")

    devices = paired_devices()
    if not args.target:
        if not devices:
            print("No paired Bluetooth devices found.")
        for addr, name in devices.items():
            print(f"{addr}  {name}")
        return

    channels = []
    for part in args.channels.split(","):
        lo, _, hi = part.partition("-")
        channels += range(int(lo), int(hi or lo) + 1)

    addr = resolve(args.target, devices)
    print(f"Probing {addr} ({devices.get(addr, 'not in paired list')})")
    found = False
    for ch in channels:
        if try_channel(addr, ch, args.timeout, args.read):
            found = True
            if not args.all:
                break
    if not found:
        print("No channel accepted a connection. The watch probably wants to dial in to the PC instead.")


if __name__ == "__main__":
    main()

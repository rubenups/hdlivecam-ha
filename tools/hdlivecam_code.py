#!/usr/bin/env python3
"""Find the owner code of an HDlivecam camera in a capture of your phone.

The HDlivecam app proves to the camera that it is the owner with a short code,
sent in clear on your local network each time it opens a session. Capture
that traffic once (PCAPdroid on Android, no root needed; see the README), then:

    python hdlivecam_code.py capture.pcap

It prints the camera id and the values to type in Home Assistant. Works with
.pcap and .pcapng files. Standard library only; it only reads the file.
Keep the code private: anyone on your network with it can watch your camera.
"""

from __future__ import annotations

import string
import struct
import sys

AUTH_HEADER = b"\x23\x00\x00\x01\x00\xb8"  # session request of the app (184 bytes)
PRINTABLE = set(string.printable) - set("\r\n\t\x0b\x0c")


def _field(message: bytes, offset: int) -> str:
    raw = message[offset : offset + 16].split(b"\0", 1)[0]
    return raw.decode("latin1")


def find_codes(data: bytes) -> list[dict[str, str]]:
    found: dict[tuple, dict[str, str]] = {}
    start = 0
    while True:
        index = data.find(AUTH_HEADER, start)
        if index < 0:
            break
        start = index + 1
        message = data[index : index + 0xB8]
        if len(message) < 0xB8 or message[8:11] != b"\x02\x01\x01":
            continue
        values = {
            "did": _field(message, 0x6C),
            "token": _field(message, 0x34),
            "srcid": _field(message, 0x48),
            "srcid2": _field(message, 0x58),
        }
        if not values["did"] or not values["token"]:
            continue
        if not all(c in PRINTABLE for value in values.values() for c in value):
            continue
        found[tuple(values.values())] = values
    return list(found.values())


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    try:
        with open(sys.argv[1], "rb") as handle:
            data = handle.read()
    except OSError as err:
        print(f"Cannot read {sys.argv[1]}: {err}")
        return 2
    magic = struct.unpack("<I", data[:4])[0] if len(data) >= 4 else 0
    if magic not in (0xA1B2C3D4, 0xD4C3B2A1, 0xA1B23C4D, 0x4D3CB2A1, 0x0A0D0D0A):
        print("Warning: this does not look like a .pcap/.pcapng file; searching anyway.")
    codes = find_codes(data)
    if not codes:
        print(
            "No owner code found. Make sure the capture was running while the app showed the\n"
            "live video of the camera, with the phone on the same network as the camera."
        )
        return 1
    for values in codes:
        print(f"Camera {values['did']}")
        print(f"  Owner code: {values['token']}")
        same = values["srcid"] == values["token"]
        print(f"  User id:    {'(same as the owner code: leave it empty)' if same else values['srcid']}")
        print(f"  Short id:   {values['srcid2'] or '(empty)'}")
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())

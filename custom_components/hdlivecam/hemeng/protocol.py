"""Hemeng / Huiyun local protocol (cameras of the HDlivecam app): builders and parsers.

Worked out for interoperability, from the traffic of the camera with its own app.
Everything here is pure (no sockets), so it can be tested without a camera.

Only the commands in ALLOWED_COMMANDS can be built. Some commands of this
protocol format the SD card (0x11) or reboot the camera (0x47): they are not
in the list and build_command() refuses them.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
import struct

DISCOVERY_PORT = 5564  # UDP port the camera listens on for search beacons
MAGIC = b"\x23\x00"
START_CODE = b"\x00\x00\x00\x01"

# Message categories (third byte of every message)
CAT_CONTROL = 0  # session control: sub 1 = auth request, sub 2 = auth accepted
CAT_MEDIA = 1  # sub 1 = live media, sub 2 = SD recording media
CAT_STREAM = 3  # stream control (teardown)
CAT_DESCRIBE = 4  # stream requests and their answers
CAT_COMMAND = 5  # JSON commands (Cmd_*)
CAT_CONFIG = 6  # configuration sections (Cfg_*)

# cat5 commands. The camera answers with opcode + 1 and echoes "id".
OP_GET_TIME = 0x0D
OP_SET_TIME = 0x0F
OP_GET_SDCARD = 0x13
OP_GET_NETINFO_EX = 0x21
OP_GET_CALENDAR = 0x2D
OP_GET_AXIS = 0x2F
OP_SET_RECORD_STREAM = 0x49

READ_COMMANDS = frozenset(
    {OP_GET_TIME, OP_GET_SDCARD, OP_GET_NETINFO_EX, OP_GET_CALENDAR, OP_GET_AXIS}
)
WRITE_COMMANDS = frozenset({OP_SET_TIME, OP_SET_RECORD_STREAM})
ALLOWED_COMMANDS = READ_COMMANDS | WRITE_COMMANDS

# cat6 configuration sections (read only)
CFG_COMPANY = 0x01
CFG_DEVICE = 0x02
CFG_CAMERA = 0x08
CFG_MIC = 0x10
ALLOWED_CONFIG = frozenset({CFG_COMPANY, CFG_DEVICE, CFG_CAMERA, CFG_MIC})

# Audio types of the camera (CFG_MIC "audiotype" / live describe) -> RTP
AUDIO_FORMATS = {4: (0, "PCMU"), 3: (8, "PCMA")}
VIDEO_CODECS = {3: "h264", 4: "h265"}

LIVE_CHANNEL = 2  # our channel id for the live stream request


def _fixed(value: str | bytes, size: int = 16) -> bytes:
    raw = value.encode("latin1") if isinstance(value, str) else value
    return (raw + b"\0" * size)[:size]


def _cstr(data: bytes, offset: int, size: int) -> str:
    raw = data[offset : offset + size]
    end = raw.find(b"\0")
    return raw[: end if end >= 0 else size].decode("latin1")


def _message(cat: int, sub: int, chan: int, body: bytes) -> bytes:
    return bytes([0x23, 0x00, cat, sub]) + struct.pack(">HH", 8 + len(body), chan) + body


# ------------------------------------------------------------------ discovery
@dataclass(frozen=True)
class Announce:
    """What a camera says about itself when it sees a search beacon."""

    host: str
    did: str
    group: str
    tcp_port: int
    udp_port: int


def build_discovery(app_tcp: int, app_udp: int) -> bytes:
    """Search beacon (256 bytes). The camera answers to `app_udp` and only
    accepts a session while it keeps receiving these (about one per second)."""
    msg = bytearray(0x100)
    msg[0:4] = bytes([0x23, 0x00, 0x02, 0x01])
    msg[8:10] = struct.pack("<H", 0x0102)
    msg[12:14] = struct.pack(">H", app_tcp & 0xFFFF)
    msg[14:16] = struct.pack(">H", app_udp & 0xFFFF)
    return bytes(msg)


def parse_announce(data: bytes, host: str) -> Announce | None:
    if len(data) < 0x4C or data[0] != 0x23 or data[2] != 0x02 or data[3] not in (0x10, 0x40):
        return None
    did = _cstr(data, 0x24, 0x10)
    if not did:
        return None
    return Announce(
        host=host,
        did=did,
        group=_cstr(data, 0x38, 0x14),
        tcp_port=struct.unpack_from(">H", data, 0x0C)[0],
        udp_port=struct.unpack_from(">H", data, 0x0E)[0],
    )


# ------------------------------------------------------------------- session
def build_auth_request(did: str, token: str, srcid: str, srcid2: str) -> bytes:
    """TestRequest (cat0/sub1, 184 bytes) with the owner credential."""
    msg = bytearray(0xB8)
    msg[0:4] = bytes([0x23, 0x00, 0x00, 0x01])
    msg[4:6] = struct.pack(">H", 0xB8)
    msg[8] = 0x02
    msg[9] = 1  # entity type: device
    msg[10] = 1  # slot type: direct LAN
    msg[0x34:0x44] = _fixed(token)
    msg[0x48:0x58] = _fixed(srcid)
    msg[0x58:0x68] = _fixed(srcid2)
    msg[0x6C:0x7C] = _fixed(did)
    return bytes(msg)


def build_describe_live(streamid: int = 0, audio: bool = True, camid: int = 0) -> bytes:
    """Ask for the live stream. streamid 0 = main (1920x1080), 1 = sub (640x360)."""
    text = (
        "HM_DESCRIBE_LIVE VERSION=1.0\r\n"
        f"param:camid={camid}:streamid={streamid}:micid={0 if audio else -1}:\r\n\r\n"
    ).encode()
    msg = bytearray(0x20C)
    msg[0:4] = bytes([0x23, 0x00, CAT_DESCRIBE, 0x05])
    msg[4:6] = struct.pack(">H", 0x20C)
    msg[6:8] = struct.pack(">H", LIVE_CHANNEL)
    msg[8] = 1  # live
    msg[9] = 1
    msg[12 : 12 + len(text)] = text
    return bytes(msg)


def build_stream_teardown(chan: int) -> bytes:
    """Stop a stream we did not open (an old SD download the camera still sends)."""
    return _message(CAT_STREAM, 0x05, chan, b"HM_TEARDOWN VERSION=1.0\r\nparam:code=1\r\n\r\n")


# ------------------------------------------------------------------ commands
def build_command(opcode: int, reqid: int, **fields: object) -> bytes:
    """cat5 command: opcode BE32 | json length BE32 | compact JSON (string values)."""
    if opcode not in ALLOWED_COMMANDS:
        raise ValueError(f"command 0x{opcode:02X} is not allowed")
    obj = {"id": str(reqid)}
    obj.update({key: str(value) for key, value in fields.items()})
    raw = json.dumps(obj, separators=(",", ":")).encode()
    return _message(CAT_COMMAND, 0, 0, struct.pack(">II", opcode, len(raw)) + raw)


def parse_command(body: bytes) -> tuple[int, dict | None] | None:
    """cat5 message (bytes from offset 8) -> (opcode, dict or None)."""
    if len(body) < 8:
        return None
    opcode, length = struct.unpack_from(">II", body, 0)
    raw = bytes(body[8 : 8 + length]).split(b"\0", 1)[0]
    try:
        obj = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return opcode, None
    return opcode, obj if isinstance(obj, dict) else None


def build_get_config(cmdid: int, cfgtype: int) -> bytes:
    """cat6 get: method=1 | cmdid | type | sign=0 (BE32 each)."""
    if cfgtype not in ALLOWED_CONFIG:
        raise ValueError(f"config section 0x{cfgtype:X} is not allowed")
    return _message(CAT_CONFIG, 0, 0, struct.pack(">IIII", 1, cmdid, cfgtype, 0))


def parse_config(body: bytes) -> tuple[int, int, int, int, dict | None] | None:
    """cat6 message -> (method, cmdid, type, status, dict or None)."""
    if len(body) < 16:
        return None
    method, cmdid, cfgtype, status = struct.unpack_from(">IIII", body, 0)
    raw = bytes(body[16:]).split(b"\0", 1)[0].strip()
    obj = None
    if raw:
        try:
            obj = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            obj = None
    return method, cmdid, cfgtype, status, obj if isinstance(obj, dict) else None


def parse_describe(body: bytes) -> tuple[str | None, tuple[int, str, int] | None]:
    """Live describe answer -> (codec or None, (rtp payload type, name, rate) or None)."""
    codec = None
    audio = None
    match = re.search(rb"v_type=(\d+)", body)
    if match:
        codec = VIDEO_CODECS.get(int(match.group(1)), "h264")
    match = re.search(rb"describe_audio:type=(\d+):sample=(\d+)", body)
    if match and int(match.group(1)) in AUDIO_FORMATS:
        payload_type, name = AUDIO_FORMATS[int(match.group(1))]
        audio = (payload_type, name, int(match.group(2)))
    return codec, audio


# ------------------------------------------------------------------- framing
class SlotParser:
    """Splits the TCP byte stream into messages.

    Header: 23 00 | cat | sub | total length BE16 | channel BE16. Yields
    (cat, sub, channel, bytes from offset 8)."""

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, data: bytes) -> list[tuple[int, int, int, bytes]]:
        buf = self._buf
        buf += data
        out = []
        while True:
            start = buf.find(MAGIC)
            if start < 0:
                del buf[:-1]
                break
            if start:
                del buf[:start]
            if len(buf) < 8:
                break
            total = struct.unpack_from(">H", buf, 4)[0]
            if total < 8:
                del buf[:2]
                continue
            if len(buf) < total:
                break
            out.append((buf[2], buf[3], struct.unpack_from(">H", buf, 6)[0], bytes(buf[8:total])))
            del buf[:total]
        return out


class MediaAssembler:
    """Joins the fragments of one media type (1 = video, 2 = audio).

    Fragment header (from offset 8): seq BE16 | flags | type. flags 0x08 =
    first fragment (then size BE32, timestamp ms BE32, data); 0x04 = last
    fragment; flags >> 4 == 1 marks a video keyframe."""

    def __init__(self, media_type: int) -> None:
        self.media_type = media_type
        self._data = bytearray()
        self._size = 0
        self._ts = 0
        self._key = False
        self._open = False

    def feed(self, body: bytes) -> tuple[bytes, int, bool] | None:
        """-> (frame, timestamp ms, keyframe) when a frame is complete."""
        if len(body) < 4 or body[3] != self.media_type:
            return None
        flags = body[2]
        if flags & 0x08:
            if len(body) < 12:
                return None
            self._size, self._ts = struct.unpack_from(">II", body, 4)
            self._key = (flags >> 4) == 1
            self._data = bytearray(body[12:])
            self._open = True
        elif self._open:
            self._data += body[4:]
        else:
            return None
        if not flags & 0x04:
            return None
        self._open = False
        frame = bytes(self._data)
        if frame and (self._size == 0 or len(frame) == self._size):
            return frame, self._ts, self._key
        return None


def split_nals(frame: bytes) -> list[bytes]:
    """Annex-B access unit -> NAL units without start codes."""
    if not (frame.startswith(b"\x00\x00\x01") or frame.startswith(START_CODE)):
        frame = START_CODE + frame
    nals = []
    for part in frame.split(b"\x00\x00\x01"):
        # a 4-byte start code (or padding) leaves zeros at the end of the previous NAL
        nal = part.rstrip(b"\x00")
        if nal:
            nals.append(nal)
    return nals

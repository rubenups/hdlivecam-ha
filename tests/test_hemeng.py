"""Tests of the camera library (no camera needed)."""

import base64
from datetime import date, datetime
import hashlib
import json
import struct

import pytest

from hemeng import MediaHub, summarize
from hemeng.protocol import (
    OP_GET_TIME,
    MediaAssembler,
    SlotParser,
    build_auth_request,
    build_command,
    build_describe_live,
    build_discovery,
    build_get_config,
    parse_announce,
    parse_command,
    parse_config,
    parse_describe,
    split_nals,
)
from hemeng.rtsp import RtpPacker, RtspServer, build_sdp


@pytest.mark.parametrize("opcode", [0x11, 0x47, 0x81, 0x0B, 0x7D])
def test_dangerous_commands_cannot_be_built(opcode):
    with pytest.raises(ValueError):
        build_command(opcode, 1)


def test_command_roundtrip():
    msg = build_command(OP_GET_TIME, 65540)
    assert msg[:4] == b"\x23\x00\x05\x00"
    assert struct.unpack(">H", msg[4:6])[0] == len(msg)
    opcode, obj = parse_command(msg[8:])
    assert opcode == OP_GET_TIME and obj == {"id": "65540"}


def test_config_request_and_answer():
    assert len(build_get_config(7, 0x02)) == 24
    with pytest.raises(ValueError):
        build_get_config(7, 0x400)
    body = struct.pack(">IIII", 2, 7, 2, 0) + json.dumps({"battery": "1"}).encode() + b"\0"
    assert parse_config(body) == (2, 7, 2, 0, {"battery": "1"})


def test_fixed_messages():
    assert len(build_discovery(0x2121, 5584)) == 256
    auth = build_auth_request("DID123", "0123456789abcdef", "0123456789abcdef", "jud")
    assert len(auth) == 0xB8 and auth[0x34:0x44] == b"0123456789abcdef" and auth[0x6C:0x72] == b"DID123"
    live = build_describe_live(0, audio=False)
    assert len(live) == 0x20C and b"micid=-1" in live


def test_announce():
    data = bytearray(0x60)
    data[0:4] = b"\x23\x00\x02\x10"
    data[0x0C:0x0E] = struct.pack(">H", 8493)
    data[0x24:0x2A] = b"ABC123"
    announce = parse_announce(bytes(data), "192.168.1.50")
    assert announce.did == "ABC123" and announce.tcp_port == 8493
    assert parse_announce(b"\x00" * 0x60, "x") is None


def test_slot_parser_split_and_garbage():
    one = build_command(OP_GET_TIME, 1)
    two = build_command(OP_GET_TIME, 2)
    parser = SlotParser()
    stream = b"junk" + one + two
    out = parser.feed(stream[:10]) + parser.feed(stream[10:])
    assert [parse_command(m[3])[1]["id"] for m in out] == ["1", "2"]


def test_media_assembler():
    asm = MediaAssembler(1)
    frame = b"\x00\x00\x00\x01\x67abc\x00\x00\x00\x01\x68de\x00\x00\x01\x65" + b"x" * 50
    first = b"\x00\x01" + bytes([0x18, 1]) + struct.pack(">II", len(frame), 1234) + frame[:20]
    last = b"\x00\x02" + bytes([0x04, 1]) + frame[20:]
    assert asm.feed(first) is None
    assert asm.feed(last) == (frame, 1234, True)
    assert [n[0] for n in split_nals(frame)] == [0x67, 0x68, 0x65]


def test_describe():
    codec, audio = parse_describe(b"v_type=3:...describe_audio:type=4:sample=8000:")
    assert codec == "h264" and audio == (0, "PCMU", 8000)


def test_fu_a_fragmentation():
    packer = RtpPacker(0, 96, 90000)
    out = []
    packer.nal(b"\x65" + b"z" * 5000, 0, True, "h264", out)
    assert len(out) == 4
    assert all(p[0:1] == b"$" for p in out)
    assert out[0][16] == 0x7C  # FU-A indicator
    assert out[0][17] & 0x80 and out[-1][17] & 0x40  # start and end bits
    assert out[-1][5] & 0x80  # marker on the last packet


def test_sdp_has_both_tracks():
    hub = MediaHub()
    hub.on_video(b"\x00\x00\x00\x01\x67\x4d\x00\x2a\x00\x00\x00\x01\x68\xee", 0, True)
    hub.on_audio(b"\xff" * 320, 0)
    assert hub.ready.is_set() and hub.audio == (0, "PCMU", 8000)
    sdp = build_sdp(hub, "127.0.0.1")
    assert "profile-level-id=4d002a" in sdp and "PCMU/8000" in sdp


def test_digest_auth():
    server = RtspServer(None, 0, username="user", password="secret")
    nonce = server._nonce()
    ha1 = hashlib.md5(b"user:HDlivecam:secret").hexdigest()
    ha2 = hashlib.md5(b"DESCRIBE:rtsp://h/cam").hexdigest()
    good = hashlib.md5(f"{ha1}:{nonce}:{ha2}".encode()).hexdigest()
    header = f'Digest username="user", realm="HDlivecam", nonce="{nonce}", uri="rtsp://h/cam", response="{good}"'
    assert server._authorized("DESCRIBE", {"authorization": header})
    assert not server._authorized("DESCRIBE", {"authorization": header.replace(good, "0" * 32)})
    basic = "Basic " + base64.b64encode(b"user:secret").decode()
    assert server._authorized("DESCRIBE", {"authorization": basic})
    assert not server._authorized("DESCRIBE", {})


def test_summarize():
    raw = {
        "did": "X",
        "device": {"battery": "1", "powerlevel": "87", "powersupply": "0", "sdcard": "1", "appversion": "v1"},
        "camera": {"camlist": [{"recordstreamtype": "0", "streamlist": [{"streamid": "0", "width": "1920", "height": "1080"}]}]},
        "sdcard": {"total": "120570", "free": "20434"},
        "network": {"netinfo": [{"connect": "1", "ssid": "home", "sigstrength": "90", "ip": "192.168.1.50", "mac": "aa"}]},
        "time": "2026-12-04 15:05:50",
        "days": ["2026-12-03", "2026-12-04"],
        "segments": [("2026-12-04 14:50:00", 600), ("2026-12-04 15:00:00", 300)],
    }
    out = summarize(raw, datetime(2026, 12, 4, 15, 5, 0))
    assert out["battery"] == 87 and out["sd_quality"] == "hd" and out["sd_days"] == 2
    assert out["sd_oldest_day"] == date(2026, 12, 3)
    assert out["clock_offset"] == 50 and not out["clock_wrong"]
    assert out["sd_last_recording"] == datetime(2026, 12, 4, 15, 5, 0)
    assert out["sd_recording"] and out["wifi_signal"] == 90

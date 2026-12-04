"""Small RTSP server for the camera's live stream (Frigate, go2rtc, VLC, Home Assistant...).

RTP travels inside the RTSP TCP connection (interleaved), so no UDP ports are
needed. Clients that ask for RTP over UDP get "461 Unsupported Transport" and
retry over TCP (ffmpeg does it by itself). Optional user/password (Digest or
Basic). The camera is only asked for video while somebody is watching.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
import secrets
import select
import socket
import struct
import threading
import time

from .camera import Camera, MediaHub

_LOGGER = logging.getLogger(__name__)

CLOCK = 90000
MAX_PAYLOAD = 1400
SR_EVERY = 5.0
NTP_EPOCH = 2208988800
REALM = "HDlivecam"
SERVER = "hdlivecam-ha"
MAX_CLIENTS = 16
NO_MEDIA_TIMEOUT = 30.0


def build_sdp(hub: MediaHub, host: str) -> str:
    pt = 96
    if hub.codec == "h264":
        fmtp = (
            f"a=fmtp:{pt} packetization-mode=1;profile-level-id={hub.sps[1:4].hex()};"
            f"sprop-parameter-sets={base64.b64encode(hub.sps).decode()},"
            f"{base64.b64encode(hub.pps).decode()}"
        )
        rtpmap = f"a=rtpmap:{pt} H264/{CLOCK}"
    else:
        fmtp = (
            f"a=fmtp:{pt} sprop-vps={base64.b64encode(hub.vps).decode()};"
            f"sprop-sps={base64.b64encode(hub.sps).decode()};"
            f"sprop-pps={base64.b64encode(hub.pps).decode()}"
        )
        rtpmap = f"a=rtpmap:{pt} H265/{CLOCK}"
    lines = [
        "v=0",
        f"o=- 0 0 IN IP4 {host}",
        "s=HDlivecam",
        "c=IN IP4 0.0.0.0",
        "t=0 0",
        f"m=video 0 RTP/AVP {pt}",
        rtpmap,
        fmtp,
        "a=control:streamid=0",
    ]
    if hub.audio:
        apt, name, rate = hub.audio
        lines += [f"m=audio 0 RTP/AVP {apt}", f"a=rtpmap:{apt} {name}/{rate}", "a=control:streamid=1"]
    return "\r\n".join(lines) + "\r\n"


class RtpPacker:
    """RTP packets for one track, framed for an interleaved RTSP connection."""

    def __init__(self, channel: int, payload_type: int, clock: int) -> None:
        self.channel = channel
        self.payload_type = payload_type
        self.clock = clock
        self.ssrc = secrets.randbits(32)
        self.seq = secrets.randbits(16)
        self.packets = 0
        self.octets = 0

    def packet(self, payload: bytes, ts: int, marker: bool) -> bytes:
        self.seq = (self.seq + 1) & 0xFFFF
        header = struct.pack(
            ">BBHII",
            0x80,
            (0x80 if marker else 0) | (self.payload_type & 0x7F),
            self.seq,
            ts & 0xFFFFFFFF,
            self.ssrc,
        )
        self.packets += 1
        self.octets += len(payload)
        return b"$" + bytes([self.channel]) + struct.pack(">H", 12 + len(payload)) + header + payload

    def nal(self, nal: bytes, ts: int, marker: bool, codec: str, out: list[bytes]) -> None:
        if len(nal) <= MAX_PAYLOAD:
            out.append(self.packet(nal, ts, marker))
            return
        if codec == "h264":
            head = bytes([(nal[0] & 0xE0) | 28])
            kind = nal[0] & 0x1F
            data = nal[1:]
            size = MAX_PAYLOAD - 2
        else:  # h265 fragmentation unit
            head = bytes([(nal[0] & 0x81) | (49 << 1), nal[1]])
            kind = (nal[0] >> 1) & 0x3F
            data = nal[2:]
            size = MAX_PAYLOAD - 3
        for offset in range(0, len(data), size):
            first = offset == 0
            last = offset + size >= len(data)
            fu = (0x80 if first else 0) | (0x40 if last else 0) | kind
            out.append(self.packet(head + bytes([fu]) + data[offset : offset + size], ts, marker and last))

    def sender_report(self, rtp_ts: int, wall: float) -> bytes:
        """RTCP sender report + SDES: puts both tracks on the same clock."""
        ntp = wall + NTP_EPOCH
        high = int(ntp)
        low = int((ntp - high) * 4294967296.0) & 0xFFFFFFFF
        report = struct.pack(
            ">BBHIIIIII",
            0x80,
            200,
            6,
            self.ssrc,
            high & 0xFFFFFFFF,
            low,
            rtp_ts & 0xFFFFFFFF,
            self.packets & 0xFFFFFFFF,
            self.octets & 0xFFFFFFFF,
        )
        cname = SERVER.encode()
        item = bytes([1, len(cname)]) + cname + b"\x00"
        item += b"\x00" * (-len(item) % 4)
        body = struct.pack(">I", self.ssrc) + item
        sdes = struct.pack(">BBH", 0x81, 202, len(body) // 4) + body
        packet = report + sdes
        return b"$" + bytes([self.channel + 1]) + struct.pack(">H", len(packet)) + packet


class _Reader:
    """RTSP requests coming from one client (interleaved RTCP is skipped)."""

    def __init__(self, conn: socket.socket) -> None:
        self.conn = conn
        self.buf = bytearray()

    def next_request(self) -> tuple[str, str, dict[str, str]] | None:
        buf = self.buf
        while buf:
            if buf[0] == 0x24:  # '$': interleaved packet from the client
                if len(buf) < 4:
                    return None
                size = struct.unpack_from(">H", buf, 2)[0]
                if len(buf) < 4 + size:
                    return None
                del buf[: 4 + size]
                continue
            end = buf.find(b"\r\n\r\n")
            if end < 0:
                if len(buf) > 65536:
                    buf.clear()
                return None
            head = bytes(buf[:end]).decode("latin1", "replace")
            match = re.search(r"(?im)^content-length:\s*(\d+)", head)
            body = int(match.group(1)) if match else 0
            if len(buf) < end + 4 + body:
                return None
            del buf[: end + 4 + body]
            lines = head.split("\r\n")
            parts = lines[0].split(" ")
            headers = {}
            for line in lines[1:]:
                key, sep, value = line.partition(":")
                if sep:
                    headers[key.strip().lower()] = value.strip()
            return parts[0].upper(), parts[1] if len(parts) > 1 else "", headers
        return None

    def wait_request(self, timeout: float) -> tuple[str, str, dict[str, str]] | None:
        deadline = time.monotonic() + timeout
        while True:
            request = self.next_request()
            if request is not None:
                return request
            if time.monotonic() >= deadline:
                return None
            try:
                data = self.conn.recv(65536)
            except TimeoutError:
                continue
            if not data:
                return None
            self.buf += data

    def read_available(self) -> bool:
        """Read what is waiting without blocking. False if the client left."""
        while True:
            ready, _, _ = select.select([self.conn], [], [], 0)
            if not ready:
                return True
            data = self.conn.recv(65536)
            if not data:
                return False
            self.buf += data


class RtspServer:
    """rtsp://<host>:<port>/<anything> serves the camera live stream."""

    def __init__(
        self,
        camera: Camera,
        port: int,
        *,
        host: str = "0.0.0.0",
        username: str = "",
        password: str = "",
        logger: logging.Logger | None = None,
    ) -> None:
        self.camera = camera
        self.port = port
        self.host = host
        self.username = username or ""
        self.password = password or ""
        self._log = logger or _LOGGER
        self._sock: socket.socket | None = None
        self._stopping = threading.Event()
        self._clients: set[socket.socket] = set()
        self._clients_lock = threading.Lock()
        self._nonces: dict[str, float] = {}
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------ lifecycle
    def start(self) -> None:
        """Listen. Raises OSError if the port is taken."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((self.host, self.port))
            sock.listen(8)
        except OSError:
            sock.close()
            raise
        sock.settimeout(1.0)
        self._sock = sock
        self._thread = threading.Thread(target=self._accept_loop, name=f"hdlivecam-rtsp-{self.port}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stopping.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        with self._clients_lock:
            clients = list(self._clients)
        for conn in clients:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(3)

    @property
    def clients(self) -> int:
        return len(self._clients)

    def _accept_loop(self) -> None:
        while not self._stopping.is_set():
            try:
                conn, addr = self._sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            with self._clients_lock:
                if len(self._clients) >= MAX_CLIENTS:
                    conn.close()
                    continue
                self._clients.add(conn)
            threading.Thread(target=self._client, args=(conn, addr), daemon=True).start()

    # ----------------------------------------------------------------- auth
    def _nonce(self) -> str:
        now = time.monotonic()
        if len(self._nonces) > 256:
            self._nonces = {n: t for n, t in self._nonces.items() if now - t < 3600}
        nonce = secrets.token_hex(16)
        self._nonces[nonce] = now
        return nonce

    def _authorized(self, method: str, headers: dict[str, str]) -> bool:
        if not self.username:
            return True
        scheme, _, params = headers.get("authorization", "").partition(" ")
        if scheme.lower() == "basic":
            try:
                user, _, password = base64.b64decode(params.strip()).decode().partition(":")
            except (ValueError, UnicodeDecodeError):
                return False
            return hmac.compare_digest(user, self.username) and hmac.compare_digest(password, self.password)
        if scheme.lower() != "digest":
            return False
        fields = dict(re.findall(r'(\w+)\s*=\s*"?([^",]*)"?', params))
        if fields.get("username") != self.username or fields.get("nonce") not in self._nonces:
            return False

        def md5(text: str) -> str:
            return hashlib.md5(text.encode()).hexdigest()  # noqa: S324 - RTSP digest is MD5

        ha1 = md5(f"{self.username}:{fields.get('realm', REALM)}:{self.password}")
        ha2 = md5(f"{method}:{fields.get('uri', '')}")
        if fields.get("qop"):
            expected = md5(f"{ha1}:{fields['nonce']}:{fields.get('nc')}:{fields.get('cnonce')}:{fields['qop']}:{ha2}")
        else:
            expected = md5(f"{ha1}:{fields['nonce']}:{ha2}")
        return hmac.compare_digest(expected, fields.get("response", ""))

    # --------------------------------------------------------------- client
    def _client(self, conn: socket.socket, addr: tuple) -> None:
        self._log.debug("RTSP client %s connected", addr[0])
        acquired = False
        session_id = secrets.token_hex(8).upper()
        channels: dict[str, int] = {}
        reader = _Reader(conn)
        hub = self.camera.hub

        def send(status: str, cseq: str, extra: str = "", body: bytes = b"") -> None:
            conn.sendall(
                (f"RTSP/1.0 {status}\r\nCSeq: {cseq}\r\nServer: {SERVER}\r\n{extra}\r\n").encode() + body
            )

        try:
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            conn.settimeout(10)
            while not self._stopping.is_set():
                request = reader.wait_request(60)
                if request is None:
                    return
                method, url, headers = request
                cseq = headers.get("cseq", "0")
                if method not in ("OPTIONS", "TEARDOWN") and not self._authorized(method, headers):
                    send(
                        "401 Unauthorized",
                        cseq,
                        f'WWW-Authenticate: Digest realm="{REALM}", nonce="{self._nonce()}"\r\n'
                        f'WWW-Authenticate: Basic realm="{REALM}"\r\n',
                    )
                    continue
                host = conn.getsockname()[0]
                if method == "OPTIONS":
                    send("200 OK", cseq, "Public: OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN, GET_PARAMETER\r\n")
                elif method == "DESCRIBE":
                    if not acquired:
                        self.camera.acquire_live()
                        acquired = True
                    if not hub.ready.wait(12):
                        send("503 Service Unavailable", cseq)
                        continue
                    if self.camera.audio and hub.audio is None:
                        hub.audio_seen.wait(2.5)
                    sdp = build_sdp(hub, host).encode()
                    send(
                        "200 OK",
                        cseq,
                        f"Content-Type: application/sdp\r\nContent-Length: {len(sdp)}\r\n",
                        sdp,
                    )
                elif method == "SETUP":
                    transport = headers.get("transport", "")
                    if "TCP" not in transport.upper():
                        send("461 Unsupported Transport", cseq)
                        continue
                    track = "a" if re.search(r"streamid=1/?$", url) else "v"
                    if track == "a" and not hub.audio:
                        send("404 Not Found", cseq)
                        continue
                    match = re.search(r"interleaved=(\d+)", transport)
                    channel = int(match.group(1)) if match else (2 if track == "a" else 0)
                    channels[track] = channel
                    send(
                        "200 OK",
                        cseq,
                        f"Transport: RTP/AVP/TCP;unicast;interleaved={channel}-{channel + 1}\r\n"
                        f"Session: {session_id};timeout=60\r\n",
                    )
                elif method == "PLAY":
                    if not channels:
                        channels["v"] = 0
                    if not acquired:
                        self.camera.acquire_live()
                        acquired = True
                    base = f"rtsp://{host}:{self.port}/cam"
                    info = f"url={base}/streamid=0"
                    if "a" in channels:
                        info += f",url={base}/streamid=1"
                    send("200 OK", cseq, f"Session: {session_id}\r\nRange: npt=0.000-\r\nRTP-Info: {info}\r\n")
                    self._stream(conn, reader, channels, session_id)
                    return
                elif method in ("GET_PARAMETER", "SET_PARAMETER"):
                    send("200 OK", cseq, f"Session: {session_id}\r\n")
                elif method == "TEARDOWN":
                    send("200 OK", cseq)
                    return
                else:
                    send("405 Method Not Allowed", cseq, "Allow: OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN\r\n")
        except (OSError, ValueError) as err:
            self._log.debug("RTSP client %s: %s", addr[0], err)
        finally:
            if acquired:
                self.camera.release_live()
            with self._clients_lock:
                self._clients.discard(conn)
            try:
                conn.close()
            except OSError:
                pass
            self._log.debug("RTSP client %s left", addr[0])

    def _answer_keepalives(self, conn: socket.socket, reader: _Reader, session_id: str) -> bool:
        """Answer what the client sends while it plays. False when it is done."""
        if not reader.read_available():
            return False
        while (request := reader.next_request()) is not None:
            method, _url, headers = request
            conn.sendall(
                (
                    f"RTSP/1.0 200 OK\r\nCSeq: {headers.get('cseq', '0')}\r\nServer: {SERVER}\r\n"
                    f"Session: {session_id}\r\n\r\n"
                ).encode()
            )
            if method == "TEARDOWN":
                return False
        return True

    def _stream(self, conn: socket.socket, reader: _Reader, channels: dict[str, int], session_id: str) -> None:
        hub = self.camera.hub
        sub = hub.subscribe()
        video = RtpPacker(channels["v"], 96, CLOCK) if "v" in channels else None
        audio = None
        if "a" in channels and hub.audio:
            audio = RtpPacker(channels["a"], hub.audio[0], hub.audio[2])
        started = False
        base = 0
        wall0 = 0.0
        last_ts = -1
        next_sr = 0.0
        next_check = 0.0
        last_item = time.monotonic()
        try:
            while not self._stopping.is_set() and not sub.closed:
                now = time.monotonic()
                if now >= next_check:
                    next_check = now + 0.5
                    if not self._answer_keepalives(conn, reader, session_id):
                        return
                item = sub.get(0.5)
                if item is None:
                    if time.monotonic() - last_item > NO_MEDIA_TIMEOUT:
                        return  # the client reconnects and gets a fresh stream
                    continue
                last_item = time.monotonic()
                if item[0] == "v":
                    _, cam_ts, nals, key = item
                    if sub.resync:
                        if not key:
                            continue
                        sub.resync = False
                    if not started:
                        if not key:
                            continue  # start on a keyframe so the decoder can sync
                        started = True
                        base = cam_ts
                        wall0 = time.time()
                    ts = ((cam_ts - base) * 90) & 0xFFFFFFFF
                    if ts <= last_ts:
                        ts = (last_ts + 3000) & 0xFFFFFFFF
                    last_ts = ts
                    out: list[bytes] = []
                    if now >= next_sr:
                        next_sr = now + SR_EVERY
                        for packer in (video, audio):
                            if packer is not None:
                                out.append(
                                    packer.sender_report(
                                        (cam_ts - base) * packer.clock // 1000, wall0 + (cam_ts - base) / 1000.0
                                    )
                                )
                    if video is not None:
                        last = len(nals) - 1
                        for index, nal in enumerate(nals):
                            video.nal(nal, ts, index == last, hub.codec, out)
                    if out:
                        conn.sendall(b"".join(out))
                elif audio is not None and started:
                    _, cam_ts, data = item
                    if cam_ts >= base:
                        conn.sendall(audio.packet(data, (cam_ts - base) * audio.clock // 1000, audio.packets == 0))
        finally:
            hub.unsubscribe(sub)

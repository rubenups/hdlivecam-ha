"""One authenticated TCP session with a camera.

A session carries everything at once: JSON commands, configuration reads and
the live stream. The camera only accepts and keeps a session while it keeps
receiving search beacons from us, so each session runs a small beacon thread.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import itertools
import logging
import socket
import threading
import time

from .discovery import _udp_socket, probe
from .protocol import (
    CAT_COMMAND,
    CAT_CONFIG,
    CAT_CONTROL,
    CAT_DESCRIBE,
    CAT_MEDIA,
    DISCOVERY_PORT,
    OP_GET_TIME,
    Announce,
    MediaAssembler,
    SlotParser,
    build_auth_request,
    build_command,
    build_describe_live,
    build_discovery,
    build_get_config,
    build_stream_teardown,
    parse_command,
    parse_config,
    parse_describe,
)

_LOGGER = logging.getLogger(__name__)

SETTLE = 1.0  # seconds between connecting and authenticating (a beacon must arrive first)
REOPEN_GAP = 1.5  # the camera keeps a closed session for a moment


class CameraError(Exception):
    """Base error talking to the camera."""


class CameraNotFound(CameraError):
    """Nothing answers the search beacons at that address."""


class AuthError(CameraError):
    """The camera did not accept the session (wrong credential, or busy)."""


class CommandTimeout(CameraError):
    """The camera did not answer a request in time."""


class SessionClosed(CameraError):
    """The session ended while waiting for an answer."""


@dataclass(frozen=True)
class Credentials:
    """Owner credential of the camera (16 characters each, srcid2 is short)."""

    token: str
    srcid: str
    srcid2: str = "jud"


class _Waiter:
    __slots__ = ("event", "result")

    def __init__(self) -> None:
        self.event = threading.Event()
        self.result: dict | None = None


_handshake_guard = threading.Lock()
_handshake_locks: dict[str, threading.Lock] = {}
_last_close: dict[str, float] = {}


def _handshake_lock(host: str) -> threading.Lock:
    """Two sessions authenticating with the same camera at once lose answers:
    handshakes to one camera are done one after the other."""
    with _handshake_guard:
        return _handshake_locks.setdefault(host, threading.Lock())


class Session:
    """Open with open(), then use command(), config() and start_live()."""

    def __init__(
        self,
        host: str,
        credentials: Credentials,
        *,
        on_video: Callable[[bytes, int, bool], None] | None = None,
        on_audio: Callable[[bytes, int], None] | None = None,
        on_describe: Callable[[str | None, tuple | None], None] | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self.host = host
        self.credentials = credentials
        self.announce: Announce | None = None
        self.live = False
        self.last_media = 0.0
        self._on_video = on_video
        self._on_audio = on_audio
        self._on_describe = on_describe
        self._log = logger or _LOGGER
        self._sock: socket.socket | None = None
        self._send_lock = threading.Lock()
        self._pending: dict[tuple[str, int], _Waiter] = {}
        self._pending_lock = threading.Lock()
        self._ids = itertools.count(80001)
        self._authed = threading.Event()
        self._closed = threading.Event()
        self._torn: set[int] = set()

    # ------------------------------------------------------------ lifecycle
    @property
    def alive(self) -> bool:
        return self._authed.is_set() and not self._closed.is_set()

    def open(self, auth_timeout: float = 10.0) -> Announce:
        with _handshake_lock(self.host):
            wait = _last_close.get(self.host, 0.0) + REOPEN_GAP - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            announce = probe(self.host, 3.0)
            if announce is None:
                raise CameraNotFound(f"no camera answers at {self.host}")
            self.announce = announce
            threading.Thread(
                target=self._beacon_loop, name=f"hdlivecam-beacon-{self.host}", daemon=True
            ).start()
            try:
                sock = socket.create_connection((self.host, announce.tcp_port), timeout=5)
            except OSError as err:
                self.close()
                raise CameraNotFound(f"cannot connect to {self.host}:{announce.tcp_port}: {err}") from err
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.settimeout(1.0)
            self._sock = sock
            threading.Thread(
                target=self._reader, name=f"hdlivecam-reader-{self.host}", daemon=True
            ).start()
            self._closed.wait(SETTLE)
            creds = self.credentials
            self._send(build_auth_request(announce.did, creds.token, creds.srcid, creds.srcid2))
            if not self._authed.wait(auth_timeout) or self._closed.is_set():
                self.close()
                raise AuthError(
                    "the camera did not accept the session (wrong code, or it is busy with other sessions)"
                )
            return announce

    def close(self) -> None:
        if self._closed.is_set():
            return
        self._closed.set()
        _last_close[self.host] = time.monotonic()
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        with self._pending_lock:
            for waiter in self._pending.values():
                waiter.event.set()
            self._pending.clear()

    # ------------------------------------------------------------- requests
    def _send(self, data: bytes) -> None:
        sock = self._sock
        if sock is None or self._closed.is_set():
            raise SessionClosed("session closed")
        with self._send_lock:
            try:
                sock.sendall(data)
            except OSError as err:
                self.close()
                raise SessionClosed(f"send failed: {err}") from err

    def _request(self, key: tuple[str, int], data: bytes, timeout: float, what: str) -> dict:
        waiter = _Waiter()
        with self._pending_lock:
            self._pending[key] = waiter
        try:
            self._send(data)
            if not waiter.event.wait(timeout):
                raise CommandTimeout(f"no answer to {what}")
            if waiter.result is None:
                raise SessionClosed(f"session closed while waiting for {what}")
            return waiter.result
        finally:
            with self._pending_lock:
                self._pending.pop(key, None)

    def command(self, opcode: int, timeout: float = 6.0, **fields: object) -> dict:
        """Send a cat5 command and return the camera's JSON answer."""
        reqid = next(self._ids)
        return self._request(
            ("cmd", reqid), build_command(opcode, reqid, **fields), timeout, f"command 0x{opcode:02X}"
        )

    def config(self, cfgtype: int, timeout: float = 6.0) -> dict:
        """Read one configuration section."""
        cmdid = next(self._ids)
        return self._request(
            ("cfg", cmdid), build_get_config(cmdid, cfgtype), timeout, f"config 0x{cfgtype:X}"
        )

    def start_live(self, streamid: int = 0, audio: bool = True) -> None:
        """Ask for the live stream, in the same order as the app."""
        if self.live:
            return
        self.live = True
        try:
            self.command(OP_GET_TIME, timeout=3.0)
        except CommandTimeout:
            pass
        self._send(build_describe_live(streamid, audio))

    # --------------------------------------------------------------- threads
    def _beacon_loop(self) -> None:
        try:
            sock = _udp_socket()
        except OSError as err:
            self._log.debug("beacon socket: %s", err)
            return
        with sock:
            port = sock.getsockname()[1]
            beacon = build_discovery(0x2121, port)
            sock.setblocking(False)
            while not self._closed.is_set():
                try:
                    sock.sendto(beacon, (self.host, DISCOVERY_PORT))
                except OSError:
                    pass
                while True:  # throw away the answers
                    try:
                        sock.recvfrom(2048)
                    except OSError:
                        break
                self._closed.wait(1.0)

    def _reader(self) -> None:
        parser = SlotParser()
        video = MediaAssembler(1)
        audio = MediaAssembler(2)
        try:
            while not self._closed.is_set():
                sock = self._sock
                if sock is None:
                    break
                try:
                    data = sock.recv(65536)
                except TimeoutError:
                    continue
                except OSError:
                    break
                if not data:
                    break
                for cat, sub, chan, body in parser.feed(data):
                    if cat == CAT_MEDIA:
                        self._media(sub, chan, body, video, audio)
                    elif cat == CAT_COMMAND:
                        parsed = parse_command(body)
                        if parsed and parsed[1] is not None:
                            try:
                                reqid = int(parsed[1].get("id", -1))
                            except (TypeError, ValueError):
                                continue
                            self._answer(("cmd", reqid), parsed[1])
                    elif cat == CAT_CONFIG:
                        parsed = parse_config(body)
                        if parsed and parsed[0] == 2:
                            self._answer(("cfg", parsed[1]), parsed[4] or {})
                    elif cat == CAT_CONTROL:
                        if sub == 2:
                            self._authed.set()
                    elif cat == CAT_DESCRIBE and self._on_describe is not None:
                        codec, audio_fmt = parse_describe(body)
                        if codec or audio_fmt:
                            self._on_describe(codec, audio_fmt)
        except Exception:  # noqa: BLE001 - never let the thread die silently
            self._log.exception("unexpected error reading from the camera")
        finally:
            self.close()

    def _answer(self, key: tuple[str, int], result: dict) -> None:
        with self._pending_lock:
            waiter = self._pending.get(key)
        if waiter is not None:
            waiter.result = result
            waiter.event.set()

    def _media(self, sub: int, chan: int, body: bytes, video: MediaAssembler, audio: MediaAssembler) -> None:
        if sub == 2:
            # media of an SD download nobody asked for in this session (an old,
            # interrupted one): stop it, like the app does.
            if chan not in self._torn:
                self._torn.add(chan)
                try:
                    self._send(build_stream_teardown(chan))
                except CameraError:
                    pass
            return
        if sub != 1 or len(body) < 4:
            return
        self.last_media = time.monotonic()
        if body[3] == 1:
            frame = video.feed(body)
            if frame is not None and self._on_video is not None:
                self._on_video(*frame)
        elif body[3] == 2:
            frame = audio.feed(body)
            if frame is not None and self._on_audio is not None:
                self._on_audio(frame[0], frame[1])

"""A camera: one shared session for status reads, settings and the live stream.

Blocking code (threads), meant to run in an executor. The session is opened
when something needs it and closed when it has been idle for a while; while
somebody watches the live stream it is kept open and reopened if it drops.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from datetime import datetime, timedelta
import logging
import threading
import time
from typing import TypeVar

from .protocol import (
    CFG_CAMERA,
    CFG_DEVICE,
    CFG_MIC,
    OP_GET_AXIS,
    OP_GET_CALENDAR,
    OP_GET_NETINFO_EX,
    OP_GET_SDCARD,
    OP_GET_TIME,
    OP_SET_RECORD_STREAM,
    OP_SET_TIME,
    split_nals,
)
from .session import (
    AuthError,
    CameraError,
    CommandTimeout,
    Credentials,
    Session,
    SessionClosed,
)
from .status import QUALITY_BY_STREAM, STREAM_BY_QUALITY, TFMT

_LOGGER = logging.getLogger(__name__)
_T = TypeVar("_T")

IDLE_CLOSE = 30.0  # close an idle session (no live stream) after this many seconds
LIVE_LINGER = 10.0  # keep the live stream this long after the last viewer leaves
MEDIA_STALL = 15.0  # no media for this long while live = the session is dead
QUEUE_LIMIT = 600  # items per viewer before it is considered too slow


class Subscriber:
    """Media queue of one viewer. Too slow a viewer is resynchronised at the
    next keyframe instead of getting a broken picture."""

    def __init__(self) -> None:
        self.items: deque = deque()
        self.event = threading.Event()
        self.closed = False
        self.resync = False

    def put(self, item: tuple) -> None:
        if len(self.items) >= QUEUE_LIMIT:
            self.items.clear()
            self.resync = True
        self.items.append(item)
        self.event.set()

    def get(self, timeout: float) -> tuple | None:
        if not self.items:
            self.event.clear()
            if not self.items and not self.event.wait(timeout):
                return None
        try:
            return self.items.popleft()
        except IndexError:
            return None

    def close(self) -> None:
        self.closed = True
        self.event.set()


class MediaHub:
    """Fans the live media out to the viewers and remembers what the SDP needs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: list[Subscriber] = []
        self.codec = "h264"
        self.audio: tuple[int, str, int] | None = None  # (rtp payload type, name, rate)
        self.audio_fallback: tuple[int, str, int] | None = (0, "PCMU", 8000)
        self.sps: bytes | None = None
        self.pps: bytes | None = None
        self.vps: bytes | None = None
        self.ready = threading.Event()
        self.audio_seen = threading.Event()

    def reset(self) -> None:
        """Forget the stream parameters (the stream itself changes)."""
        self.sps = self.pps = self.vps = None
        self.audio = None
        self.ready.clear()
        self.audio_seen.clear()
        self.disconnect_all()

    def subscribe(self) -> Subscriber:
        sub = Subscriber()
        with self._lock:
            self._subs.append(sub)
        return sub

    def unsubscribe(self, sub: Subscriber) -> None:
        with self._lock:
            if sub in self._subs:
                self._subs.remove(sub)

    def disconnect_all(self) -> None:
        """Make every viewer reconnect (new session or new stream layout)."""
        with self._lock:
            subs, self._subs = self._subs, []
        for sub in subs:
            sub.close()

    def _publish(self, item: tuple) -> None:
        with self._lock:
            for sub in self._subs:
                sub.put(item)

    # callbacks from the session reader thread
    def on_describe(self, codec: str | None, audio: tuple | None) -> None:
        if codec:
            self.codec = codec
        if audio:
            self.audio = audio
            self.audio_seen.set()

    def on_video(self, frame: bytes, ts: int, key: bool) -> None:
        nals = split_nals(frame)
        for nal in nals:
            if self.codec == "h264":
                kind = nal[0] & 0x1F
                if kind == 7:
                    self.sps = nal
                elif kind == 8:
                    self.pps = nal
            else:
                kind = (nal[0] >> 1) & 0x3F
                if kind == 32:
                    self.vps = nal
                elif kind == 33:
                    self.sps = nal
                elif kind == 34:
                    self.pps = nal
        if not self.ready.is_set() and self.sps and self.pps and (self.codec == "h264" or self.vps):
            self.ready.set()
        self._publish(("v", ts, nals, key))

    def on_audio(self, data: bytes, ts: int) -> None:
        if self.audio is None:
            # the describe answer can get lost: use what the camera config says
            self.audio = self.audio_fallback
        if self.audio is None:
            return
        self.audio_seen.set()
        self._publish(("a", ts, data))


class Camera:
    """Everything the integration does with one camera."""

    def __init__(
        self,
        host: str,
        credentials: Credentials,
        *,
        did: str | None = None,
        streamid: int = 0,
        audio: bool = True,
        logger: logging.Logger | None = None,
    ) -> None:
        self.host = host
        self.credentials = credentials
        self.did = did
        self.streamid = streamid
        self.audio = audio
        self.hub = MediaHub()
        self.auth_failures = 0
        self._mic_checked = False
        self._log = logger or _LOGGER
        self._lock = threading.RLock()
        self._session: Session | None = None
        self._live_users = 0
        self._busy = 0
        self._last_used = 0.0
        self._last_viewer = 0.0
        self._retry_at = 0.0
        self._backoff = 2.0
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------ lifecycle
    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._watch, name=f"hdlivecam-{self.host}", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        with self._lock:
            self._close_session()
        self.hub.disconnect_all()
        if self._thread is not None:
            self._thread.join(5)
            self._thread = None

    def _close_session(self) -> None:
        session, self._session = self._session, None
        if session is not None:
            session.close()
            if session.live:
                self.hub.disconnect_all()

    def _open_session(self) -> Session:
        """Return the open session, opening one if needed. Caller holds the lock."""
        session = self._session
        if session is not None and session.alive:
            return session
        self._close_session()
        session = Session(
            self.host,
            self.credentials,
            on_video=self.hub.on_video,
            on_audio=self.hub.on_audio,
            on_describe=self.hub.on_describe,
            logger=self._log,
        )
        try:
            announce = session.open()
        except AuthError:
            self.auth_failures += 1
            raise
        self.auth_failures = 0
        if self.did and announce.did != self.did:
            session.close()
            raise CameraError(f"another camera ({announce.did}) answers at {self.host}")
        self.did = announce.did
        self._session = session
        self._last_used = time.monotonic()
        if self._live_users > 0:
            session.start_live(self.streamid, self.audio)
        return session

    def _run(self, work: Callable[[Session], _T]) -> _T:
        """Run `work` with the session; one retry if the session dropped."""
        with self._lock:
            self._busy += 1
        try:
            for attempt in (1, 2):
                with self._lock:
                    # a dead session is replaced here; a live one (maybe
                    # streaming) is kept and the work is simply repeated
                    session = self._open_session()
                try:
                    return work(session)
                except (SessionClosed, CommandTimeout):
                    if attempt == 2:
                        raise
            raise CameraError("unreachable")  # pragma: no cover
        finally:
            with self._lock:
                self._busy -= 1
                self._last_used = time.monotonic()
            self._wake.set()

    def _watch(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(1.0)
            self._wake.clear()
            if self._stop.is_set():
                break
            try:
                self._tick()
            except Exception:  # noqa: BLE001
                self._log.exception("camera watchdog")

    def _tick(self) -> None:
        now = time.monotonic()
        with self._lock:
            session = self._session
            if session is not None and not session.alive:
                self._close_session()
                session = None
            if (
                session is not None
                and session.live
                and session.last_media
                and now - session.last_media > MEDIA_STALL
            ):
                self._log.debug("no media from %s for %.0f s, reconnecting", self.host, now - session.last_media)
                self._close_session()
                session = None
            if self._live_users > 0:
                if session is None:
                    if now < self._retry_at:
                        return
                    try:
                        session = self._open_session()
                    except (CameraError, OSError) as err:
                        self._retry_at = now + self._backoff
                        self._backoff = min(self._backoff * 2, 60.0)
                        self._log.debug("live session to %s failed: %s", self.host, err)
                        return
                    self._backoff = 2.0
                elif not session.live:
                    session.start_live(self.streamid, self.audio)
                return
            if session is None or self._busy:
                return
            if session.live and now - self._last_viewer > LIVE_LINGER:
                self._close_session()
            elif not session.live and now - self._last_used > IDLE_CLOSE:
                self._close_session()

    # ----------------------------------------------------------------- live
    def acquire_live(self) -> None:
        with self._lock:
            self._live_users += 1
            self._retry_at = 0.0
        self._wake.set()

    def release_live(self) -> None:
        with self._lock:
            self._live_users = max(0, self._live_users - 1)
            self._last_viewer = time.monotonic()
        self._wake.set()

    @property
    def live_users(self) -> int:
        return self._live_users

    def set_audio(self, enabled: bool) -> None:
        """Include the microphone in the live stream or not. Viewers reconnect."""
        with self._lock:
            if self.audio == enabled:
                return
            self.audio = enabled
            self.hub.audio = None
            self.hub.audio_seen.clear()
            if self._session is not None and self._session.live:
                self._close_session()
        self.hub.disconnect_all()
        self._wake.set()

    # --------------------------------------------------------------- status
    def read_status(self) -> dict:
        """Everything shown in Home Assistant, as the camera gives it."""

        def work(session: Session) -> dict:
            device = session.config(CFG_DEVICE)
            camera = session.config(CFG_CAMERA)
            if not self._mic_checked:
                mic = (session.config(CFG_MIC).get("miclist") or [{}])[0]
                if str(mic.get("audiotype", "")) not in ("", "4"):
                    self.hub.audio_fallback = None  # not G.711 u-law: no guessing
                self._mic_checked = True
            sdcard = session.command(OP_GET_SDCARD)
            network = session.command(OP_GET_NETINFO_EX)
            clock = session.command(OP_GET_TIME)
            clock_at = time.time()
            days = record_days(session) if str(device.get("sdcard")) == "1" else []
            segments = day_segments(session, days[-1]) if days else []
            return {
                "did": self.did,
                "device": device,
                "camera": camera,
                "sdcard": sdcard,
                "network": network,
                "time": (clock.get("time") or "").strip(),
                "zone": clock.get("zone"),
                "time_read_at": clock_at,
                "days": days,
                "segments": segments,
            }

        return self._run(work)

    # ------------------------------------------------------------- settings
    def set_record_quality(self, quality: str) -> str:
        """quality "hd" (1920x1080) or "vga" (640x360) for the SD card. Returns
        the quality the camera reports afterwards."""
        stream = STREAM_BY_QUALITY[quality]

        def work(session: Session) -> str:
            session.command(OP_SET_RECORD_STREAM, camid=0, streamtype=stream)
            camera = (session.config(CFG_CAMERA).get("camlist") or [{}])[0]
            return QUALITY_BY_STREAM.get(str(camera.get("recordstreamtype")), "")

        return self._run(work)

    def set_clock(self, when: datetime, raw_offset: int) -> str:
        """Set the real time (naive local `when`), like the app: manual time,
        then automatic mode. Returns the camera's clock read back."""
        text = when.strftime(TFMT)

        def work(session: Session) -> str:
            for flag in (0, 1):
                session.command(OP_SET_TIME, timezone=raw_offset, time=text, syncflag=flag)
            return (session.command(OP_GET_TIME).get("time") or "").strip()

        return self._run(work)

    def show_on_clock(self, when: datetime, raw_offset: int) -> bool:
        """Put a made-up time on the camera clock (what it draws on the image)."""
        text = when.strftime(TFMT)

        def work(session: Session) -> bool:
            answer = session.command(OP_SET_TIME, timezone=raw_offset, time=text, syncflag=0)
            return str(answer.get("status", "0")) == "0"

        return self._run(work)


# ------------------------------------------------------------- SD recordings
def record_days(session: Session) -> list[str]:
    """Days with recordings, oldest first ("YYYY-MM-DD")."""
    days: list[str] = []
    fromday = "20000101"
    for _ in range(50):
        answer = session.command(OP_GET_CALENDAR, camid=0, fromday=fromday)
        listed = [str(e.get("day")) for e in answer.get("ls") or [] if e.get("day")]
        new = [d for d in listed if not days or d > days[-1]]
        if not new:
            break
        days += new
        try:
            nxt = datetime.strptime(days[-1], "%Y-%m-%d") + timedelta(days=1)
        except ValueError:
            break
        fromday = nxt.strftime("%Y%m%d")
    return days


def day_segments(session: Session, day: str, pagecnt: int = 100) -> list[tuple[str, int]]:
    """Recordings of one day -> [(start "YYYY-MM-DD HH:MM:SS", seconds)].
    The camera gives at most 100 per answer, starting at `fromtime`."""
    try:
        cursor = datetime.strptime(day, "%Y-%m-%d")
    except ValueError:
        return []
    seen: dict[tuple[str, int], datetime] = {}
    for _ in range(50):
        listed = (
            session.command(OP_GET_AXIS, camid=0, pagecnt=pagecnt, fromtime=cursor.strftime("%Y%m%d%H%M%S")).get(
                "ls"
            )
            or []
        )
        new = 0
        last = None
        for entry in listed:
            start = str(entry.get("st", "")).strip()
            try:
                seconds = int(entry.get("dr", 0))
                when = datetime.strptime(start, TFMT)
            except (TypeError, ValueError):
                continue
            last = when
            if (start, seconds) not in seen:
                seen[(start, seconds)] = when
                new += 1
        if not new or len(listed) < pagecnt or last is None:
            break
        nxt = last + timedelta(seconds=1)
        cursor = nxt if nxt > cursor else max(seen.values()) + timedelta(seconds=1)
    return sorted(seen.keys(), key=lambda key: (seen[key], key[1]))

"""Turn the camera's raw answers into the values shown in Home Assistant (pure code)."""

from __future__ import annotations

from datetime import date, datetime, timedelta

TFMT = "%Y-%m-%d %H:%M:%S"
MAX_SEGMENT = 7200  # longer (or <= 0) = the clock changed during that recording
CLOCK_TOLERANCE = 120  # seconds
RECORDING_STALE = 15  # minutes without a new recording = not recording

QUALITY_BY_STREAM = {"0": "hd", "1": "vga"}
STREAM_BY_QUALITY = {"hd": 0, "vga": 1}


def parse_time(text: str | None) -> datetime | None:
    try:
        return datetime.strptime((text or "").strip(), TFMT)
    except ValueError:
        return None


def segment_lengths(segments: list[tuple[datetime, int]]) -> list[int]:
    """Usable length of each recording. When the clock changed during one
    (power cut, time set again) the camera reports a negative or huge length:
    then use the gap to the next one, or 10 minutes."""
    out = []
    for index, (start, seconds) in enumerate(segments):
        if 0 < seconds <= MAX_SEGMENT:
            out.append(seconds)
            continue
        gap = 0.0
        if index + 1 < len(segments):
            gap = (segments[index + 1][0] - start).total_seconds()
        out.append(int(gap) if 0 < gap <= 1800 else 600)
    return out


def _int(value: object, default: int = 0) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def summarize(raw: dict, local_now: datetime) -> dict:
    """raw: what Camera.read_status() returns. local_now: local wall time
    (naive) at the moment the camera answered the clock request."""
    dev = raw.get("device") or {}
    cam = ((raw.get("camera") or {}).get("camlist") or [{}])[0]
    sd = raw.get("sdcard") or {}
    net = raw.get("network") or {}
    out: dict = {
        "did": raw.get("did"),
        "firmware": dev.get("appversion"),
        "os_version": dev.get("osversion"),
        "has_battery": str(dev.get("battery")) == "1",
        "battery": _int(dev.get("powerlevel"), None) if str(dev.get("battery")) == "1" else None,
        "plugged": str(dev.get("powersupply")) == "1",
        "audio_enabled": str(dev.get("audioflag")) == "1",
        "sd_card": str(dev.get("sdcard")) == "1",
    }

    total, free = _int(sd.get("total")), _int(sd.get("free"))
    out["sd_total"] = round(total / 1024, 2) if total else None
    out["sd_free"] = round(free / 1024, 2) if total else None
    out["sd_used"] = round(100 * (total - free) / total, 1) if total else None

    stream = str(cam.get("recordstreamtype", ""))
    streams = {str(s.get("streamid")): s for s in cam.get("streamlist") or []}
    out["sd_quality"] = QUALITY_BY_STREAM.get(stream)
    info = streams.get(stream) or {}
    out["sd_resolution"] = f"{info.get('width')}x{info.get('height')}" if info else None

    days: list[str] = raw.get("days") or []
    out["sd_days"] = len(days)
    try:
        out["sd_oldest_day"] = date.fromisoformat(days[0]) if days else None
    except ValueError:
        out["sd_oldest_day"] = None

    cam_now = parse_time(raw.get("time"))
    out["camera_time"] = cam_now
    if cam_now is not None:
        offset = (cam_now - local_now).total_seconds()
        out["clock_offset"] = int(round(offset))
        out["clock_wrong"] = abs(offset) >= CLOCK_TOLERANCE
    else:
        out["clock_offset"] = None
        out["clock_wrong"] = True

    segments = []
    for start_text, seconds in raw.get("segments") or []:
        start = parse_time(start_text)
        if start is not None:
            segments.append((start, _int(seconds)))
    segments.sort()
    out["sd_last_recording"] = None
    out["sd_minutes_without_recording"] = None
    out["sd_recording"] = False
    if segments:
        end = segments[-1][0] + timedelta(seconds=segment_lengths(segments)[-1])
        out["sd_last_recording"] = end
        if cam_now is not None:
            minutes = max(0.0, (cam_now - end).total_seconds() / 60)
            out["sd_minutes_without_recording"] = round(minutes, 1)
            out["sd_recording"] = minutes < RECORDING_STALE

    wifi = next((n for n in net.get("netinfo") or [] if str(n.get("connect")) == "1"), None) or {}
    out["wifi_ssid"] = wifi.get("ssid") or None
    out["wifi_signal"] = _int(wifi.get("sigstrength"), None) if wifi else None
    out["ip"] = wifi.get("ip") or None
    out["mac"] = wifi.get("mac") or None
    return out

"""Constants of the HDlivecam integration."""

from __future__ import annotations

from datetime import timedelta

DOMAIN = "hdlivecam"
MANUFACTURER = "Huiyun / Hemeng"

CONF_TOKEN = "token"
CONF_SRCID = "srcid"
CONF_SRCID2 = "srcid2"
CONF_DID = "did"

CONF_SCAN_MINUTES = "scan_minutes"
CONF_RTSP_ENABLED = "rtsp_enabled"
CONF_RTSP_PORT = "rtsp_port"
CONF_RTSP_USERNAME = "rtsp_username"
CONF_RTSP_PASSWORD = "rtsp_password"
CONF_LIVE_STREAM = "live_stream"

# Options changed from entities: saved without reloading the integration
OPT_AUDIO = "audio"
OPT_DISPLAY_ON = "display_on"
OPT_DISPLAY_TEXT = "display_text"
RUNTIME_OPTIONS = frozenset({OPT_AUDIO, OPT_DISPLAY_ON, OPT_DISPLAY_TEXT})

DEFAULT_SRCID2 = "jud"
DEFAULT_SCAN_MINUTES = 5
DEFAULT_RTSP_PORT = 8564
DEFAULT_DISPLAY_TEXT = "12:34"

LIVE_STREAMS = {"main": 0, "sub": 1}

DISPLAY_REFRESH = timedelta(seconds=20)
REDISCOVER_EVERY = timedelta(minutes=10)
AUTH_FAILURES_FOR_REAUTH = 3

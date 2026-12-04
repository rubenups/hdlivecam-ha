"""Diagnostics (credentials and network details removed)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from . import HDLiveCamConfigEntry
from .const import CONF_DID, CONF_RTSP_PASSWORD, CONF_RTSP_USERNAME, CONF_SRCID, CONF_SRCID2, CONF_TOKEN

TO_REDACT = {
    CONF_TOKEN,
    CONF_SRCID,
    CONF_SRCID2,
    CONF_RTSP_USERNAME,
    CONF_RTSP_PASSWORD,
    CONF_HOST,
    CONF_DID,
    "did",
    "mac",
    "ip",
    "wifi_ssid",
}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: HDLiveCamConfigEntry) -> dict[str, Any]:
    runtime = entry.runtime_data
    hub = runtime.camera.hub
    return {
        "entry": async_redact_data({"data": dict(entry.data), "options": dict(entry.options)}, TO_REDACT),
        "status": async_redact_data(dict(runtime.coordinator.data or {}), TO_REDACT),
        "live": {
            "viewers": runtime.camera.live_users,
            "rtsp_server": runtime.rtsp is not None,
            "rtsp_clients": runtime.rtsp.clients if runtime.rtsp else 0,
            "codec": hub.codec,
            "audio": hub.audio,
            "parameter_sets": bool(hub.sps and hub.pps),
            "audio_enabled": runtime.camera.audio,
            "display_active": runtime.coordinator.display_active,
        },
    }

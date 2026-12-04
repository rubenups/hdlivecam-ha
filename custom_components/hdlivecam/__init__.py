"""HDlivecam (Hemeng / Huiyun) cameras, 100 % local: data, settings and an RTSP stream."""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
from typing import Any
from urllib.parse import quote

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .const import (
    CONF_DID,
    CONF_LIVE_STREAM,
    CONF_RTSP_ENABLED,
    CONF_RTSP_PASSWORD,
    CONF_RTSP_PORT,
    CONF_RTSP_USERNAME,
    CONF_SRCID,
    CONF_SRCID2,
    CONF_TOKEN,
    DEFAULT_RTSP_PORT,
    DEFAULT_SRCID2,
    DOMAIN,
    LIVE_STREAMS,
    OPT_AUDIO,
    OPT_DISPLAY_ON,
    RUNTIME_OPTIONS,
)
from .coordinator import HDLiveCamCoordinator
from .hemeng import Camera, Credentials, RtspServer

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CAMERA,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.TEXT,
]


@dataclass
class HDLiveCamData:
    """What one configured camera keeps while loaded."""

    camera: Camera
    coordinator: HDLiveCamCoordinator
    rtsp: RtspServer | None
    stream_url: str | None
    applied_options: dict[str, Any] = field(default_factory=dict)


type HDLiveCamConfigEntry = ConfigEntry[HDLiveCamData]


def _structural_options(entry: ConfigEntry) -> dict[str, Any]:
    return {key: value for key, value in entry.options.items() if key not in RUNTIME_OPTIONS}


async def async_setup_entry(hass: HomeAssistant, entry: HDLiveCamConfigEntry) -> bool:
    data = entry.data
    options = entry.options
    token = data[CONF_TOKEN]
    camera = Camera(
        data[CONF_HOST],
        Credentials(token, data.get(CONF_SRCID) or token, data.get(CONF_SRCID2) or DEFAULT_SRCID2),
        did=data.get(CONF_DID) or entry.unique_id,
        streamid=LIVE_STREAMS.get(options.get(CONF_LIVE_STREAM, "main"), 0),
        audio=options.get(OPT_AUDIO, True),
        logger=_LOGGER,
    )
    camera.start()
    coordinator = HDLiveCamCoordinator(hass, entry, camera)
    try:
        await coordinator.async_config_entry_first_refresh()
    except Exception:
        await hass.async_add_executor_job(camera.stop)
        raise

    rtsp = None
    stream_url = None
    issue_id = f"rtsp_port_busy_{entry.entry_id}"
    if options.get(CONF_RTSP_ENABLED, True):
        port = int(options.get(CONF_RTSP_PORT, DEFAULT_RTSP_PORT))
        username = options.get(CONF_RTSP_USERNAME) or ""
        password = options.get(CONF_RTSP_PASSWORD) or ""
        server = RtspServer(camera, port, username=username, password=password, logger=_LOGGER)
        try:
            await hass.async_add_executor_job(server.start)
        except OSError as err:
            _LOGGER.error("%s: cannot open the RTSP port %s: %s", entry.title, port, err)
            ir.async_create_issue(
                hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.ERROR,
                translation_key="rtsp_port_busy",
                translation_placeholders={"name": entry.title, "port": str(port)},
            )
        else:
            ir.async_delete_issue(hass, DOMAIN, issue_id)
            rtsp = server
            auth = f"{quote(username, safe='')}:{quote(password, safe='')}@" if username else ""
            stream_url = f"rtsp://{auth}127.0.0.1:{port}/cam"
    else:
        ir.async_delete_issue(hass, DOMAIN, issue_id)

    entry.runtime_data = HDLiveCamData(
        camera=camera,
        coordinator=coordinator,
        rtsp=rtsp,
        stream_url=stream_url,
        applied_options=_structural_options(entry),
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    if options.get(OPT_DISPLAY_ON):
        await coordinator.async_start_display(resume=True)
    return True


async def _async_update_listener(hass: HomeAssistant, entry: HDLiveCamConfigEntry) -> None:
    """Reload only when a real setting changed (not the audio/number switches)."""
    if _structural_options(entry) != entry.runtime_data.applied_options:
        await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: HDLiveCamConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        runtime = entry.runtime_data
        await runtime.coordinator.async_unload()
        if runtime.rtsp is not None:
            await hass.async_add_executor_job(runtime.rtsp.stop)
        await hass.async_add_executor_job(runtime.camera.stop)
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    ir.async_delete_issue(hass, DOMAIN, f"rtsp_port_busy_{entry.entry_id}")
    ir.async_delete_issue(hass, DOMAIN, f"display_active_{entry.entry_id}")

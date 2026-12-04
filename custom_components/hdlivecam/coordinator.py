"""Reads the camera every few minutes and runs the number shown on the image."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
import ipaddress
import logging
import re
from typing import Any

from homeassistant.components import network
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    AUTH_FAILURES_FOR_REAUTH,
    CONF_SCAN_MINUTES,
    DEFAULT_DISPLAY_TEXT,
    DEFAULT_SCAN_MINUTES,
    DISPLAY_REFRESH,
    DOMAIN,
    OPT_AUDIO,
    OPT_DISPLAY_ON,
    OPT_DISPLAY_TEXT,
    REDISCOVER_EVERY,
)
from .hemeng import AuthError, Camera, CameraError, CameraNotFound, networks_around, summarize, sweep

_LOGGER = logging.getLogger(__name__)

DISPLAY_RE = re.compile(r"^\s*([01]?\d|2[0-3])\s*[:.,hH ]?\s*([0-5]\d)\s*$")


def parse_display_text(text: str | None) -> tuple[int, int] | None:
    """"21:30", "2130", "9.05" -> (hours, minutes); None if it cannot be shown."""
    match = DISPLAY_RE.match(text or "")
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))


def raw_utc_offset(now: datetime) -> int:
    """UTC offset WITHOUT daylight saving time, in seconds (what the camera expects)."""
    offset = now.utcoffset() or timedelta(0)
    dst = now.dst() or timedelta(0)
    return int((offset - dst).total_seconds())


async def async_local_networks(hass: HomeAssistant) -> list[ipaddress.IPv4Network] | None:
    """Networks of the enabled Home Assistant interfaces (None: let the library guess)."""
    try:
        adapters = await network.async_get_adapters(hass)
    except Exception:  # noqa: BLE001
        return None
    pairs = [
        (ip["address"], ip["network_prefix"])
        for adapter in adapters
        if adapter["enabled"]
        for ip in adapter["ipv4"]
    ]
    return networks_around(pairs) or None


async def async_rtsp_url(hass: HomeAssistant, port: int) -> str:
    """Address of the RTSP server as seen from the network (for the options dialog)."""
    try:
        adapters = await network.async_get_adapters(hass)
    except Exception:  # noqa: BLE001
        adapters = []
    host = next(
        (adapter["ipv4"][0]["address"] for adapter in adapters if adapter["default"] and adapter["ipv4"]),
        "HOME_ASSISTANT_IP",
    )
    return f"rtsp://{host}:{port}/cam"


class HDLiveCamCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Status of one camera."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, camera: Camera) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {entry.title}",
            update_interval=timedelta(minutes=entry.options.get(CONF_SCAN_MINUTES, DEFAULT_SCAN_MINUTES)),
        )
        self.camera = camera
        self.display_active = False
        self._display_unsub: Callable[[], None] | None = None
        self._last_rediscover: datetime | None = None

    # ------------------------------------------------------------- polling
    async def _async_update_data(self) -> dict[str, Any]:
        try:
            raw = await self.hass.async_add_executor_job(self.camera.read_status)
        except CameraNotFound as err:
            if not await self._async_rediscover():
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="not_found",
                    translation_placeholders={"host": self.camera.host},
                ) from err
            try:
                raw = await self.hass.async_add_executor_job(self.camera.read_status)
            except CameraError as err2:
                raise UpdateFailed(
                    translation_domain=DOMAIN, translation_key="no_answer", translation_placeholders={"error": str(err2)}
                ) from err2
        except AuthError as err:
            if self.camera.auth_failures >= AUTH_FAILURES_FOR_REAUTH:
                raise ConfigEntryAuthFailed(translation_domain=DOMAIN, translation_key="auth_failed") from err
            raise UpdateFailed(translation_domain=DOMAIN, translation_key="busy") from err
        except CameraError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="no_answer", translation_placeholders={"error": str(err)}
            ) from err

        read_at = dt_util.as_local(dt_util.utc_from_timestamp(raw["time_read_at"]))
        data = summarize(raw, read_at.replace(tzinfo=None))
        zone = dt_util.get_default_time_zone()
        for key in ("camera_time", "sd_last_recording"):
            if data.get(key) is not None:
                data[key] = data[key].replace(tzinfo=zone)
        if self.display_active:
            data["clock_wrong"] = False  # the number on the image is on purpose
        return data

    async def _async_rediscover(self) -> bool:
        """The camera is not where it was: look for it (by its id) on the network."""
        now = dt_util.utcnow()
        if self._last_rediscover and now - self._last_rediscover < REDISCOVER_EVERY:
            return False
        self._last_rediscover = now
        networks = await async_local_networks(self.hass)
        found = await self.hass.async_add_executor_job(sweep, networks)
        for announce in found:
            if announce.did == self.camera.did and announce.host != self.camera.host:
                _LOGGER.info("%s moved from %s to %s", self.config_entry.title, self.camera.host, announce.host)
                self.camera.host = announce.host
                self.hass.config_entries.async_update_entry(
                    self.config_entry, data={**self.config_entry.data, CONF_HOST: announce.host}
                )
                return True
        return False

    # ------------------------------------------------------------- options
    @callback
    def save_option(self, key: str, value: Any) -> None:
        entry = self.config_entry
        if entry.options.get(key) != value:
            self.hass.config_entries.async_update_entry(entry, options={**entry.options, key: value})

    # ------------------------------------------------------------ settings
    async def async_set_clock(self) -> None:
        """Give the camera the real time (Home Assistant's)."""
        if self.display_active:
            await self.async_stop_display()  # it puts the real time back
            return
        now = dt_util.now()
        try:
            await self.hass.async_add_executor_job(self.camera.set_clock, now.replace(tzinfo=None), raw_utc_offset(now))
        except CameraError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="command_failed", translation_placeholders={"error": str(err)}
            ) from err
        await self.async_request_refresh()

    async def async_set_quality(self, quality: str) -> None:
        try:
            result = await self.hass.async_add_executor_job(self.camera.set_record_quality, quality)
        except CameraError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="command_failed", translation_placeholders={"error": str(err)}
            ) from err
        if result != quality:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="quality_not_changed")
        if self.data is not None:
            self.async_set_updated_data({**self.data, "sd_quality": result})

    async def async_set_audio(self, enabled: bool) -> None:
        self.save_option(OPT_AUDIO, enabled)
        await self.hass.async_add_executor_job(self.camera.set_audio, enabled)
        self.async_update_listeners()

    # ------------------------------------------------- number on the image
    @property
    def display_text(self) -> str:
        return self.config_entry.options.get(OPT_DISPLAY_TEXT, DEFAULT_DISPLAY_TEXT)

    async def async_set_display_text(self, text: str) -> None:
        parsed = parse_display_text(text)
        if parsed is None:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="bad_display_text")
        self.save_option(OPT_DISPLAY_TEXT, f"{parsed[0]:02d}:{parsed[1]:02d}")
        if self.display_active:
            await self._async_show_number()
        self.async_update_listeners()

    async def _async_show_number(self) -> None:
        parsed = parse_display_text(self.display_text) or (12, 34)
        now = dt_util.now()
        shown = now.replace(hour=parsed[0], minute=parsed[1], second=0, microsecond=0, tzinfo=None)
        try:
            await self.hass.async_add_executor_job(self.camera.show_on_clock, shown, raw_utc_offset(now))
        except CameraError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="command_failed", translation_placeholders={"error": str(err)}
            ) from err

    async def _async_display_tick(self, _now: datetime) -> None:
        try:
            await self._async_show_number()
        except HomeAssistantError as err:
            _LOGGER.debug("number on the image: %s", err)

    async def async_start_display(self, *, resume: bool = False) -> None:
        """Show the number: the clock is set to it every 20 s (seconds keep running)."""
        try:
            await self._async_show_number()
        except HomeAssistantError:
            if not resume:
                raise
        self.display_active = True
        if self._display_unsub is None:
            self._display_unsub = async_track_time_interval(
                self.hass, self._async_display_tick, DISPLAY_REFRESH, name=f"{DOMAIN} display"
            )
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"display_active_{self.config_entry.entry_id}",
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="display_active",
            translation_placeholders={"name": self.config_entry.title},
        )
        self.save_option(OPT_DISPLAY_ON, True)
        if self.data is not None:
            self.async_set_updated_data({**self.data, "clock_wrong": False})

    @callback
    def _cancel_display(self) -> None:
        if self._display_unsub is not None:
            self._display_unsub()
            self._display_unsub = None
        self.display_active = False
        ir.async_delete_issue(self.hass, DOMAIN, f"display_active_{self.config_entry.entry_id}")

    async def async_stop_display(self) -> None:
        """Stop showing the number and put the real time back."""
        self._cancel_display()
        self.save_option(OPT_DISPLAY_ON, False)
        self.async_update_listeners()
        await self.async_set_clock()

    async def async_unload(self) -> None:
        """Integration unloading: put the real time back but remember the switch."""
        if not self.display_active:
            return
        self._cancel_display()
        now = dt_util.now()
        try:
            await self.hass.async_add_executor_job(self.camera.set_clock, now.replace(tzinfo=None), raw_utc_offset(now))
        except CameraError as err:
            _LOGGER.warning("Could not put the real time back on %s: %s", self.config_entry.title, err)

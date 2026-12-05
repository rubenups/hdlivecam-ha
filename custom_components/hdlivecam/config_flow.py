"""Set up a camera: found on the network (or by IP), then its owner code."""

from __future__ import annotations

import logging
import string
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_HOST
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from .const import (
    CONF_DID,
    CONF_LIVE_STREAM,
    CONF_RTSP_ENABLED,
    CONF_RTSP_PASSWORD,
    CONF_RTSP_PORT,
    CONF_RTSP_USERNAME,
    CONF_SCAN_MINUTES,
    CONF_SRCID,
    CONF_SRCID2,
    CONF_TOKEN,
    DEFAULT_RTSP_PORT,
    DEFAULT_SCAN_MINUTES,
    DEFAULT_SRCID2,
    DOMAIN,
    LIVE_STREAMS,
)
from .coordinator import async_local_networks, async_rtsp_url
from .hemeng import Announce, AuthError, CameraError, CameraNotFound, Credentials, Session, probe, sweep
from .hemeng.protocol import CFG_DEVICE

_LOGGER = logging.getLogger(__name__)

MANUAL = "manual"
# Credencial de relleno: sin Internet, estas cámaras aceptan cualquier credencial de
# propietario no vacía (la comprobación de verdad la hace la nube del fabricante). Así
# que el flujo la prueba sola y sólo pide el código si la cámara la rechaza (una cámara
# que todavía tiene Internet). Es la misma que usa la app «HDlivecam Wi-Fi».
AUTO_TOKEN = "hdlivecam"
PRINTABLE = set(string.printable) - set("\r\n\t\x0b\x0c")


def _clean_code(value: str | None, size: int = 16) -> str | None:
    """Owner code as typed: 16 characters. Also accepts the 32-character hex form."""
    text = (value or "").strip()
    if len(text) == 2 * size and all(c in string.hexdigits for c in text):
        try:
            decoded = bytes.fromhex(text).decode("ascii")
        except (ValueError, UnicodeDecodeError):
            decoded = ""
        if decoded and all(c in PRINTABLE for c in decoded):
            text = decoded
    if not 1 <= len(text) <= size or not all(c in PRINTABLE for c in text):
        return None
    return text


CREDENTIALS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_TOKEN): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
        vol.Optional(CONF_SRCID): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
        vol.Optional(CONF_SRCID2, default=DEFAULT_SRCID2): str,
    }
)


class HDLiveCamConfigFlow(ConfigFlow, domain=DOMAIN):
    """Config flow of HDlivecam."""

    VERSION = 1

    def __init__(self) -> None:
        self._found: dict[str, Announce] = {}
        self._host: str | None = None
        self._did: str | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return HDLiveCamOptionsFlow()

    # ------------------------------------------------------------- helpers
    async def _async_check(self, host: str, user_input: dict[str, Any]) -> tuple[Credentials | None, dict[str, str]]:
        token = _clean_code(user_input.get(CONF_TOKEN))
        srcid = _clean_code(user_input.get(CONF_SRCID)) if user_input.get(CONF_SRCID) else token
        srcid2 = _clean_code(user_input.get(CONF_SRCID2) or DEFAULT_SRCID2)
        if token is None or srcid is None or srcid2 is None:
            return None, {"base": "bad_code"}
        credentials = Credentials(token, srcid, srcid2)

        def check() -> None:
            session = Session(host, credentials)
            try:
                session.open()
                session.config(CFG_DEVICE)
            finally:
                session.close()

        try:
            await self.hass.async_add_executor_job(check)
        except AuthError:
            return None, {"base": "invalid_auth"}
        except CameraNotFound:
            return None, {"base": "not_found"}
        except CameraError as err:
            _LOGGER.debug("checking %s: %s", host, err)
            return None, {"base": "cannot_connect"}
        return credentials, {}

    async def _async_use(self, announce: Announce) -> None:
        await self.async_set_unique_id(announce.did)
        self._abort_if_unique_id_configured(updates={CONF_HOST: announce.host})
        self._host = announce.host
        self._did = announce.did

    async def _async_autoconnect(self) -> ConfigFlowResult | None:
        """Prueba la credencial de relleno; si entra, se salta la pantalla del código."""
        credentials, _ = await self._async_check(self._host, {CONF_TOKEN: AUTO_TOKEN})
        if credentials is None:
            return None
        return self._async_create(credentials)

    def _async_create(self, credentials: Credentials) -> ConfigFlowResult:
        """Crea la entrada con unas credenciales que ya funcionan."""
        existing = self._async_current_entries(include_ignore=False)
        title = "HDlivecam" if not existing else f"HDlivecam {self._did[-4:]}"
        used_ports = {e.options.get(CONF_RTSP_PORT, DEFAULT_RTSP_PORT) for e in existing}
        port = DEFAULT_RTSP_PORT
        while port in used_ports:
            port += 1
        return self.async_create_entry(
            title=title,
            data={
                CONF_HOST: self._host,
                CONF_DID: self._did,
                CONF_TOKEN: credentials.token,
                CONF_SRCID: credentials.srcid,
                CONF_SRCID2: credentials.srcid2,
            },
            options={
                CONF_SCAN_MINUTES: DEFAULT_SCAN_MINUTES,
                CONF_RTSP_ENABLED: True,
                CONF_RTSP_PORT: port,
                CONF_RTSP_USERNAME: "",
                CONF_RTSP_PASSWORD: "",
                CONF_LIVE_STREAM: "main",
            },
        )

    # --------------------------------------------------------------- steps
    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Search the local network first."""
        if user_input is not None:
            choice = user_input["camera"]
            if choice == MANUAL or choice not in self._found:
                return await self.async_step_manual()
            await self._async_use(self._found[choice])
            result = await self._async_autoconnect()
            return result if result is not None else await self.async_step_credentials()

        networks = await async_local_networks(self.hass)
        found = await self.hass.async_add_executor_job(sweep, networks)
        configured = self._async_current_ids(include_ignore=False)
        self._found = {a.did: a for a in found if a.did not in configured}
        if not self._found:
            return await self.async_step_manual()
        options = [SelectOptionDict(value=did, label=f"{a.host}  ·  {did}") for did, a in self._found.items()]
        options.append(SelectOptionDict(value=MANUAL, label=MANUAL))
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required("camera", default=next(iter(self._found))): SelectSelector(
                        SelectSelectorConfig(options=options, mode=SelectSelectorMode.LIST, translation_key="camera")
                    )
                }
            ),
        )

    async def async_step_manual(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            announce = await self.hass.async_add_executor_job(probe, host)
            if announce is None:
                errors["base"] = "not_found"
            else:
                await self._async_use(announce)
                result = await self._async_autoconnect()
                return result if result is not None else await self.async_step_credentials()
        return self.async_show_form(
            step_id="manual",
            data_schema=vol.Schema({vol.Required(CONF_HOST, default=self._host or ""): str}),
            errors=errors,
        )

    async def async_step_dhcp(self, discovery_info: DhcpServiceInfo) -> ConfigFlowResult:
        """A device with a known MAC prefix: check that it really is one of these cameras."""
        announce = await self.hass.async_add_executor_job(probe, discovery_info.ip)
        if announce is None:
            return self.async_abort(reason="not_hdlivecam")
        await self._async_use(announce)
        self.context["title_placeholders"] = {"host": announce.host}
        result = await self._async_autoconnect()
        return result if result is not None else await self.async_step_credentials()

    async def async_step_credentials(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            credentials, errors = await self._async_check(self._host, user_input)
            if credentials is not None:
                return self._async_create(credentials)
        return self.async_show_form(
            step_id="credentials",
            data_schema=CREDENTIALS_SCHEMA,
            errors=errors,
            description_placeholders={"host": self._host or "", "did": self._did or ""},
        )

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        self._host = entry_data[CONF_HOST]
        self._did = entry_data.get(CONF_DID)
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            credentials, errors = await self._async_check(self._host, user_input)
            if credentials is not None:
                return self.async_update_reload_and_abort(
                    self._get_reauth_entry(),
                    data_updates={
                        CONF_TOKEN: credentials.token,
                        CONF_SRCID: credentials.srcid,
                        CONF_SRCID2: credentials.srcid2,
                    },
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=CREDENTIALS_SCHEMA,
            errors=errors,
            description_placeholders={"host": self._host or ""},
        )

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Change the IP address by hand."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            announce = await self.hass.async_add_executor_job(probe, host)
            if announce is None:
                errors["base"] = "not_found"
            elif announce.did != entry.unique_id:
                errors["base"] = "other_camera"
            else:
                return self.async_update_reload_and_abort(entry, data_updates={CONF_HOST: host})
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema({vol.Required(CONF_HOST, default=entry.data[CONF_HOST]): str}),
            errors=errors,
        )


class HDLiveCamOptionsFlow(OptionsFlow):
    """Polling interval and the RTSP server."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        options = self.config_entry.options
        errors: dict[str, str] = {}
        if user_input is not None:
            username = (user_input.get(CONF_RTSP_USERNAME) or "").strip()
            password = user_input.get(CONF_RTSP_PASSWORD) or ""
            if username and not password:
                errors[CONF_RTSP_PASSWORD] = "password_required"
            else:
                new = {
                    **options,
                    CONF_SCAN_MINUTES: int(user_input[CONF_SCAN_MINUTES]),
                    CONF_RTSP_ENABLED: user_input[CONF_RTSP_ENABLED],
                    CONF_RTSP_PORT: int(user_input[CONF_RTSP_PORT]),
                    CONF_RTSP_USERNAME: username,
                    CONF_RTSP_PASSWORD: password if username else "",
                    CONF_LIVE_STREAM: user_input[CONF_LIVE_STREAM],
                }
                return self.async_create_entry(data=new)

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_SCAN_MINUTES, default=options.get(CONF_SCAN_MINUTES, DEFAULT_SCAN_MINUTES)
                ): NumberSelector(
                    NumberSelectorConfig(min=1, max=60, step=1, mode=NumberSelectorMode.BOX, unit_of_measurement="min")
                ),
                vol.Required(CONF_RTSP_ENABLED, default=options.get(CONF_RTSP_ENABLED, True)): bool,
                vol.Required(CONF_RTSP_PORT, default=options.get(CONF_RTSP_PORT, DEFAULT_RTSP_PORT)): NumberSelector(
                    NumberSelectorConfig(min=1024, max=65535, step=1, mode=NumberSelectorMode.BOX)
                ),
                vol.Optional(
                    CONF_RTSP_USERNAME, description={"suggested_value": options.get(CONF_RTSP_USERNAME, "")}
                ): str,
                vol.Optional(
                    CONF_RTSP_PASSWORD, description={"suggested_value": options.get(CONF_RTSP_PASSWORD, "")}
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
                vol.Required(CONF_LIVE_STREAM, default=options.get(CONF_LIVE_STREAM, "main")): SelectSelector(
                    SelectSelectorConfig(options=list(LIVE_STREAMS), translation_key="live_stream")
                ),
            }
        )
        url = await async_rtsp_url(self.hass, int(options.get(CONF_RTSP_PORT, DEFAULT_RTSP_PORT)))
        return self.async_show_form(
            step_id="init", data_schema=schema, errors=errors, description_placeholders={"url": url}
        )

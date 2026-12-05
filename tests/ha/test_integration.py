"""Home Assistant tests (need pytest-homeassistant-custom-component). The camera is faked."""

from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from homeassistant import config_entries
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from custom_components.hdlivecam.const import CONF_DID, CONF_RTSP_ENABLED, CONF_TOKEN, DOMAIN
from custom_components.hdlivecam.hemeng import Announce, AuthError

ANNOUNCE = Announce(host="192.168.1.50", did="TESTDID0000ABCD", group="", tcp_port=8493, udp_port=5564)
RAW = {
    "did": "TESTDID0000ABCD",
    "device": {"battery": "1", "powerlevel": "87", "powersupply": "0", "sdcard": "1", "appversion": "v1", "audioflag": "1"},
    "camera": {"camlist": [{"recordstreamtype": "0", "streamlist": [{"streamid": "0", "width": "1920", "height": "1080"}]}]},
    "sdcard": {"total": "120570", "free": "20434"},
    "network": {"netinfo": [{"connect": "1", "ssid": "home", "sigstrength": "90", "ip": "192.168.1.50", "mac": "c8:fe:0f:00:00:01"}]},
    "time": "2026-12-04 15:05:50",
    "zone": "3600",
    "time_read_at": datetime(2026, 12, 4, 15, 5, 40, tzinfo=ZoneInfo("Europe/Madrid")).timestamp(),
    "days": ["2026-12-03", "2026-12-04"],
    "segments": [("2026-12-04 14:50:00", 600), ("2026-12-04 15:00:00", 300)],
}


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


class FakeSession:
    fail = None
    reject_token = None  # una cámara que valida contra la nube rechaza la credencial de relleno

    def __init__(self, host, credentials, **kwargs):
        self.host = host
        self.credentials = credentials

    def open(self):
        if FakeSession.fail:
            raise FakeSession.fail
        if FakeSession.reject_token is not None and self.credentials.token == FakeSession.reject_token:
            raise AuthError("rechazada")
        return ANNOUNCE

    def config(self, cfgtype, timeout=6.0):
        return {}

    def close(self):
        pass


class FakeCamera:
    def __init__(self, host, credentials, *, did=None, streamid=0, audio=True, logger=None):
        self.host = host
        self.did = did
        self.audio = audio
        self.auth_failures = 0
        self.live_users = 0
        self.calls = []
        from custom_components.hdlivecam.hemeng import MediaHub

        self.hub = MediaHub()

    def start(self):
        pass

    def stop(self):
        pass

    def read_status(self):
        return dict(RAW)

    def set_record_quality(self, quality):
        self.calls.append(("quality", quality))
        return quality

    def set_clock(self, when, offset):
        self.calls.append(("clock", when, offset))
        return when.strftime("%Y-%m-%d %H:%M:%S")

    def show_on_clock(self, when, offset):
        self.calls.append(("show", when, offset))
        return True

    def set_audio(self, enabled):
        self.audio = enabled


class FakeRtsp:
    clients = 0

    def __init__(self, camera, port, **kwargs):
        self.port = port

    def start(self):
        pass

    def stop(self):
        pass


@pytest.fixture
def fakes():
    FakeSession.fail = None
    FakeSession.reject_token = None
    with (
        patch("custom_components.hdlivecam.config_flow.sweep", return_value=[ANNOUNCE]),
        patch("custom_components.hdlivecam.config_flow.probe", return_value=ANNOUNCE),
        patch("custom_components.hdlivecam.config_flow.Session", FakeSession),
        patch("custom_components.hdlivecam.Camera", FakeCamera),
        patch("custom_components.hdlivecam.RtspServer", FakeRtsp),
    ):
        yield


async def _add(hass: HomeAssistant):
    # Sin Internet la cámara acepta la credencial de relleno: al elegirla, conecta sola.
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"camera": ANNOUNCE.did})
    await hass.async_block_till_done()
    return result


async def test_user_flow_and_entities(hass: HomeAssistant, fakes) -> None:
    hass.config.language = "es"
    await hass.config.async_set_time_zone("Europe/Madrid")
    result = await _add(hass)
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    assert result["data"][CONF_HOST] == "192.168.1.50" and result["data"][CONF_DID] == ANNOUNCE.did
    assert result["options"][CONF_RTSP_ENABLED] is True
    states = {s.entity_id: s.state for s in hass.states.async_all()}
    for entity_id in (
        "sensor.hdlivecam_bateria",
        "sensor.hdlivecam_sd_libre",
        "binary_sensor.hdlivecam_reloj_desfasado",
        "binary_sensor.hdlivecam_grabando_en_sd",
        "select.hdlivecam_sd_calidad",
        "switch.hdlivecam_audio_del_directo",
        "switch.hdlivecam_mostrar_numero_en_la_imagen",
        "text.hdlivecam_numero_en_la_imagen",
        "button.hdlivecam_poner_en_hora",
        "camera.hdlivecam_directo",
        "sensor.hdlivecam_sd_ultima_grabacion",
        "sensor.hdlivecam_sd_grabacion_mas_antigua",
    ):
        assert entity_id in states, (entity_id, sorted(states))
    assert states["sensor.hdlivecam_bateria"] == "87"
    assert states["select.hdlivecam_sd_calidad"] == "hd"
    assert states["binary_sensor.hdlivecam_reloj_desfasado"] == "off"
    print(sorted(states.items()))


async def test_display_and_settings(hass: HomeAssistant, fakes) -> None:
    hass.config.language = "es"
    await _add(hass)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    camera = entry.runtime_data.camera
    await hass.services.async_call("text", "set_value", {"entity_id": "text.hdlivecam_numero_en_la_imagen", "value": "2130"}, blocking=True)
    assert hass.states.get("text.hdlivecam_numero_en_la_imagen").state == "21:30"
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.hdlivecam_mostrar_numero_en_la_imagen"}, blocking=True)
    assert camera.calls[-1][0] == "show" and camera.calls[-1][1].strftime("%H:%M:%S") == "21:30:00"
    assert hass.states.get("switch.hdlivecam_mostrar_numero_en_la_imagen").state == "on"
    from homeassistant.helpers import issue_registry as ir

    assert ir.async_get(hass).async_get_issue(DOMAIN, f"display_active_{entry.entry_id}")
    await hass.services.async_call("switch", "turn_off", {"entity_id": "switch.hdlivecam_mostrar_numero_en_la_imagen"}, blocking=True)
    assert camera.calls[-1][0] == "clock"
    assert not ir.async_get(hass).async_get_issue(DOMAIN, f"display_active_{entry.entry_id}")
    await hass.services.async_call("select", "select_option", {"entity_id": "select.hdlivecam_sd_calidad", "option": "vga"}, blocking=True)
    assert ("quality", "vga") in camera.calls
    await hass.services.async_call("switch", "turn_off", {"entity_id": "switch.hdlivecam_audio_del_directo"}, blocking=True)
    assert camera.audio is False and entry.options["audio"] is False
    assert entry.state is config_entries.ConfigEntryState.LOADED  # no reload for these
    await hass.services.async_call("button", "press", {"entity_id": "button.hdlivecam_poner_en_hora"}, blocking=True)
    assert camera.calls[-1][0] == "clock"
    with pytest.raises(Exception):
        await hass.services.async_call("text", "set_value", {"entity_id": "text.hdlivecam_numero_en_la_imagen", "value": "2575"}, blocking=True)


async def test_bad_code(hass: HomeAssistant, fakes) -> None:
    FakeSession.fail = AuthError("no")
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"camera": ANNOUNCE.did})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_TOKEN: "0123456789abcdef"})
    assert result["errors"] == {"base": "invalid_auth"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_TOKEN: "short code with spaces and too long"})
    assert result["errors"] == {"base": "bad_code"}


async def test_owner_code_fallback(hass: HomeAssistant, fakes) -> None:
    # Una cámara que aún valida contra la nube rechaza la de relleno: pide el código.
    FakeSession.reject_token = "hdlivecam"
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"camera": ANNOUNCE.did})
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "credentials"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_TOKEN: "0123456789abcdef"})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_TOKEN] == "0123456789abcdef"


async def test_dhcp(hass: HomeAssistant, fakes) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=DhcpServiceInfo(ip="192.168.1.50", hostname="cam", macaddress="c8fe0f000001"),
    )
    # Descubierta y conectada sola con la credencial de relleno (sin pedir el código).
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    with patch("custom_components.hdlivecam.config_flow.probe", return_value=None):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_DHCP},
            data=DhcpServiceInfo(ip="192.168.1.77", hostname="x", macaddress="c8fe0f000002"),
        )
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "not_hdlivecam"


async def test_options_and_unload(hass: HomeAssistant, fakes) -> None:
    await _add(hass)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["description_placeholders"] == {"url": f"rtsp://10.10.10.10:{entry.options['rtsp_port']}/cam"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"scan_minutes": 10, "rtsp_enabled": True, "rtsp_port": 8600, "rtsp_username": "u", "rtsp_password": "", "live_stream": "sub"},
    )
    assert result["errors"] == {"rtsp_password": "password_required"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"scan_minutes": 10, "rtsp_enabled": True, "rtsp_port": 8600, "rtsp_username": "u", "rtsp_password": "p w", "live_stream": "sub"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert entry.runtime_data.stream_url == "rtsp://u:p%20w@127.0.0.1:8600/cam"
    assert await hass.config_entries.async_unload(entry.entry_id)

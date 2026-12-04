"""Camera entity: live view through the integration's own RTSP server."""

from __future__ import annotations

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.components.ffmpeg import async_get_image
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import HDLiveCamConfigEntry
from .entity import HDLiveCamEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: HDLiveCamConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    runtime = entry.runtime_data
    if runtime.stream_url is not None:
        async_add_entities([HDLiveCamCamera(runtime.coordinator, runtime.stream_url)])


class HDLiveCamCamera(HDLiveCamEntity, Camera):
    _attr_supported_features = CameraEntityFeature.STREAM

    def __init__(self, coordinator, url: str) -> None:
        HDLiveCamEntity.__init__(self, coordinator, "live")
        Camera.__init__(self)
        self._url = url

    async def stream_source(self) -> str:
        return self._url

    async def async_camera_image(self, width: int | None = None, height: int | None = None) -> bytes | None:
        return await async_get_image(
            self.hass, f"-rtsp_transport tcp -i {self._url}", width=width, height=height
        )

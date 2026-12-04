"""Switches: audio in the live stream, number on the image."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import HDLiveCamConfigEntry
from .entity import HDLiveCamEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant, entry: HDLiveCamConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data.coordinator
    entities: list[SwitchEntity] = [HDLiveCamDisplaySwitch(coordinator)]
    if entry.runtime_data.rtsp is not None:
        entities.append(HDLiveCamAudioSwitch(coordinator))
    async_add_entities(entities)


class HDLiveCamAudioSwitch(HDLiveCamEntity, SwitchEntity):
    """Microphone in the live stream (Frigate, Home Assistant...). The SD card
    recordings are not affected."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "audio")

    @property
    def is_on(self) -> bool:
        return self.coordinator.camera.audio

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_audio(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_audio(False)


class HDLiveCamDisplaySwitch(HDLiveCamEntity, SwitchEntity):
    """Shows the number of the "number on the image" text instead of the time.

    The camera only lets us change its clock, so the number goes where the time
    is drawn and is sent again every 20 s. While it is on, the camera clock (and
    the time of its SD recordings) is wrong; turning it off puts the real time back.
    """

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "display")

    @property
    def is_on(self) -> bool:
        return self.coordinator.display_active

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_start_display()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_stop_display()

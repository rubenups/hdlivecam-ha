"""Text: the number to show on the image (instead of the time)."""

from __future__ import annotations

from homeassistant.components.text import TextEntity, TextMode
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import HDLiveCamConfigEntry
from .entity import HDLiveCamEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant, entry: HDLiveCamConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([HDLiveCamDisplayText(entry.runtime_data.coordinator)])


class HDLiveCamDisplayText(HDLiveCamEntity, TextEntity):
    """Four digits shown as HH:MM where the camera draws the time (00:00 to 23:59).

    The camera firmware only draws its date and time, so letters are not
    possible: the hours part goes from 00 to 23 and the minutes from 00 to 59.
    """

    _attr_mode = TextMode.TEXT
    _attr_native_min = 3
    _attr_native_max = 5
    _attr_pattern = r"^([01]?[0-9]|2[0-3])[:.]?[0-5][0-9]$"

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "display_text")

    @property
    def native_value(self) -> str:
        return self.coordinator.display_text

    async def async_set_value(self, value: str) -> None:
        await self.coordinator.async_set_display_text(value)

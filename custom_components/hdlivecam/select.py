"""Select: quality the camera records to its SD card."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import HDLiveCamConfigEntry
from .entity import HDLiveCamEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant, entry: HDLiveCamConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([HDLiveCamQualitySelect(entry.runtime_data.coordinator)])


class HDLiveCamQualitySelect(HDLiveCamEntity, SelectEntity):
    """HD (1920x1080, about 15 GB a day) or VGA (640x360)."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = ["hd", "vga"]

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "sd_quality")

    @property
    def current_option(self) -> str | None:
        return (self.coordinator.data or {}).get("sd_quality")

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.async_set_quality(option)

"""Binary sensors: plugged in, recording to the SD card, clock wrong."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import HDLiveCamConfigEntry
from .entity import HDLiveCamEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class HDLiveCamBinaryDescription(BinarySensorEntityDescription):
    value_fn: Callable[[dict[str, Any]], bool | None]


BINARY_SENSORS: tuple[HDLiveCamBinaryDescription, ...] = (
    HDLiveCamBinaryDescription(
        key="plugged",
        device_class=BinarySensorDeviceClass.PLUG,
        value_fn=lambda data: data.get("plugged"),
    ),
    HDLiveCamBinaryDescription(
        key="recording",
        device_class=BinarySensorDeviceClass.RUNNING,
        value_fn=lambda data: data.get("sd_recording"),
    ),
    HDLiveCamBinaryDescription(
        key="clock_wrong",
        device_class=BinarySensorDeviceClass.PROBLEM,
        value_fn=lambda data: data.get("clock_wrong"),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: HDLiveCamConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data.coordinator
    async_add_entities(HDLiveCamBinarySensor(coordinator, description) for description in BINARY_SENSORS)


class HDLiveCamBinarySensor(HDLiveCamEntity, BinarySensorEntity):
    entity_description: HDLiveCamBinaryDescription

    def __init__(self, coordinator, description: HDLiveCamBinaryDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool | None:
        return self.entity_description.value_fn(self.coordinator.data or {})

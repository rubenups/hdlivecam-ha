"""Sensors: battery, SD card, Wi-Fi and clock."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfInformation, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import HDLiveCamConfigEntry
from .entity import HDLiveCamEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class HDLiveCamSensorDescription(SensorEntityDescription):
    value_fn: Callable[[dict[str, Any]], Any]
    exists_fn: Callable[[dict[str, Any]], bool] = lambda data: True


def _camera_time(data: dict[str, Any]) -> str | None:
    value = data.get("camera_time")
    return value.strftime("%Y-%m-%d %H:%M:%S") if isinstance(value, datetime) else None


SENSORS: tuple[HDLiveCamSensorDescription, ...] = (
    HDLiveCamSensorDescription(
        key="battery",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.get("battery"),
        exists_fn=lambda data: data.get("has_battery", False),
    ),
    HDLiveCamSensorDescription(
        key="sd_free",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.GIGABYTES,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda data: data.get("sd_free"),
    ),
    HDLiveCamSensorDescription(
        key="sd_used",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda data: data.get("sd_used"),
    ),
    HDLiveCamSensorDescription(
        key="sd_total",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.GIGABYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.get("sd_total"),
    ),
    HDLiveCamSensorDescription(
        key="sd_minutes_without_recording",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda data: data.get("sd_minutes_without_recording"),
    ),
    HDLiveCamSensorDescription(
        key="sd_last_recording",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda data: data.get("sd_last_recording"),
    ),
    HDLiveCamSensorDescription(
        key="sd_oldest_recording",
        device_class=SensorDeviceClass.DATE,
        value_fn=lambda data: data.get("sd_oldest_day") if isinstance(data.get("sd_oldest_day"), date) else None,
    ),
    HDLiveCamSensorDescription(
        key="sd_days",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.get("sd_days"),
    ),
    HDLiveCamSensorDescription(
        key="wifi_signal",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.get("wifi_signal"),
    ),
    HDLiveCamSensorDescription(
        key="wifi_ssid",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.get("wifi_ssid"),
    ),
    HDLiveCamSensorDescription(
        key="ip",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.get("ip"),
    ),
    HDLiveCamSensorDescription(
        key="firmware",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.get("firmware"),
    ),
    HDLiveCamSensorDescription(
        key="camera_time",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_camera_time,
    ),
    HDLiveCamSensorDescription(
        key="clock_offset",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.get("clock_offset"),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: HDLiveCamConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data.coordinator
    data = coordinator.data or {}
    async_add_entities(
        HDLiveCamSensor(coordinator, description) for description in SENSORS if description.exists_fn(data)
    )


class HDLiveCamSensor(HDLiveCamEntity, SensorEntity):
    entity_description: HDLiveCamSensorDescription

    def __init__(self, coordinator, description: HDLiveCamSensorDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self.coordinator.data or {})

"""Base entity of the HDlivecam integration."""

from __future__ import annotations

from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo, format_mac
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import HDLiveCamCoordinator


class HDLiveCamEntity(CoordinatorEntity[HDLiveCamCoordinator]):
    """An entity of one camera."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: HDLiveCamCoordinator, key: str) -> None:
        super().__init__(coordinator)
        did = coordinator.camera.did
        data = coordinator.data or {}
        self._attr_unique_id = f"{did}_{key}"
        self._attr_translation_key = key
        mac = data.get("mac")
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, did)},
            connections={(CONNECTION_NETWORK_MAC, format_mac(mac))} if mac else set(),
            name=coordinator.config_entry.title,
            manufacturer=MANUFACTURER,
            model="HDlivecam",
            sw_version=data.get("firmware"),
            hw_version=data.get("os_version"),
            serial_number=did,
        )

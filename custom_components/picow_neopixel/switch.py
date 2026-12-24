"""Device-backed configuration switches for PicoW NeoPixel."""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_DEVICE_ID, DOMAIN
from .coordinator import PicoWNeoPixelCoordinator
from .device_info import build_device_info


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Only add the switch when firmware reports the setting."""
    coordinator: PicoWNeoPixelCoordinator = hass.data[DOMAIN][entry.entry_id]
    if "restore_last_state" in coordinator.data.get("state", {}):
        async_add_entities([PicoWNeoPixelRestoreSwitch(coordinator, entry)])


class PicoWNeoPixelRestoreSwitch(
    CoordinatorEntity[PicoWNeoPixelCoordinator], SwitchEntity
):
    """Control persistent restoration on the device, independent of HA uptime."""

    _attr_has_entity_name = True
    _attr_translation_key = "restore_last_state"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:backup-restore"

    def __init__(
        self,
        coordinator: PicoWNeoPixelCoordinator,
        entry: ConfigEntry,
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.data[CONF_DEVICE_ID]}_restore_last_state"
        self._attr_device_info = build_device_info(entry, (coordinator.data or {}).get("info"))

    @property
    def available(self) -> bool:
        """Follow device availability and firmware support."""
        return (
            self.coordinator.available
            and super().available
            and "restore_last_state" in self.coordinator.data.get("state", {})
        )

    @property
    def is_on(self) -> bool | None:
        """Read the preference confirmed by the device."""
        return self.coordinator.data.get("state", {}).get("restore_last_state")

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_send_command({"restore_last_state": True})

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_send_command({"restore_last_state": False})

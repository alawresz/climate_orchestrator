"""Shared base entity and device-info helpers for Climate Orchestrator."""

from __future__ import annotations

from typing import Any, cast

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import slugify

from .const import AREA_MODEL, DEFAULT_TITLE, DOMAIN, MANUFACTURER, MODEL
from .coordinator import SmartClimateCoordinator

# HA 2026.x deprecated ``via_device`` on DeviceInfo in favour of ``via_device_id``;
# keep the legacy key for the HA 2026.3 floor (hacs.json).
_SUPPORTS_VIA_DEVICE_ID = "via_device_id" in DeviceInfo.__annotations__


def hub_device_info(entry_id: str) -> DeviceInfo:
    """Return the whole-home hub device."""
    return DeviceInfo(
        identifiers={(DOMAIN, entry_id)},
        name=DEFAULT_TITLE,
        manufacturer=MANUFACTURER,
        model=MODEL,
    )


def area_device_identifier(entry_id: str, area_id: str) -> str:
    """Return the device-registry identifier string for an area child device."""
    return f"{entry_id}_area_{area_id}"


def area_entity_id(domain: str, area_name: str, *parts: str) -> str:
    """Suggest an entity ID for an entity on an area child device.

    The friendly name has no area, so the device name must contain it. Newer HA
    also puts the area before the device name in a generated ID, which gives
    ``kitchen_kitchen_thermostat``.
    """
    return f"{domain}.{slugify(' '.join((area_name, 'Thermostat', *parts)))}"


def area_device_info(
    entry_id: str,
    area_id: str,
    area_name: str,
    *,
    hub_device_id: str | None = None,
) -> DeviceInfo:
    """Return the per-area child device (linked to the hub)."""
    info = DeviceInfo(
        identifiers={(DOMAIN, area_device_identifier(entry_id, area_id))},
        name=f"{area_name} Thermostat",
        manufacturer=MANUFACTURER,
        model=AREA_MODEL,
        suggested_area=area_name,
    )
    if _SUPPORTS_VIA_DEVICE_ID:
        if hub_device_id is not None:
            info["via_device_id"] = hub_device_id
    else:
        cast("dict[str, Any]", info)["via_device"] = (DOMAIN, entry_id)
    return info


class SmartClimateBaseEntity(CoordinatorEntity[SmartClimateCoordinator]):
    """Base entity binding all platforms to the whole-home hub device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: SmartClimateCoordinator) -> None:
        """Initialise the base entity and attach it to the hub device."""
        super().__init__(coordinator)
        self._attr_device_info = hub_device_info(coordinator.entry.entry_id)

    @callback
    def _handle_coordinator_update(self) -> None:
        """Write state under the cycle's triggering context, if any."""
        if (context := self.coordinator.cycle_context) is not None:
            self.async_set_context(context)
        else:
            self._context = None
            self._context_set = None
        super()._handle_coordinator_update()

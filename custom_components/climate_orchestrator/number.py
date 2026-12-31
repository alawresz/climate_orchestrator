"""User-adjustable numeric tuning parameters (persisted)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.components.number import NumberMode, RestoreNumber
from homeassistant.const import EntityCategory, UnitOfTemperature
from homeassistant.helpers import area_registry as ar

from .const import (
    AREA_BAND_OFFSET_DEFAULT,
    AREA_BAND_OFFSET_LIMIT,
    PRESET_BOOST,
    TARGET_TEMP_STEP,
)
from .entity import hub_device_info
from .sensing.registry import resolve_area_id
from .settings import (
    AC_DRAIN_NUMBER_SETTINGS,
    BOOST_NUMBER_SETTINGS,
    NUMBER_SETTINGS,
    PRESET_NUMBER_SETTINGS,
    NumberSetting,
    area_offset_key,
    preset_number_key,
)

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

    from .coordinator import SmartClimateConfigEntry, SmartClimateCoordinator


# Writes are funneled through the coordinator; entity updates are pushed
# snapshots, so platform-level update serialization is unnecessary.
PARALLEL_UPDATES = 0


def _managed_area_ids(
    hass: HomeAssistant, coordinator: SmartClimateCoordinator
) -> list[str]:
    """Distinct areas (in device order) that contain a managed device."""
    seen: set[str] = set()
    ordered: list[str] = []
    for entity_id in coordinator.device_ids:
        area_id = resolve_area_id(hass, entity_id)
        if area_id is not None and area_id not in seen:
            seen.add(area_id)
            ordered.append(area_id)
    return ordered


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SmartClimateConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the tuning, per-preset, and per-area number entities."""
    coordinator = entry.runtime_data
    # Setpoint/boost numbers only for the presets the user chose to expose.
    enabled = coordinator.enabled_presets
    preset_keys = {
        preset_number_key(preset, edge)
        for preset in enabled
        for edge in ("heat", "cool")
    }
    boost_settings = BOOST_NUMBER_SETTINGS if PRESET_BOOST in enabled else ()
    # The drain grace number exists only when drain protection is in play.
    drain_settings = (
        AC_DRAIN_NUMBER_SETTINGS if coordinator.ac_drain_protection_available else ()
    )
    entities: list[RestoreNumber] = [
        SmartClimateNumber(coordinator, setting)
        for setting in (
            *NUMBER_SETTINGS,
            *(s for s in PRESET_NUMBER_SETTINGS if s.key in preset_keys),
            *boost_settings,
            *drain_settings,
        )
    ]
    area_reg = ar.async_get(hass)
    for area_id in _managed_area_ids(hass, coordinator):
        area = area_reg.async_get_area(area_id)
        name = area.name if area is not None else area_id
        entities.append(SmartClimateAreaOffsetNumber(coordinator, area_id, name))
    async_add_entities(entities)


class _RestoredSettingNumber(RestoreNumber):
    """Shared restore/write behaviour for the persisted setting numbers."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX

    _coordinator: SmartClimateCoordinator

    async def async_added_to_hass(self) -> None:
        """Restore the last set value across restarts."""
        await super().async_added_to_hass()
        last = await self.async_get_last_number_data()
        if last is not None and last.native_value is not None:
            self._attr_native_value = last.native_value

    async def async_set_native_value(self, value: float) -> None:
        """Persist a new value and re-run control."""
        self._attr_native_value = value
        self.async_write_ha_state()
        await self._coordinator.async_refresh_with_context(self._context)


class SmartClimateNumber(_RestoredSettingNumber):
    """A persisted, runtime-adjustable control parameter (unit per setting)."""

    def __init__(
        self, coordinator: SmartClimateCoordinator, setting: NumberSetting
    ) -> None:
        """Initialise from a setting description."""
        self._coordinator = coordinator
        self._setting = setting
        self._attr_unique_id = f"{coordinator.entry.entry_id}_{setting.key}"
        self._attr_translation_key = setting.key
        self._attr_native_unit_of_measurement = setting.unit
        self._attr_native_min_value = setting.min_value
        self._attr_native_max_value = setting.max_value
        self._attr_native_step = setting.step
        self._attr_native_value = setting.default
        self._attr_device_info = hub_device_info(coordinator.entry.entry_id)


class SmartClimateAreaOffsetNumber(_RestoredSettingNumber):
    """Per-area comfort band offset (°C); positive runs the area warmer."""

    _attr_translation_key = "area_band_offset"
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_native_min_value = -AREA_BAND_OFFSET_LIMIT
    _attr_native_max_value = AREA_BAND_OFFSET_LIMIT
    _attr_native_step = TARGET_TEMP_STEP
    # A box opens the phone number keypad, which has no minus key.
    _attr_mode = NumberMode.SLIDER

    def __init__(
        self,
        coordinator: SmartClimateCoordinator,
        area_id: str,
        area_name: str,
    ) -> None:
        """Initialise for one area."""
        self._coordinator = coordinator
        key = area_offset_key(area_id)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_{key}"
        self._attr_translation_placeholders = {"area": area_name}
        self._attr_native_value = AREA_BAND_OFFSET_DEFAULT
        self._attr_device_info = hub_device_info(coordinator.entry.entry_id)

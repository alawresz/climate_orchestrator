"""User-adjustable numeric tuning parameters (persisted)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.components.number import NumberMode, RestoreNumber
from homeassistant.const import EntityCategory, UnitOfTemperature
from homeassistant.core import CALLBACK_TYPE, callback

from .const import (
    AREA_BAND_OFFSET_DEFAULT,
    AREA_BAND_OFFSET_LIMIT,
    PRESET_BOOST,
    TARGET_TEMP_STEP,
)
from .entity import area_device_info, area_entity_id, hub_device_info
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
    from homeassistant.core import Context, HomeAssistant
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

    from .coordinator import SmartClimateConfigEntry, SmartClimateCoordinator


# Writes are funneled through the coordinator; entity updates are pushed
# snapshots, so platform-level update serialization is unnecessary.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    _hass: HomeAssistant,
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
    entities.extend(
        SmartClimateAreaOffsetNumber(
            coordinator, area_id, coordinator.areas.area_name(area_id)
        )
        for area_id in coordinator.areas.managed_area_ids()
    )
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
        """Initialise for one area (attached to its area child device if enabled)."""
        self._coordinator = coordinator
        self._area_id = area_id
        self._unsub_writer: CALLBACK_TYPE | None = None
        key = area_offset_key(area_id)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_{key}"
        self._attr_translation_placeholders = {"area": area_name}
        self._attr_native_value = AREA_BAND_OFFSET_DEFAULT
        self._attr_device_info = (
            area_device_info(
                coordinator.entry.entry_id,
                area_id,
                area_name,
                hub_device_id=coordinator.hub_device_id,
            )
            if coordinator.expose_area_climates
            else hub_device_info(coordinator.entry.entry_id)
        )
        if coordinator.expose_area_climates:
            self.entity_id = area_entity_id("number", area_name, "band offset")

    @callback
    def _write_offset_from_climate(
        self, value: float, context: Context | None = None
    ) -> None:
        """Update the persisted offset without triggering a second refresh."""
        if context is not None:
            self.async_set_context(context)
        else:
            self._context = None
            self._context_set = None
        self._attr_native_value = value
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        """Restore the offset and register the live writer with the coordinator."""
        await super().async_added_to_hass()
        self._unsub_writer = self._coordinator.areas.register_area_offset_writer(
            self._area_id, self._write_offset_from_climate
        )

    async def async_will_remove_from_hass(self) -> None:
        """Unregister the writer on unload/reload."""
        if self._unsub_writer is not None:
            self._unsub_writer()
            self._unsub_writer = None
        await super().async_will_remove_from_hass()

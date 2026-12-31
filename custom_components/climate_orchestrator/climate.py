"""Whole-home and per-area climate entities for Climate Orchestrator.

The hub exposes ``climate.climate_orchestrator``, the single whole-home control
surface (mode, preset, comfort band, fan/swing). Each managed Home Assistant
area optionally gets an offset-backed ``SmartClimateAreaClimateEntity`` on a
child device that projects the master band shifted by that area's band offset.
"""

from __future__ import annotations

from abc import abstractmethod
import asyncio
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.components.climate import (
    ATTR_FAN_MODE,
    ATTR_HVAC_MODE,
    ATTR_SWING_MODE,
    ATTR_TARGET_TEMP_HIGH,
    ATTR_TARGET_TEMP_LOW,
    SERVICE_SET_FAN_MODE,
    SERVICE_SET_SWING_MODE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
)
from homeassistant.const import ATTR_ENTITY_ID, ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_platform
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.restore_state import RestoredExtraData, RestoreEntity
from homeassistant.helpers.temperature import display_temp
from homeassistant.util import dt as dt_util
import voluptuous as vol

from .const import (
    AREA_BAND_OFFSET_LIMIT,
    DEFAULT_PRESET,
    DEFAULT_PRESETS,
    DOMAIN,
    EVENT_CLIMATE_ORCHESTRATOR,
    EVENT_TYPE_BOOST_ENDED,
    EVENT_TYPE_BOOST_STARTED,
    MAX_TEMP,
    MIN_TEMP,
    PRESET_BOOST,
    PRESET_FOLLOW_MASTER,
    PRESET_MANUAL,
    SERVICE_RESET_MPC_LEARNING,
    SERVICE_RUN_VALVE_MAINTENANCE,
    TARGET_TEMP_STEP,
)
from .control.comfort import effective_temperature
from .control.hysteresis import Demand
from .control.numeric import clamp, compute_area_offset, push_band_edge
from .entity import SmartClimateBaseEntity, area_device_info, area_entity_id
from .models import Band, MasterState
from .settings import area_band_offset, clamped_number_value, preset_band
from .util import as_float, band_edge, to_celsius

if TYPE_CHECKING:
    from datetime import datetime

    from homeassistant.core import CALLBACK_TYPE, Context, HomeAssistant, State
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

    from .coordinator import SmartClimateConfigEntry, SmartClimateCoordinator

# Writes are funneled through the coordinator; entity updates are pushed
# snapshots, so platform-level update serialization is unnecessary.
PARALLEL_UPDATES = 0

_BASE_FEATURES = ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF


async def async_setup_entry(
    _hass: HomeAssistant,
    entry: SmartClimateConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the whole-home and per-area climate entities and services."""
    coordinator = entry.runtime_data
    entities: list[ClimateEntity] = [SmartClimateClimateEntity(coordinator)]
    if coordinator.expose_area_climates:
        entities.extend(
            SmartClimateAreaClimateEntity(
                coordinator, area_id, coordinator.areas.area_name(area_id)
            )
            for area_id in coordinator.areas.managed_area_ids()
        )
    async_add_entities(entities)

    platform = entity_platform.async_get_current_platform()
    service_schema: dict[Any, Any] = {vol.Optional("trvs"): cv.entity_ids}
    platform.async_register_entity_service(
        SERVICE_RESET_MPC_LEARNING, service_schema, "async_reset_mpc_learning"
    )
    platform.async_register_entity_service(
        SERVICE_RUN_VALVE_MAINTENANCE, service_schema, "async_run_valve_maintenance"
    )


def _remaining_boost_seconds(raw_until: Any) -> tuple[datetime | None, float]:
    """Parse a restored ``boost_until`` timestamp and return remaining seconds."""
    until = dt_util.parse_datetime(raw_until) if isinstance(raw_until, str) else None
    remaining = (until - dt_util.utcnow()).total_seconds() if until is not None else 0.0
    return until, remaining


class _OrchestratedClimateEntity(SmartClimateBaseEntity, RestoreEntity, ClimateEntity):
    """Shared hardware capabilities, AC fan/swing, boost timer, and services."""

    _attr_name = None  # inherit device name (hub or per-area child device)
    _attr_icon = "mdi:thermostat"  # mdi:home-thermostat is not a real MDI name
    _attr_target_temperature_step = TARGET_TEMP_STEP
    _attr_min_temp = MIN_TEMP
    _attr_max_temp = MAX_TEMP
    _enable_turn_on_off_backwards_compatibility = False

    def __init__(self, coordinator: SmartClimateCoordinator) -> None:
        """Initialise shared fan/swing and boost-timer bookkeeping."""
        super().__init__(coordinator)
        self._attr_fan_mode: str | None = None
        self._attr_swing_mode: str | None = None
        self._boost_demand: str = "heat"
        self._boost_until: datetime | None = None
        self._boost_unsub: CALLBACK_TYPE | None = None

    # --- Subclass hooks ------------------------------------------------------

    @abstractmethod
    def _trv_ids(self) -> list[str]:
        """TRV entities governed by this climate entity."""

    @abstractmethod
    def _ac_ids(self) -> list[str]:
        """AC entities governed by this climate entity."""

    @property
    @abstractmethod
    def native_current_temperature(self) -> float | None:
        """Current effective temperature for this climate entity."""

    @abstractmethod
    def _display_band_edges(self) -> tuple[float, float]:
        """Return displayed ``(heat_edge, cool_edge)`` for this climate entity."""

    @abstractmethod
    def _boost_reference_edges(self) -> tuple[float, float]:
        """Band edges used to decide heat vs. cool boost direction."""

    @abstractmethod
    def _boost_fallback_preset(self) -> str | None:
        """Preset to revert to when boost ends or is cancelled."""

    def _on_boost_direction_change(self, _direction: str | None) -> None:
        """Notify the coordinator when boost direction changes (area override)."""

    def _boost_event_scope(self) -> dict[str, Any]:
        """Extra scope fields attached to boost bus events (area_id on rooms)."""
        return {}

    @abstractmethod
    async def _apply_and_control(self) -> None:
        """Persist state, clear scoped overrides, and run a control cycle."""

    def _boost_previous_for_event(self) -> str | None:
        """Preset name reported as ``previous_preset`` on ``boost_started``."""
        return self._boost_fallback_preset()

    def _start_boost_common(self) -> None:
        """Activate (or restart) boost, arm the timer, and announce start."""
        starting = self._attr_preset_mode != PRESET_BOOST
        if starting:
            self._boost_demand = self._boost_direction()
            self._attr_preset_mode = PRESET_BOOST
            self._on_boost_direction_change(self._boost_demand)
        until = self._arm_boost_timer()
        if starting:
            self._fire_boost_event(
                EVENT_TYPE_BOOST_STARTED,
                {
                    "direction": self._boost_demand,
                    "previous_preset": self._boost_previous_for_event(),
                    "until": until.isoformat(),
                },
                context=self._context,
            )

    def _cancel_boost_with_event(self, *, reverted_to: str) -> None:
        """Cancel a running boost (user takeover), announcing it on the bus."""
        if self._attr_preset_mode == PRESET_BOOST:
            self._fire_boost_event(
                EVENT_TYPE_BOOST_ENDED,
                {"reason": "cancelled", "reverted_to": reverted_to},
                context=self._context,
            )
            self._attr_preset_mode = self._boost_fallback_preset()
        self._clear_boost_state()

    def _end_boost(self) -> None:
        """Revert to the fallback preset on boost expiry and announce it."""
        fallback = self._boost_fallback_preset()
        self._attr_preset_mode = fallback
        self._clear_boost_state()
        self._fire_boost_event(
            EVENT_TYPE_BOOST_ENDED, {"reason": "expired", "reverted_to": fallback}
        )

    def _clear_boost_state(self) -> None:
        """Stop the boost timer and clear transient boost state."""
        self._cancel_boost_timer()
        self._boost_until = None
        self._on_boost_direction_change(None)

    # --- Hardware capabilities & target projection ---------------------------

    @property
    def _can_heat(self) -> bool:
        """Heating-capable: a TRV is present, or an AC with heating assist on."""
        if self._trv_ids():
            return True
        if not self._ac_ids():
            return False
        return self.coordinator.current_settings().ac_heating_assist

    @property
    def _can_cool(self) -> bool:
        """Whether any cooling device (AC) is in scope."""
        return bool(self._ac_ids())

    @property
    def _dual(self) -> bool:
        """Whether the entity presents a two-setpoint heat/cool band."""
        return self._can_heat and self._can_cool

    @property
    def _on_mode(self) -> HVACMode:
        """The single 'on' mode the in-scope hardware supports."""
        if self._dual:
            return HVACMode.HEAT_COOL
        if self._can_cool:
            return HVACMode.COOL
        return HVACMode.HEAT

    @property
    def hvac_modes(self) -> list[HVACMode]:
        """Off, plus the mode the in-scope hardware can actually do."""
        return [HVACMode.OFF, self._on_mode]

    @property
    def native_temperature_unit(self) -> str:
        """All band and sensor math is in Celsius."""
        return UnitOfTemperature.CELSIUS

    @property
    def native_target_temperature(self) -> float | None:
        """Single setpoint for heat-only or cool-only hardware (else ``None``)."""
        if self._dual:
            return None
        heat, cool = self._display_band_edges()
        return cool if self._can_cool else heat

    @property
    def native_target_temperature_low(self) -> float | None:
        """Heating edge (low handle) on a dual heat/cool entity."""
        return self._display_band_edges()[0] if self._dual else None

    @property
    def native_target_temperature_high(self) -> float | None:
        """Cooling edge (high handle) on a dual heat/cool entity."""
        return self._display_band_edges()[1] if self._dual else None

    # --- AC fan/swing discovery & forwarding ---------------------------------

    def _ac_states(self) -> list[State]:
        states = (self.hass.states.get(eid) for eid in self._ac_ids())
        return [state for state in states if state is not None]

    def _common_modes(self, attribute: str) -> list[str] | None:
        """Modes supported by every in-scope AC that advertises them."""
        lists = [
            modes
            for state in self._ac_states()
            if (modes := state.attributes.get(attribute))
        ]
        if not lists:
            return None
        common = set(lists[0]).intersection(*(set(modes) for modes in lists[1:]))
        return [mode for mode in lists[0] if mode in common] or None

    def _shared_features(self, *, has_presets: bool) -> ClimateEntityFeature:
        """Build supported features from hardware modes, presets, and AC extras."""
        features = _BASE_FEATURES | (
            ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
            if self._dual
            else ClimateEntityFeature.TARGET_TEMPERATURE
        )
        if has_presets:
            features |= ClimateEntityFeature.PRESET_MODE
        if self._common_modes("fan_modes"):
            features |= ClimateEntityFeature.FAN_MODE
        if self._common_modes("swing_modes"):
            features |= ClimateEntityFeature.SWING_MODE
        return features

    @property
    def fan_modes(self) -> list[str] | None:
        """Fan modes common to the in-scope ACs."""
        return self._common_modes("fan_modes")

    @property
    def swing_modes(self) -> list[str] | None:
        """Swing modes common to the in-scope ACs."""
        return self._common_modes("swing_modes")

    def _reported_mode(self, attribute: str) -> str | None:
        """Mode of the first in-scope AC that reports one."""
        modes = (state.attributes.get(attribute) for state in self._ac_states())
        return next((mode for mode in modes if mode is not None), None)

    @property
    def fan_mode(self) -> str | None:
        """Fan mode just set, until the next update shows the AC's own."""
        return self._attr_fan_mode or self._reported_mode("fan_mode")

    @property
    def swing_mode(self) -> str | None:
        """Swing mode just set, until the next update shows the AC's own."""
        return self._attr_swing_mode or self._reported_mode("swing_mode")

    @callback
    def _handle_coordinator_update(self) -> None:
        """Drop the set fan/swing mode once an AC reports its own.

        The master, a room, and the AC's remote can all change the same AC.
        """
        if self._reported_mode("fan_mode") is not None:
            self._attr_fan_mode = None
        if self._reported_mode("swing_mode") is not None:
            self._attr_swing_mode = None
        super()._handle_coordinator_update()

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Forward a fan mode to every in-scope AC that supports it."""
        await self._forward_to_acs(
            SERVICE_SET_FAN_MODE, ATTR_FAN_MODE, fan_mode, "fan_modes"
        )
        self._attr_fan_mode = fan_mode
        self.async_write_ha_state()

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        """Forward a swing mode to every in-scope AC that supports it."""
        await self._forward_to_acs(
            SERVICE_SET_SWING_MODE, ATTR_SWING_MODE, swing_mode, "swing_modes"
        )
        self._attr_swing_mode = swing_mode
        self.async_write_ha_state()

    async def _forward_to_acs(
        self, service: str, key: str, value: str, modes_attr: str
    ) -> None:
        for state in self._ac_states():
            if value in (state.attributes.get(modes_attr) or []):
                await self.hass.services.async_call(
                    CLIMATE_DOMAIN,
                    service,
                    {ATTR_ENTITY_ID: state.entity_id, key: value},
                    blocking=True,
                    context=self._context,
                )

    # --- Shared boost mechanics ----------------------------------------------

    def _fire_boost_event(
        self,
        event_type: str,
        data: dict[str, Any],
        *,
        context: Context | None = None,
    ) -> None:
        self.hass.bus.async_fire(
            EVENT_CLIMATE_ORCHESTRATOR,
            {"type": event_type, **self._boost_event_scope(), **data},
            context=context,
        )

    def _boost_direction(self) -> str:
        """Pick heat vs. cool boost direction from hardware and band midpoint."""
        if self._on_mode is HVACMode.COOL:
            return "cool"
        if self._on_mode is HVACMode.HEAT:
            return "heat"
        heat, cool = self._boost_reference_edges()
        temp = self.native_current_temperature
        if temp is not None and temp > (heat + cool) / 2.0:
            return "cool"
        return "heat"

    def _arm_boost_timer(self) -> datetime:
        """Arm (or restart) the boost timer from ``boost_duration``."""
        duration = 60.0 * clamped_number_value(
            self.hass, self.coordinator.entry.entry_id, "boost_duration"
        )
        until = dt_util.utcnow() + timedelta(seconds=duration)
        self._boost_until = until
        self._schedule_boost_end(duration)
        return until

    def _schedule_boost_end(self, delay_seconds: float) -> None:
        self._cancel_boost_timer()
        self._boost_unsub = async_call_later(
            self.hass, delay_seconds, self._async_boost_timeout
        )

    def _cancel_boost_timer(self) -> None:
        if self._boost_unsub is not None:
            self._boost_unsub()
            self._boost_unsub = None

    async def _async_boost_timeout(self, _now: datetime) -> None:
        """Timer callback: the boost ran its course, revert."""
        self._boost_unsub = None
        self._end_boost()
        self._context = None
        self._context_set = None
        await self._apply_and_control()

    async def async_will_remove_from_hass(self) -> None:
        """Stop any pending boost timer on unload/reload."""
        self._cancel_boost_timer()
        await super().async_will_remove_from_hass()

    def _requested_mode(self, kwargs: dict[str, Any]) -> HVACMode | None:
        """Mode sent together with a target; Home Assistant does not check it."""
        mode: HVACMode | None = kwargs.get(ATTR_HVAC_MODE)
        if mode is not None:
            self._valid_mode_or_raise("hvac", mode, self.hvac_modes)
        return mode

    # --- Standard power & maintenance services -------------------------------

    async def async_turn_on(self) -> None:
        """Turn the climate entity on into the mode its hardware supports."""
        await self.async_set_hvac_mode(self._on_mode)

    async def async_turn_off(self) -> None:
        """Turn the climate entity off."""
        await self.async_set_hvac_mode(HVACMode.OFF)

    async def async_reset_mpc_learning(self, trvs: list[str] | None = None) -> None:
        """Service: forget the learned MPC model for in-scope (or named) TRVs."""
        targets = trvs or self._trv_ids()
        await self.coordinator.async_reset_mpc(targets, context=self._context)

    async def async_run_valve_maintenance(self, trvs: list[str] | None = None) -> None:
        """Service: exercise in-scope (or named) TRV valves."""
        targets = trvs or self._trv_ids()
        if not await self.coordinator.maintenance.async_run(
            targets, context=self._context
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="no_maintenance_valves",
            )


class SmartClimateClimateEntity(_OrchestratedClimateEntity):
    """The whole-home master climate control surface."""

    def __init__(self, coordinator: SmartClimateCoordinator) -> None:
        """Initialise the whole-home climate entity."""
        super().__init__(coordinator)
        self._attr_unique_id = coordinator.entry.entry_id
        self._attr_hvac_mode = HVACMode.OFF
        # Fixed for the entity's lifetime (options changes reload the entry).
        self._attr_preset_modes = [*coordinator.enabled_presets, PRESET_MANUAL]
        self._attr_preset_mode = (
            DEFAULT_PRESET
            if DEFAULT_PRESET in self._attr_preset_modes
            else PRESET_MANUAL
        )
        low, high = DEFAULT_PRESETS[DEFAULT_PRESET]
        self._manual_low = low
        self._manual_high = high
        self._boost_previous: str | None = None
        self._unsub_master: CALLBACK_TYPE | None = None

    def _trv_ids(self) -> list[str]:
        return self.coordinator.trv_ids

    def _ac_ids(self) -> list[str]:
        return self.coordinator.ac_ids

    @property
    def hvac_mode(self) -> HVACMode:
        """Report OFF, or the current hardware-valid on-mode."""
        if self._attr_hvac_mode == HVACMode.OFF:
            return HVACMode.OFF
        return self._on_mode

    @property
    def supported_features(self) -> ClimateEntityFeature:
        """Master features: setpoints, presets, power, and common AC fan/swing."""
        return self._shared_features(has_presets=True)

    @property
    def extra_restore_state_data(self) -> RestoredExtraData:
        """Store what the user set apart from the state attributes.

        The displayed targets contain the boost and the adaptive shift, and an
        unavailable entity has no mode and no attributes.
        """
        return RestoredExtraData(
            {
                "is_on": self._attr_hvac_mode != HVACMode.OFF,
                "preset_mode": self._attr_preset_mode,
                "manual_low": self._manual_low,
                "manual_high": self._manual_high,
                "boost_previous": self._boost_previous,
                "boost_until": self._boost_until and self._boost_until.isoformat(),
                "boost_direction": self._boost_demand,
            }
        )

    async def async_added_to_hass(self) -> None:
        """Restore the mode, preset, and manual band across restarts."""
        await super().async_added_to_hass()
        self._unsub_master = self.coordinator.areas.register_master_reader(
            self._master_state_snapshot
        )
        if (extra := await self.async_get_last_extra_data()) is not None:
            last = extra.as_dict()
        elif (state := await self.async_get_last_state()) is not None:
            last = self._restore_data_from_state(state)
        else:
            return
        if last.get("is_on") is True:
            self._attr_hvac_mode = self._on_mode
        preset = last.get("preset_mode")
        enabled = self._attr_preset_modes or []
        if preset == PRESET_BOOST and preset not in enabled:
            preset = last.get("boost_previous")
        if preset in enabled:
            self._attr_preset_mode = preset
        if (low := as_float(last.get("manual_low"))) is not None:
            self._manual_low = low
        if (high := as_float(last.get("manual_high"))) is not None:
            self._manual_high = high
        if self._attr_preset_mode == PRESET_BOOST:
            self._restore_boost(last)

    async def async_will_remove_from_hass(self) -> None:
        """Unregister the live master reader on unload/reload."""
        if self._unsub_master is not None:
            self._unsub_master()
            self._unsub_master = None
        await super().async_will_remove_from_hass()

    @callback
    def _master_state_snapshot(self) -> MasterState:
        """Return the live mode, preset, and bands for the coordinator."""
        preset = self._attr_preset_mode or DEFAULT_PRESET
        return MasterState(
            hvac_mode=self.hvac_mode.value,
            base_band=Band(*self._base_band_edges()),
            unboosted_band=Band(*self._unboosted_band_edges()),
            preset=preset,
            boost_direction=self._boost_demand if preset == PRESET_BOOST else None,
        )

    def _restore_data_from_state(self, state: State) -> dict[str, Any]:
        """Build the restore data for a state from release 0.36 or older."""
        attrs = state.attributes
        unit = self.hass.config.units.temperature_unit
        low, high = (
            band_edge(state, edge, unit)
            for edge in (ATTR_TARGET_TEMP_LOW, ATTR_TARGET_TEMP_HIGH)
        )
        if (single := as_float(attrs.get(ATTR_TEMPERATURE))) is not None:
            single = to_celsius(single, unit)
            # The base edge that no device can act on is only a far limit.
            if self._can_cool and not self._can_heat:
                low, high = None, high or single
            else:
                low, high = low or single, None
        return {
            "is_on": state.state in self.hvac_modes and state.state != HVACMode.OFF,
            "preset_mode": attrs.get("preset_mode"),
            "manual_low": low,
            "manual_high": high,
            "boost_previous": attrs.get("boost_previous_preset"),
            "boost_until": attrs.get("boost_until"),
            "boost_direction": attrs.get("boost_direction"),
        }

    def _restore_boost(self, last: dict[str, Any]) -> None:
        """Re-arm (or finish) a boost that was running before the restart."""
        previous = last.get("boost_previous")
        if previous in (self._attr_preset_modes or []):
            self._boost_previous = previous
        if last.get("boost_direction") == "cool":
            self._boost_demand = "cool"
        until, remaining = _remaining_boost_seconds(last.get("boost_until"))
        if remaining > 0.0 and until is not None:
            self._boost_until = until
            self._schedule_boost_end(remaining)
        else:
            self._end_boost()

    def _set_single_manual(self, temp: float) -> None:
        if self._can_cool and not self._can_heat:
            self._manual_high = temp
        else:
            self._manual_low = temp

    def _band_for(self, preset: str) -> tuple[float, float]:
        band = preset_band(self.hass, self.coordinator.entry.entry_id, preset)
        return band if band is not None else (self._manual_low, self._manual_high)

    def _boost_reference_edges(self) -> tuple[float, float]:
        return self._band_for(self._attr_preset_mode or DEFAULT_PRESET)

    def _boosted_band(self) -> tuple[float, float]:
        heat, cool = self._band_for(self._boost_previous or DEFAULT_PRESET)
        offset = clamped_number_value(
            self.hass, self.coordinator.entry.entry_id, "boost_offset"
        )
        return push_band_edge(
            heat,
            cool,
            direction=self._boost_demand,
            offset=offset,
            min_temp=MIN_TEMP,
            max_temp=MAX_TEMP,
        )

    def _base_band_edges(self) -> tuple[float, float]:
        """User-set band: the preset's live edges or the manual pair."""
        preset = self._attr_preset_mode or DEFAULT_PRESET
        return self._hardware_edges(
            *(
                self._boosted_band()
                if preset == PRESET_BOOST
                else self._band_for(preset)
            )
        )

    def _hardware_edges(self, heat: float, cool: float) -> tuple[float, float]:
        """Move the edge that no device can act on out of the way."""
        if self._can_heat and not self._can_cool:
            return heat, MAX_TEMP
        if self._can_cool and not self._can_heat:
            return MIN_TEMP, cool
        return heat, cool

    def _unboosted_band_edges(self) -> tuple[float, float]:
        """User-set band without the active whole-home boost."""
        preset = (
            self._boost_previous
            if self._attr_preset_mode == PRESET_BOOST
            else self._attr_preset_mode
        )
        return self._hardware_edges(*self._band_for(preset or DEFAULT_PRESET))

    def _display_band_edges(self) -> tuple[float, float]:
        """Return base band with adaptive cooling relaxation when active."""
        heat, cool = self._base_band_edges()
        if self._attr_preset_mode == PRESET_BOOST and self._boost_demand == "cool":
            return heat, cool
        band = self.coordinator.areas.relaxed(Band(heat_edge=heat, cool_edge=cool))
        return band.heat_edge, band.cool_edge

    @property
    def available(self) -> bool:
        """Stay available while any device or temperature source remains."""
        if not super().available:
            return False
        data = self.coordinator.data
        return bool(data.available_devices) or data.home_avg_temperature is not None

    @property
    def native_current_temperature(self) -> float | None:
        """Home-wide feels-like (when comfort targeting is on) or dry-bulb temp."""
        data = self.coordinator.data
        temp = data.home_avg_temperature
        if temp is None:
            return None
        settings = self.coordinator.current_settings()
        if settings.comfort_index_targeting and data.home_avg_humidity is not None:
            return effective_temperature(
                temp,
                data.home_avg_humidity,
                use_comfort=True,
                influence=settings.comfort_humidity_influence,
            )
        return temp

    @property
    def current_humidity(self) -> float | None:
        """Home-wide average humidity."""
        return self.coordinator.data.home_avg_humidity

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Carry base band edges, raw dry-bulb temp, and active boost metadata."""
        base_low, base_high = self._base_band_edges()
        attrs: dict[str, Any] = {
            "base_target_temp_low": base_low,
            "base_target_temp_high": base_high,
        }
        dry_bulb = self.coordinator.data.home_avg_temperature
        if dry_bulb is not None:
            attrs["dry_bulb_temperature"] = dry_bulb
        if self._attr_preset_mode == PRESET_BOOST and self._boost_until is not None:
            attrs["boost_until"] = self._boost_until.isoformat()
            attrs["boost_previous_preset"] = self._boost_previous
            attrs["boost_direction"] = self._boost_demand
            # A room boost starts from this band (coordinator.areas.area_band).
            low, high = self._unboosted_band_edges()
            attrs["unboosted_target_temp_low"] = low
            attrs["unboosted_target_temp_high"] = high
        return attrs

    @property
    def hvac_action(self) -> HVACAction:
        """Aggregate action: heating/cooling if any device is doing so."""
        if self._attr_hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        demands = {d.demand for d in self.coordinator.last_decisions.values()}
        if Demand.HEAT in demands:
            return HVACAction.HEATING
        if Demand.COOL in demands:
            return HVACAction.COOLING
        return HVACAction.IDLE

    async def _apply_and_control(self) -> None:
        """Clear all manual overrides and run a control cycle."""
        self.coordinator.clear_manual_overrides("reasserted", context=self._context)
        self.async_write_ha_state()
        await self.coordinator.async_refresh_with_context(self._context)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set the manual setpoint(s) and switch to the manual preset."""
        hvac_mode = self._requested_mode(kwargs)
        if self._dual:
            low = kwargs.get(ATTR_TARGET_TEMP_LOW)
            high = kwargs.get(ATTR_TARGET_TEMP_HIGH)
            if low is None or high is None:
                return
            self._manual_low = float(low)
            self._manual_high = float(high)
        else:
            temp = kwargs.get(ATTR_TEMPERATURE)
            if temp is None:
                return
            self._set_single_manual(float(temp))
        self._cancel_boost_with_event(reverted_to=PRESET_MANUAL)
        self._attr_preset_mode = PRESET_MANUAL
        if hvac_mode is not None:
            self._attr_hvac_mode = hvac_mode
        await self._apply_and_control()

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set the whole-home HVAC mode."""
        self._attr_hvac_mode = hvac_mode
        await self._apply_and_control()

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Select a whole-home preset (or start/restart boost)."""
        if preset_mode == PRESET_BOOST:
            self._start_boost()
        else:
            self._cancel_boost_with_event(reverted_to=preset_mode)
            self._attr_preset_mode = preset_mode
        await self._apply_and_control()

    def _start_boost(self) -> None:
        if self._attr_preset_mode != PRESET_BOOST:
            self._boost_previous = self._attr_preset_mode
        self.coordinator.areas.rejoin_home_boost()
        self._start_boost_common()

    def _boost_previous_for_event(self) -> str | None:
        return self._boost_previous

    def _boost_fallback_preset(self) -> str:
        modes = self._attr_preset_modes or []
        fallback = self._boost_previous
        if fallback not in modes:
            return DEFAULT_PRESET if DEFAULT_PRESET in modes else PRESET_MANUAL
        return fallback

    def _clear_boost_state(self) -> None:
        super()._clear_boost_state()
        self._boost_previous = None


class SmartClimateAreaClimateEntity(_OrchestratedClimateEntity):
    """Offset-backed per-area climate projection under the whole-home master."""

    _attr_translation_key = "area_climate"

    def __init__(
        self,
        coordinator: SmartClimateCoordinator,
        area_id: str,
        area_name: str,
    ) -> None:
        """Initialise the per-area climate entity on its child device."""
        super().__init__(coordinator)
        self._area_id = area_id
        self._attr_unique_id = f"{coordinator.entry.entry_id}_area_climate_{area_id}"
        self._attr_device_info = area_device_info(
            coordinator.entry.entry_id,
            area_id,
            area_name,
            hub_device_id=coordinator.hub_device_id,
        )
        self.entity_id = area_entity_id(CLIMATE_DOMAIN, area_name)
        self._area_name = area_name
        self._room_enabled = True
        self._boost_enabled = PRESET_BOOST in coordinator.enabled_presets
        self._attr_preset_modes = (
            [PRESET_FOLLOW_MASTER, PRESET_BOOST] if self._boost_enabled else None
        )
        self._attr_preset_mode = PRESET_FOLLOW_MASTER if self._boost_enabled else None

    def _trv_ids(self) -> list[str]:
        return self.coordinator.areas.area_trv_ids(self._area_id)

    def _ac_ids(self) -> list[str]:
        return self.coordinator.areas.area_ac_ids(self._area_id)

    def _boost_event_scope(self) -> dict[str, Any]:
        return {"area_id": self._area_id}

    @property
    def hvac_mode(self) -> HVACMode:
        """Report OFF if the master is off or this room is muted."""
        if (
            not self._room_enabled
            or self.coordinator.areas.master_hvac_mode() == HVACMode.OFF
        ):
            return HVACMode.OFF
        return self._on_mode

    @property
    def supported_features(self) -> ClimateEntityFeature:
        """Room features: setpoints, power, optional boost, and area AC fan/swing."""
        return self._shared_features(has_presets=self._boost_enabled)

    @property
    def extra_restore_state_data(self) -> RestoredExtraData:
        """Store the mute and the boost apart from the state attributes.

        Home Assistant drops the attributes of an unavailable entity, and a room
        that lost its mute would heat again after a restart.
        """
        return RestoredExtraData(
            {
                "room_enabled": self._room_enabled,
                "boost_until": self._boost_until and self._boost_until.isoformat(),
                "boost_direction": self._boost_demand,
                "left_home_boost": self.coordinator.areas.has_left_home_boost(
                    self._area_id
                ),
            }
        )

    async def async_added_to_hass(self) -> None:
        """Restore room mute and any running room-local boost across restarts."""
        await super().async_added_to_hass()
        extra = await self.async_get_last_extra_data()
        if extra is None:
            return
        last = extra.as_dict()
        self._room_enabled = last.get("room_enabled") is not False
        self.coordinator.areas.set_area_enabled(
            self._area_id, enabled=self._room_enabled
        )
        self.coordinator.areas.set_left_home_boost(
            self._area_id, left=last.get("left_home_boost") is True
        )
        if self._boost_enabled and last.get("boost_until") is not None:
            self._restore_boost(last)

    def _restore_boost(self, last: dict[str, Any]) -> None:
        self._boost_demand = "cool" if last.get("boost_direction") == "cool" else "heat"
        until, remaining = _remaining_boost_seconds(last["boost_until"])
        if remaining > 0.0 and until is not None:
            self._attr_preset_mode = PRESET_BOOST
            self._boost_until = until
            self.coordinator.areas.set_area_boost(self._area_id, self._boost_demand)
            self._schedule_boost_end(remaining)
        else:
            self._end_boost()

    async def async_will_remove_from_hass(self) -> None:
        """Cancel any room boost timer and clear coordinator area state."""
        self.coordinator.areas.set_area_boost(self._area_id, None)
        self.coordinator.areas.set_area_enabled(self._area_id, enabled=True)
        self.coordinator.areas.set_left_home_boost(self._area_id, left=False)
        await super().async_will_remove_from_hass()

    def _offset(self) -> float:
        return area_band_offset(
            self.hass, self.coordinator.entry.entry_id, self._area_id
        )

    def _boost_reference_edges(self) -> tuple[float, float]:
        return self._display_band_edges()

    def _display_band_edges(self) -> tuple[float, float]:
        """Projected room edges: the band of this area + its offset."""
        band = self.coordinator.areas.area_band(self._area_id)
        # The engine does not apply the offset to the home average.
        if self._has_own_reading:
            band = band.shifted(self._offset())
        return (
            clamp(band.heat_edge, MIN_TEMP, MAX_TEMP),
            clamp(band.cool_edge, MIN_TEMP, MAX_TEMP),
        )

    @property
    def _has_own_reading(self) -> bool:
        return self._area_reading()[2] == "area"

    def _is_moved(self, new: float, shown: float) -> bool:
        """Whether a target differs from the one on the card.

        An untouched handle comes back rounded: 20.5 is 69 °F, and that is 20.56.
        """
        new_shown, old_shown = (
            display_temp(self.hass, value, UnitOfTemperature.CELSIUS, self.precision)
            for value in (new, shown)
        )
        return new_shown != old_shown

    def _area_reading(self) -> tuple[float | None, float | None, str]:
        """Return ``(dry_bulb, humidity, source)`` for this area."""
        data = self.coordinator.data
        for eid in self.coordinator.areas.area_device_ids(self._area_id):
            reading = data.readings.get(eid)
            if reading is not None and reading.area_temperature is not None:
                return reading.area_temperature, reading.area_humidity, "area"
        if data.home_avg_temperature is not None:
            return data.home_avg_temperature, data.home_avg_humidity, "home_fallback"
        return None, None, "none"

    @property
    def available(self) -> bool:
        """Available while any device in this area or temperature source exists."""
        if not super().available:
            return False
        data = self.coordinator.data
        area_devices = set(self.coordinator.areas.area_device_ids(self._area_id))
        if area_devices & data.available_devices:
            return True
        temp, _, _ = self._area_reading()
        return temp is not None

    @property
    def native_current_temperature(self) -> float | None:
        """Area effective (feels-like when comfort targeting is on) temperature."""
        temp, humidity, _ = self._area_reading()
        if temp is None:
            return None
        settings = self.coordinator.current_settings()
        if settings.comfort_index_targeting and humidity is not None:
            return effective_temperature(
                temp,
                humidity,
                use_comfort=True,
                influence=settings.comfort_humidity_influence,
            )
        return temp

    @property
    def current_humidity(self) -> float | None:
        """Area humidity (falling back to home average if unavailable)."""
        _, humidity, _ = self._area_reading()
        return humidity

    @property
    def hvac_action(self) -> HVACAction:
        """Aggregate action over this area's managed devices only."""
        area_devices = set(self.coordinator.areas.area_device_ids(self._area_id))
        decisions = [
            d
            for eid, d in self.coordinator.last_decisions.items()
            if eid in area_devices
        ]
        # Frost protection can heat even when the room is muted.
        if any(d.demand is Demand.HEAT for d in decisions):
            return HVACAction.HEATING
        if any(d.demand is Demand.COOL for d in decisions):
            return HVACAction.COOLING
        if any(d.dry_mode for d in decisions):
            return HVACAction.DRYING
        if self.hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        return HVACAction.IDLE

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose offset, master preset, mute flag, reason, and boost metadata."""
        dry_bulb, _, source = self._area_reading()
        attrs: dict[str, Any] = {
            "area_id": self._area_id,
            "band_offset": self._offset(),
            "master_preset": self.coordinator.areas.master_preset(),
            "room_enabled": self._room_enabled,
            "action_reason": self.coordinator.area_action_reason(self._area_id),
            "temperature_source": source,
        }
        if dry_bulb is not None:
            attrs["dry_bulb_temperature"] = dry_bulb
        if self._attr_preset_mode == PRESET_BOOST and self._boost_until is not None:
            attrs["boost_until"] = self._boost_until.isoformat()
            attrs["boost_direction"] = self._boost_demand
        return attrs

    async def _apply_and_control(self) -> None:
        """Clear overrides for this area's devices only and run one cycle."""
        self.coordinator.clear_area_overrides(
            self._area_id, "reasserted", context=self._context
        )
        self.async_write_ha_state()
        await self.coordinator.async_refresh_with_context(self._context)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Shift this area's persistent band offset from the edited target(s)."""
        if not self._has_own_reading:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="room_has_no_reading",
                translation_placeholders={"area": self._area_name},
            )
        hvac_mode = self._requested_mode(kwargs)
        reference = self.coordinator.areas.area_reference_band()
        disp_low, disp_high = self._display_band_edges()
        if self._dual:
            low = kwargs.get(ATTR_TARGET_TEMP_LOW)
            high = kwargs.get(ATTR_TARGET_TEMP_HIGH)
            if low is None or high is None:
                return
            new_offset = compute_area_offset(
                self._offset(),
                reference_low=reference.heat_edge,
                reference_high=reference.cool_edge,
                new_low=float(low),
                new_high=float(high),
                low_moved=self._is_moved(float(low), disp_low),
                high_moved=self._is_moved(float(high), disp_high),
                limit=AREA_BAND_OFFSET_LIMIT,
                step=TARGET_TEMP_STEP,
            )
        else:
            temp = kwargs.get(ATTR_TEMPERATURE)
            if temp is None:
                return
            new_offset = compute_area_offset(
                self._offset(),
                reference_low=reference.heat_edge,
                reference_high=reference.cool_edge,
                new_single=float(temp),
                cool_only=self._can_cool and not self._can_heat,
                limit=AREA_BAND_OFFSET_LIMIT,
                step=TARGET_TEMP_STEP,
            )
        if not self.coordinator.areas.set_area_offset(
            self._area_id, new_offset, context=self._context
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="band_offset_not_loaded",
                translation_placeholders={"area": self._area_name},
            )
        self._cancel_boost_with_event(reverted_to=PRESET_FOLLOW_MASTER)
        if self.coordinator.areas.master_preset() == PRESET_BOOST:
            self.coordinator.areas.set_left_home_boost(self._area_id, left=True)
        if hvac_mode is None:
            await self._apply_and_control()
        else:
            await self.async_set_hvac_mode(hvac_mode)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Mute this room (OFF) or resume following the master."""
        self._room_enabled = hvac_mode != HVACMode.OFF
        self.coordinator.areas.set_area_enabled(
            self._area_id, enabled=self._room_enabled
        )
        if not self._room_enabled:
            self._cancel_boost_with_event(reverted_to=PRESET_FOLLOW_MASTER)
        await self._apply_and_control()
        if not self._room_enabled:
            return
        # One call for the home and its rooms runs them in parallel. Let the
        # master write its new state before this check.
        await asyncio.sleep(0)
        if self.coordinator.areas.master_hvac_mode() == HVACMode.OFF:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="master_is_off",
            )

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Toggle room-local boost on or back to following the master."""
        if not self._boost_enabled:
            return
        if preset_mode == PRESET_BOOST:
            self._start_boost_common()
        else:
            self._cancel_boost_with_event(reverted_to=PRESET_FOLLOW_MASTER)
            self._attr_preset_mode = PRESET_FOLLOW_MASTER
        await self._apply_and_control()

    def _boost_fallback_preset(self) -> str | None:
        return PRESET_FOLLOW_MASTER if self._boost_enabled else None

    def _on_boost_direction_change(self, direction: str | None) -> None:
        self.coordinator.areas.set_area_boost(self._area_id, direction)


# HA before 2026.12 reads the unprefixed names. Newer HA deprecates them and stops
# reading them in 2027.11, so they must not exist there. Bind on each concrete
# subclass so subclass overrides (like ``native_current_temperature``) resolve.
if not hasattr(ClimateEntity, "native_target_temperature"):
    for _cls in (SmartClimateClimateEntity, SmartClimateAreaClimateEntity):
        for _name in (
            "temperature_unit",
            "current_temperature",
            "target_temperature",
            "target_temperature_low",
            "target_temperature_high",
        ):
            setattr(_cls, _name, getattr(_cls, f"native_{_name}"))

"""Tests for offset-backed per-area climate entities and child devices (ADR-0011)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.climate import (
    ATTR_FAN_MODE,
    ATTR_HVAC_ACTION,
    ATTR_HVAC_MODE,
    ATTR_PRESET_MODE,
    ATTR_SWING_MODE,
    ATTR_TARGET_TEMP_HIGH,
    ATTR_TARGET_TEMP_LOW,
    SERVICE_SET_FAN_MODE,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_PRESET_MODE,
    SERVICE_SET_SWING_MODE,
    SERVICE_SET_TEMPERATURE,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_TEMPERATURE,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_component import EntityComponent
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
    async_mock_service,
    mock_restore_cache_with_extra_data,
)

from custom_components.climate_orchestrator.const import (
    BOOST_OFFSET_DEFAULT,
    CONF_ACS,
    CONF_EXPOSE_AREA_CLIMATES,
    CONF_PRESETS,
    CONF_TRVS,
    DEFAULT_PRESETS,
    DEFAULT_TITLE,
    DOMAIN,
    EVENT_CLIMATE_ORCHESTRATOR,
    EVENT_TYPE_BOOST_ENDED,
    EVENT_TYPE_BOOST_STARTED,
    MAX_TEMP,
    MIN_TEMP,
    PRESET_BOOST,
    PRESET_FOLLOW_MASTER,
    SERVICE_RESET_MPC_LEARNING,
    SERVICE_RUN_VALVE_MAINTENANCE,
)
from custom_components.climate_orchestrator.control.mpc.controller import MpcController
from custom_components.climate_orchestrator.coordinator import SmartClimateCoordinator
from custom_components.climate_orchestrator.entity import area_device_identifier
from tests.conftest import (
    AC_ENTITY,
    AREA_HUMIDITY_SENSOR,
    AREA_TEMP_SENSOR,
    TRV_ENTITY,
)
from tests.ha.helpers import (
    AC_ATTRS,
    TRV_ATTRS,
    refresh,
    runtime,
    set_desired_preset,
    set_rmot,
    settle_command,
)

KITCHEN_TRV = "climate.trv_kitchen"
KITCHEN_TEMP_SENSOR = "sensor.kitchen_temperature"
BEDROOM_AC = "climate.ac_bedroom"
BEDROOM_TEMP_SENSOR = "sensor.bedroom_temperature"

_HOME_HEAT, _HOME_COOL = DEFAULT_PRESETS["home"]
_SLEEP_HEAT, _SLEEP_COOL = DEFAULT_PRESETS["sleep"]


def _device_for(
    dev_reg: dr.DeviceRegistry, entry_id: str, identifier: str
) -> dr.DeviceEntry | None:
    """Look up an entry's device by identifier (avoids deprecated helper)."""
    return next(
        (
            d
            for d in dr.async_entries_for_config_entry(dev_reg, entry_id)
            if (DOMAIN, identifier) in d.identifiers
        ),
        None,
    )


def _create_area(
    hass: HomeAssistant,
    name: str,
    temp_sensor: str | None = None,
    temp_value: str = "21.0",
) -> str:
    area_reg = ar.async_get(hass)
    area = area_reg.async_get_or_create(name)
    if temp_sensor is not None:
        hass.states.async_set(temp_sensor, temp_value, {"device_class": "temperature"})
        area_reg.async_update(area.id, temperature_entity_id=temp_sensor)
    return area.id


async def _setup_two_room_home(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    *,
    extra_options: dict[str, object] | None = None,
    entry_id: str = "sc_two_rooms",
) -> tuple[MockConfigEntry, str]:
    """Living Room (TRV + AC) + Kitchen (TRV only)."""
    kitchen_area = _create_area(hass, "Kitchen", KITCHEN_TEMP_SENSOR, "21.0")
    register_entity_in_area(TRV_ENTITY, living_area)
    register_entity_in_area(AC_ENTITY, living_area)
    register_entity_in_area(KITCHEN_TRV, kitchen_area)
    hass.states.async_set(TRV_ENTITY, "off", TRV_ATTRS)
    hass.states.async_set(AC_ENTITY, "off", AC_ATTRS)
    hass.states.async_set(KITCHEN_TRV, "off", TRV_ATTRS)

    entry = MockConfigEntry(
        domain=DOMAIN,
        title=DEFAULT_TITLE,
        data={CONF_TRVS: [TRV_ENTITY, KITCHEN_TRV], CONF_ACS: [AC_ENTITY]},
        options=extra_options or {},
        entry_id=entry_id,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry, kitchen_area


async def test_child_device_hierarchy_and_entity_placement(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
) -> None:
    """Area climates, offset numbers, and device diagnostics live on area devices."""
    entry, kitchen_area = await _setup_two_room_home(
        hass, living_area, register_entity_in_area
    )
    cid = entry.entry_id
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)

    hub = _device_for(dev_reg, cid, cid)
    living_dev = _device_for(dev_reg, cid, area_device_identifier(cid, living_area))
    kitchen_dev = _device_for(dev_reg, cid, area_device_identifier(cid, kitchen_area))
    assert hub is not None
    assert living_dev is not None
    assert kitchen_dev is not None
    assert living_dev.via_device_id == hub.id
    assert kitchen_dev.via_device_id == hub.id
    assert living_dev.area_id == living_area
    assert kitchen_dev.area_id == kitchen_area

    # Master stays on hub; room climates, offsets, and diagnostics live on areas.
    master_entry = ent_reg.async_get(entity_id_for("climate", cid))
    living_climate = ent_reg.async_get(
        entity_id_for("climate", f"{cid}_area_climate_{living_area}")
    )
    kitchen_climate = ent_reg.async_get(
        entity_id_for("climate", f"{cid}_area_climate_{kitchen_area}")
    )
    kitchen_offset = ent_reg.async_get(
        entity_id_for("number", f"{cid}_area_offset_{kitchen_area}")
    )
    kitchen_action = ent_reg.async_get(
        entity_id_for("sensor", f"{cid}_{KITCHEN_TRV}_device_action")
    )
    kitchen_mpc = ent_reg.async_get(
        entity_id_for("sensor", f"{cid}_{KITCHEN_TRV}_mpc_learning_status")
    )
    assert master_entry.device_id == hub.id
    assert living_climate.device_id == living_dev.id
    assert kitchen_climate.device_id == kitchen_dev.id
    assert kitchen_offset.device_id == kitchen_dev.id
    assert kitchen_action.device_id == kitchen_dev.id
    assert kitchen_mpc.device_id == kitchen_dev.id


async def test_per_room_hardware_capabilities(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
) -> None:
    """Each room advertises modes/setpoints matching only that room's hardware."""
    bedroom_area = _create_area(hass, "Bedroom", BEDROOM_TEMP_SENSOR, "22.0")
    kitchen_area = _create_area(hass, "Kitchen", KITCHEN_TEMP_SENSOR, "21.0")
    register_entity_in_area(TRV_ENTITY, living_area)
    register_entity_in_area(AC_ENTITY, living_area)
    register_entity_in_area(KITCHEN_TRV, kitchen_area)
    register_entity_in_area(BEDROOM_AC, bedroom_area)
    hass.states.async_set(TRV_ENTITY, "off", TRV_ATTRS)
    hass.states.async_set(AC_ENTITY, "off", AC_ATTRS)
    hass.states.async_set(KITCHEN_TRV, "off", TRV_ATTRS)
    hass.states.async_set(BEDROOM_AC, "off", AC_ATTRS)

    entry = MockConfigEntry(
        domain=DOMAIN,
        title=DEFAULT_TITLE,
        data={
            CONF_TRVS: [TRV_ENTITY, KITCHEN_TRV],
            CONF_ACS: [AC_ENTITY, BEDROOM_AC],
        },
        entry_id="sc_room_caps",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    cid = entry.entry_id

    living = hass.states.get(
        entity_id_for("climate", f"{cid}_area_climate_{living_area}")
    )
    kitchen = hass.states.get(
        entity_id_for("climate", f"{cid}_area_climate_{kitchen_area}")
    )
    bedroom = hass.states.get(
        entity_id_for("climate", f"{cid}_area_climate_{bedroom_area}")
    )

    assert living.attributes["hvac_modes"] == [HVACMode.OFF, HVACMode.HEAT_COOL]
    assert (
        living.attributes["supported_features"]
        & ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
    )
    assert kitchen.attributes["hvac_modes"] == [HVACMode.OFF, HVACMode.HEAT]
    assert kitchen.attributes["temperature"] == _HOME_HEAT
    assert bedroom.attributes["hvac_modes"] == [HVACMode.OFF, HVACMode.COOL]
    assert bedroom.attributes["temperature"] == _HOME_COOL

    # Enabling AC heating assist upgrades the AC-only room to HEAT_COOL.
    await hass.services.async_call(
        "switch",
        "turn_on",
        {ATTR_ENTITY_ID: entity_id_for("switch", f"{cid}_ac_heating_assist")},
        blocking=True,
    )
    await hass.async_block_till_done()
    bedroom = hass.states.get(
        entity_id_for("climate", f"{cid}_area_climate_{bedroom_area}")
    )
    assert bedroom.attributes["hvac_modes"] == [HVACMode.OFF, HVACMode.HEAT_COOL]


async def test_drag_single_room_updates_offset_and_follows_master_presets(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
) -> None:
    """Dragging a heat-only room updates its offset and follows master presets."""
    entry, kitchen_area = await _setup_two_room_home(
        hass, living_area, register_entity_in_area
    )
    cid = entry.entry_id
    master_id = entity_id_for("climate", cid)
    kitchen_id = entity_id_for("climate", f"{cid}_area_climate_{kitchen_area}")
    kitchen_offset_id = entity_id_for("number", f"{cid}_area_offset_{kitchen_area}")

    await set_desired_preset(hass, master_id, preset="home")
    assert hass.states.get(kitchen_id).attributes["temperature"] == _HOME_HEAT

    # Drag Kitchen from 20.5 -> 22.0 (+1.5 offset).
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: kitchen_id, ATTR_TEMPERATURE: 22.0},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert float(hass.states.get(kitchen_offset_id).state) == 1.5
    kitchen = hass.states.get(kitchen_id)
    assert kitchen.attributes["temperature"] == 22.0
    assert kitchen.attributes["band_offset"] == 1.5

    # Switching Master to Sleep shifts Kitchen automatically while keeping +1.5 offset.
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: master_id, ATTR_PRESET_MODE: "sleep"},
        blocking=True,
    )
    await hass.async_block_till_done()
    kitchen = hass.states.get(kitchen_id)
    assert kitchen.attributes["temperature"] == _SLEEP_HEAT + 1.5
    assert kitchen.attributes["master_preset"] == "sleep"

    # Adjusting the offset number directly reflects back onto the room climate entity.
    await hass.services.async_call(
        "number",
        "set_value",
        {ATTR_ENTITY_ID: kitchen_offset_id, "value": -1.0},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get(kitchen_id).attributes["temperature"] == _SLEEP_HEAT - 1.0


async def test_drag_dual_room_preserves_deadband_and_isolates_adaptive_shift(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """Dragging one dual handle shifts both edges; adaptive comfort does not leak."""
    cid = init_integration.entry_id
    master_id = entity_id_for("climate", cid)
    living_id = entity_id_for("climate", f"{cid}_area_climate_{living_area}")
    living_offset_id = entity_id_for("number", f"{cid}_area_offset_{living_area}")
    coordinator: SmartClimateCoordinator = init_integration.runtime_data

    await set_desired_preset(hass, master_id, preset="home")
    # Drag only the low handle up by +1.0 (HA sends both low & high).
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {
            ATTR_ENTITY_ID: living_id,
            ATTR_TARGET_TEMP_LOW: _HOME_HEAT + 1.0,
            ATTR_TARGET_TEMP_HIGH: _HOME_COOL,
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    assert float(hass.states.get(living_offset_id).state) == 1.0
    state = hass.states.get(living_id)
    assert state.attributes["target_temp_low"] == _HOME_HEAT + 1.0
    assert state.attributes["target_temp_high"] == _HOME_COOL + 1.0

    # Turn on adaptive cooling comfort with hot outdoor running mean.
    set_rmot(coordinator, 30.0)
    await hass.services.async_call(
        "switch",
        "turn_on",
        {ATTR_ENTITY_ID: entity_id_for("switch", f"{cid}_adaptive_cooling_comfort")},
        blocking=True,
    )
    await refresh(hass, init_integration)
    state = hass.states.get(living_id)
    displayed_high = state.attributes["target_temp_high"]
    assert displayed_high > _HOME_COOL + 1.0

    # Dragging the high handle down by 1.0 moves offset +1.0 -> 0.0 (no leak).
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {
            ATTR_ENTITY_ID: living_id,
            ATTR_TARGET_TEMP_LOW: state.attributes["target_temp_low"],
            ATTR_TARGET_TEMP_HIGH: displayed_high - 1.0,
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert float(hass.states.get(living_offset_id).state) == 0.0


async def test_room_mute_stops_only_that_room_and_keeps_frost_protection(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
) -> None:
    """Turning Kitchen OFF idles Kitchen only, while frost protection still heats it."""
    entry, kitchen_area = await _setup_two_room_home(
        hass, living_area, register_entity_in_area
    )
    cid = entry.entry_id
    master_id = entity_id_for("climate", cid)
    kitchen_id = entity_id_for("climate", f"{cid}_area_climate_{kitchen_area}")
    living_action = entity_id_for("sensor", f"{cid}_{TRV_ENTITY}_device_action")
    kitchen_action = entity_id_for("sensor", f"{cid}_{KITCHEN_TRV}_device_action")

    # Both rooms cold -> both heating.
    hass.states.async_set(AREA_TEMP_SENSOR, "17.0", {"device_class": "temperature"})
    hass.states.async_set(KITCHEN_TEMP_SENSOR, "17.0", {"device_class": "temperature"})
    await set_desired_preset(hass, master_id, preset="home")
    assert hass.states.get(living_action).state == "heating"
    assert hass.states.get(kitchen_action).state == "heating"

    # Mute Kitchen -> Kitchen stops, Living Room keeps heating.
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: kitchen_id},
        blocking=True,
    )
    await hass.async_block_till_done()
    kitchen_state = hass.states.get(kitchen_id)
    assert kitchen_state.state == HVACMode.OFF
    assert kitchen_state.attributes[ATTR_HVAC_ACTION] == HVACAction.OFF
    assert kitchen_state.attributes["room_enabled"] is False
    assert kitchen_state.attributes["action_reason"] == "room_off"
    assert hass.states.get(kitchen_action).state == "off"
    assert hass.states.get(living_action).state == "heating"

    # Freezing temp in muted Kitchen -> frost protection overrides mute.
    hass.states.async_set(KITCHEN_TEMP_SENSOR, "5.0", {"device_class": "temperature"})
    await refresh(hass, entry)
    kitchen_state = hass.states.get(kitchen_id)
    assert kitchen_state.state == HVACMode.OFF
    assert kitchen_state.attributes[ATTR_HVAC_ACTION] == HVACAction.HEATING
    assert kitchen_state.attributes["action_reason"] == "frost_protection"
    assert hass.states.get(kitchen_action).state == "heating"

    # Turning Kitchen back ON resumes normal heating.
    hass.states.async_set(KITCHEN_TEMP_SENSOR, "17.0", {"device_class": "temperature"})
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: kitchen_id},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get(kitchen_id).state == HVACMode.HEAT
    assert hass.states.get(kitchen_action).state == "heating"


async def test_turning_room_on_while_master_off_raises_validation_error(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """The room keeps the "on", and the error says why nothing happens."""
    cid = init_integration.entry_id
    living_id = entity_id_for("climate", f"{cid}_area_climate_{living_area}")
    assert hass.states.get(living_id).state == HVACMode.OFF
    await _call(hass, SERVICE_TURN_OFF, living_id)

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_HVAC_MODE,
            {ATTR_ENTITY_ID: living_id, ATTR_HVAC_MODE: HVACMode.HEAT_COOL},
            blocking=True,
        )
    assert exc_info.value.translation_key == "master_is_off"
    assert hass.states.get(living_id).attributes["room_enabled"] is True

    await set_desired_preset(hass, entity_id_for("climate", cid))
    assert hass.states.get(living_id).state == HVACMode.HEAT_COOL


async def test_room_mute_restores_across_restart_without_master_off_confusion(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
) -> None:
    """Restoring uses ``room_enabled`` so master-off does not falsely mute rooms."""
    kitchen_area = _create_area(hass, "Kitchen", KITCHEN_TEMP_SENSOR, "17.0")
    register_entity_in_area(TRV_ENTITY, living_area)
    register_entity_in_area(KITCHEN_TRV, kitchen_area)
    hass.states.async_set(TRV_ENTITY, "off", TRV_ATTRS)
    hass.states.async_set(KITCHEN_TRV, "off", TRV_ATTRS)

    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(
                    "climate.climate_orchestrator",
                    HVACMode.HEAT,
                    {"preset_mode": "home"},
                ),
                None,
            ),
            (
                State("climate.living_room_thermostat", HVACMode.OFF),
                {"room_enabled": True},  # was off only because master was off
            ),
            (
                State("climate.kitchen_thermostat", HVACMode.OFF),
                {"room_enabled": False},  # explicitly muted
            ),
        ],
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=DEFAULT_TITLE,
        data={CONF_TRVS: [TRV_ENTITY, KITCHEN_TRV]},
        entry_id="sc_restore_mute",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    cid = entry.entry_id
    living = hass.states.get(
        entity_id_for("climate", f"{cid}_area_climate_{living_area}")
    )
    kitchen = hass.states.get(
        entity_id_for("climate", f"{cid}_area_climate_{kitchen_area}")
    )
    assert living.state == HVACMode.HEAT
    assert living.attributes["room_enabled"] is True
    assert kitchen.state == HVACMode.OFF
    assert kitchen.attributes["room_enabled"] is False


async def test_room_local_boost_lifecycle_and_events(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Room boost pushes only that room's edge, fires events, and auto-reverts."""
    entry, kitchen_area = await _setup_two_room_home(
        hass, living_area, register_entity_in_area
    )
    cid = entry.entry_id
    master_id = entity_id_for("climate", cid)
    living_id = entity_id_for("climate", f"{cid}_area_climate_{living_area}")
    kitchen_id = entity_id_for("climate", f"{cid}_area_climate_{kitchen_area}")
    living_action = entity_id_for("sensor", f"{cid}_{TRV_ENTITY}_device_action")
    kitchen_action = entity_id_for("sensor", f"{cid}_{KITCHEN_TRV}_device_action")

    # Disable comfort transform so 21.0 sits cleanly inside Home (20.5..24.5).
    await hass.services.async_call(
        "switch",
        "turn_off",
        {ATTR_ENTITY_ID: entity_id_for("switch", f"{cid}_comfort_index_targeting")},
        blocking=True,
    )
    await set_desired_preset(hass, master_id, preset="home")
    assert hass.states.get(living_action).state == "idle"
    assert hass.states.get(kitchen_action).state == "idle"

    events = async_capture_events(hass, EVENT_CLIMATE_ORCHESTRATOR)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: kitchen_id, ATTR_PRESET_MODE: PRESET_BOOST},
        blocking=True,
    )
    await hass.async_block_till_done()

    kitchen = hass.states.get(kitchen_id)
    assert kitchen.attributes[ATTR_PRESET_MODE] == PRESET_BOOST
    assert kitchen.attributes["temperature"] == _HOME_HEAT + BOOST_OFFSET_DEFAULT
    assert kitchen.attributes["boost_direction"] == "heat"
    assert hass.states.get(kitchen_action).state == "heating"
    assert hass.states.get(living_action).state == "idle"
    assert (
        hass.states.get(living_id).attributes[ATTR_PRESET_MODE] == PRESET_FOLLOW_MASTER
    )

    started = [e for e in events if e.data["type"] == EVENT_TYPE_BOOST_STARTED]
    assert len(started) == 1
    assert started[0].data["area_id"] == kitchen_area

    # Boost expires after 30 min.
    freezer.tick(timedelta(minutes=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert (
        hass.states.get(kitchen_id).attributes[ATTR_PRESET_MODE] == PRESET_FOLLOW_MASTER
    )
    assert hass.states.get(kitchen_id).attributes["temperature"] == _HOME_HEAT
    ended = [e for e in events if e.data["type"] == EVENT_TYPE_BOOST_ENDED]
    assert len(ended) == 1
    assert ended[0].data["area_id"] == kitchen_area
    assert ended[0].data["reason"] == "expired"


async def test_room_cool_boost_and_cancellation(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """Hot dual room boosts cooling (ignoring adaptive shift) and cancels cleanly."""
    cid = init_integration.entry_id
    master_id = entity_id_for("climate", cid)
    living_id = entity_id_for("climate", f"{cid}_area_climate_{living_area}")
    coordinator: SmartClimateCoordinator = init_integration.runtime_data

    hass.states.async_set(AREA_TEMP_SENSOR, "27.0", {"device_class": "temperature"})
    set_rmot(coordinator, 30.0)
    await hass.services.async_call(
        "switch",
        "turn_on",
        {ATTR_ENTITY_ID: entity_id_for("switch", f"{cid}_adaptive_cooling_comfort")},
        blocking=True,
    )
    await set_desired_preset(hass, master_id, preset="home")

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: living_id, ATTR_PRESET_MODE: PRESET_BOOST},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get(living_id)
    assert state.attributes["boost_direction"] == "cool"
    # Pushed from base cool edge (24.5 - 2.0 = 22.5), not adaptive-relaxed edge.
    assert state.attributes["target_temp_high"] == _HOME_COOL - BOOST_OFFSET_DEFAULT

    # Selecting follow_master cancels boost.
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: living_id, ATTR_PRESET_MODE: PRESET_FOLLOW_MASTER},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert (
        hass.states.get(living_id).attributes[ATTR_PRESET_MODE] == PRESET_FOLLOW_MASTER
    )
    assert "boost_until" not in hass.states.get(living_id).attributes


async def test_room_boost_restore_active_and_expired(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
) -> None:
    """Active room boosts survive restart; expired ones revert cleanly."""
    kitchen_area = _create_area(hass, "Kitchen", KITCHEN_TEMP_SENSOR, "20.0")
    register_entity_in_area(TRV_ENTITY, living_area)
    register_entity_in_area(AC_ENTITY, living_area)
    register_entity_in_area(KITCHEN_TRV, kitchen_area)
    hass.states.async_set(TRV_ENTITY, "off", TRV_ATTRS)
    hass.states.async_set(AC_ENTITY, "off", AC_ATTRS)
    hass.states.async_set(KITCHEN_TRV, "off", TRV_ATTRS)

    active_until = dt_util.utcnow() + timedelta(minutes=10)
    expired_until = dt_util.utcnow() - timedelta(minutes=5)
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("climate.living_room_thermostat", HVACMode.HEAT_COOL),
                {
                    "room_enabled": True,
                    "boost_direction": "cool",
                    "boost_until": active_until.isoformat(),
                },
            ),
            (
                State("climate.kitchen_thermostat", HVACMode.HEAT),
                {
                    "room_enabled": True,
                    "boost_direction": "heat",
                    "boost_until": expired_until.isoformat(),
                },
            ),
        ],
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=DEFAULT_TITLE,
        data={CONF_TRVS: [TRV_ENTITY, KITCHEN_TRV], CONF_ACS: [AC_ENTITY]},
        entry_id="sc_room_boost_restore",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    cid = entry.entry_id

    living = hass.states.get(
        entity_id_for("climate", f"{cid}_area_climate_{living_area}")
    )
    kitchen = hass.states.get(
        entity_id_for("climate", f"{cid}_area_climate_{kitchen_area}")
    )
    assert living.attributes[ATTR_PRESET_MODE] == PRESET_BOOST
    assert living.attributes["boost_direction"] == "cool"
    assert kitchen.attributes[ATTR_PRESET_MODE] == PRESET_FOLLOW_MASTER


async def test_room_omits_preset_feature_when_boost_deselected(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
) -> None:
    """When boost is excluded in options, room climate omits PRESET_MODE."""
    entry, kitchen_area = await _setup_two_room_home(
        hass,
        living_area,
        register_entity_in_area,
        extra_options={CONF_PRESETS: ["home", "sleep"]},
        entry_id="sc_no_room_boost",
    )
    kitchen = hass.states.get(
        entity_id_for("climate", f"{entry.entry_id}_area_climate_{kitchen_area}")
    )
    assert not (
        kitchen.attributes["supported_features"] & ClimateEntityFeature.PRESET_MODE
    )
    assert kitchen.attributes.get("preset_modes") is None


async def test_room_interaction_clears_overrides_only_for_that_room(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
) -> None:
    """Adjusting Kitchen clears Kitchen's override without touching Living Room's."""
    entry, kitchen_area = await _setup_two_room_home(
        hass, living_area, register_entity_in_area
    )
    cid = entry.entry_id
    master_id = entity_id_for("climate", cid)
    kitchen_id = entity_id_for("climate", f"{cid}_area_climate_{kitchen_area}")
    coordinator: SmartClimateCoordinator = entry.runtime_data

    hass.states.async_set(AREA_TEMP_SENSOR, "17.0", {"device_class": "temperature"})
    hass.states.async_set(KITCHEN_TEMP_SENSOR, "17.0", {"device_class": "temperature"})
    hass.states.async_set(TRV_ENTITY, "heat", {**TRV_ATTRS, "temperature": 21.0})
    hass.states.async_set(KITCHEN_TRV, "heat", {**TRV_ATTRS, "temperature": 21.0})
    await set_desired_preset(hass, master_id, preset="home")
    await refresh(hass, entry)

    # Simulate manual takeovers on both TRVs.
    settle_command(coordinator, TRV_ENTITY)
    settle_command(coordinator, KITCHEN_TRV)
    hass.states.async_set(TRV_ENTITY, "off", TRV_ATTRS)
    hass.states.async_set(KITCHEN_TRV, "off", TRV_ATTRS)
    await hass.async_block_till_done()
    assert runtime(coordinator, TRV_ENTITY).override_until is not None
    assert runtime(coordinator, KITCHEN_TRV).override_until is not None

    # Touching Kitchen clears only Kitchen's override.
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: kitchen_id, ATTR_TEMPERATURE: 21.5},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert runtime(coordinator, KITCHEN_TRV).override_until is None
    assert runtime(coordinator, TRV_ENTITY).override_until is not None


async def test_room_fan_swing_and_services_are_area_scoped(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
) -> None:
    """Fan/swing and maintenance services on a room entity target only that area."""
    bedroom_area = _create_area(hass, "Bedroom", BEDROOM_TEMP_SENSOR, "22.0")
    kitchen_area = _create_area(hass, "Kitchen", KITCHEN_TEMP_SENSOR, "21.0")
    register_entity_in_area(TRV_ENTITY, living_area)
    register_entity_in_area(AC_ENTITY, living_area)
    register_entity_in_area(KITCHEN_TRV, kitchen_area)
    register_entity_in_area(BEDROOM_AC, bedroom_area)
    ac_with_modes = {
        **AC_ATTRS,
        "fan_modes": ["auto", "low", "high"],
        "fan_mode": "auto",
        "swing_modes": ["off", "vertical"],
        "swing_mode": "off",
    }
    hass.states.async_set(TRV_ENTITY, "off", TRV_ATTRS)
    hass.states.async_set(KITCHEN_TRV, "off", TRV_ATTRS)
    hass.states.async_set(AC_ENTITY, "off", ac_with_modes)
    hass.states.async_set(BEDROOM_AC, "off", ac_with_modes)

    entry = MockConfigEntry(
        domain=DOMAIN,
        title=DEFAULT_TITLE,
        data={
            CONF_TRVS: [TRV_ENTITY, KITCHEN_TRV],
            CONF_ACS: [AC_ENTITY, BEDROOM_AC],
        },
        entry_id="sc_area_scoped",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    cid = entry.entry_id
    coordinator: SmartClimateCoordinator = entry.runtime_data

    living_id = entity_id_for("climate", f"{cid}_area_climate_{living_area}")
    kitchen_id = entity_id_for("climate", f"{cid}_area_climate_{kitchen_area}")

    # Fan & swing on Living Room forward only to Living Room's AC.
    fan_calls = async_mock_service(hass, CLIMATE_DOMAIN, SERVICE_SET_FAN_MODE)
    swing_calls = async_mock_service(hass, CLIMATE_DOMAIN, SERVICE_SET_SWING_MODE)
    component: EntityComponent = hass.data[CLIMATE_DOMAIN]
    living_entity = component.get_entity(living_id)
    assert living_entity is not None
    await living_entity.async_set_fan_mode("low")
    await living_entity.async_set_swing_mode("vertical")
    assert [c.data[ATTR_ENTITY_ID] for c in fan_calls] == [AC_ENTITY]
    assert [c.data[ATTR_ENTITY_ID] for c in swing_calls] == [AC_ENTITY]
    assert hass.states.get(living_id).attributes[ATTR_FAN_MODE] == "low"
    assert hass.states.get(living_id).attributes[ATTR_SWING_MODE] == "vertical"

    # reset_mpc_learning on Kitchen resets only Kitchen's TRV.
    runtime(coordinator, TRV_ENTITY).mpc = MpcController()
    runtime(coordinator, KITCHEN_TRV).mpc = MpcController()
    await hass.services.async_call(
        DOMAIN,
        SERVICE_RESET_MPC_LEARNING,
        {ATTR_ENTITY_ID: kitchen_id},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert runtime(coordinator, KITCHEN_TRV).mpc is None
    assert runtime(coordinator, TRV_ENTITY).mpc is not None

    # run_valve_maintenance without valve numbers raises ServiceValidationError.
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_RUN_VALVE_MAINTENANCE,
            {ATTR_ENTITY_ID: kitchen_id},
            blocking=True,
        )


async def test_room_drying_action_and_home_fallback_availability(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
) -> None:
    """Room reports DRYING on dew-point guard and falls back without an area sensor."""
    kitchen_area = _create_area(hass, "Kitchen", temp_sensor=None)  # no sensor
    register_entity_in_area(TRV_ENTITY, living_area)
    register_entity_in_area(AC_ENTITY, living_area)
    register_entity_in_area(KITCHEN_TRV, kitchen_area)
    hass.states.async_set(TRV_ENTITY, "off", TRV_ATTRS)
    hass.states.async_set(AC_ENTITY, "off", AC_ATTRS)
    hass.states.async_set(KITCHEN_TRV, "off", TRV_ATTRS)

    entry = MockConfigEntry(
        domain=DOMAIN,
        title=DEFAULT_TITLE,
        data={CONF_TRVS: [TRV_ENTITY, KITCHEN_TRV], CONF_ACS: [AC_ENTITY]},
        entry_id="sc_fallback_dry",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    cid = entry.entry_id

    # Kitchen has no area sensor -> falls back to home average.
    kitchen_id = entity_id_for("climate", f"{cid}_area_climate_{kitchen_area}")
    assert (
        hass.states.get(kitchen_id).attributes["temperature_source"] == "home_fallback"
    )

    # Muggy Living Room inside comfort band triggers AC dry mode -> HVACAction.DRYING.
    hass.states.async_set(AREA_TEMP_SENSOR, "22.0", {"device_class": "temperature"})
    hass.states.async_set(AREA_HUMIDITY_SENSOR, "85", {"device_class": "humidity"})
    await hass.services.async_call(
        "switch",
        "turn_off",
        {ATTR_ENTITY_ID: entity_id_for("switch", f"{cid}_comfort_index_targeting")},
        blocking=True,
    )
    await set_desired_preset(hass, entity_id_for("climate", cid), preset="home")
    living_id = entity_id_for("climate", f"{cid}_area_climate_{living_area}")
    assert hass.states.get(living_id).attributes[ATTR_HVAC_ACTION] == HVACAction.DRYING

    # Dropping all devices and sensors takes the room unavailable.
    for eid in (
        TRV_ENTITY,
        AC_ENTITY,
        KITCHEN_TRV,
        AREA_TEMP_SENSOR,
        AREA_HUMIDITY_SENSOR,
    ):
        hass.states.async_set(eid, STATE_UNAVAILABLE)
    await refresh(hass, entry)
    assert hass.states.get(kitchen_id).state == STATE_UNAVAILABLE


async def test_opt_out_prunes_area_climates_and_child_devices_preserving_offsets(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
) -> None:
    """Disabling expose_area_climates prunes room devices and moves offsets to hub."""
    entry, kitchen_area = await _setup_two_room_home(
        hass, living_area, register_entity_in_area
    )
    cid = entry.entry_id
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    hub = _device_for(dev_reg, cid, cid)
    assert hub is not None

    # Turn off expose_area_climates via options flow -> reload.
    result = await hass.config_entries.options.async_init(cid)
    await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_TRVS: [TRV_ENTITY, KITCHEN_TRV],
            CONF_ACS: [AC_ENTITY],
            CONF_EXPOSE_AREA_CLIMATES: False,
        },
    )
    await hass.async_block_till_done()

    assert (
        ent_reg.async_get_entity_id(
            "climate", DOMAIN, f"{cid}_area_climate_{living_area}"
        )
        is None
    )
    assert (
        ent_reg.async_get_entity_id(
            "climate", DOMAIN, f"{cid}_area_climate_{kitchen_area}"
        )
        is None
    )
    assert _device_for(dev_reg, cid, area_device_identifier(cid, living_area)) is None
    assert _device_for(dev_reg, cid, area_device_identifier(cid, kitchen_area)) is None
    # Offset numbers and diagnostics survived and re-attached to the hub.
    kitchen_offset = ent_reg.async_get(
        entity_id_for("number", f"{cid}_area_offset_{kitchen_area}")
    )
    kitchen_action = ent_reg.async_get(
        entity_id_for("sensor", f"{cid}_{KITCHEN_TRV}_device_action")
    )
    assert kitchen_offset.device_id == hub.id
    assert kitchen_action.device_id == hub.id


async def test_removing_all_devices_in_area_prunes_area_entities_and_device(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
) -> None:
    """Removing Kitchen's TRV prunes its climate, offset number, and child device."""
    entry, kitchen_area = await _setup_two_room_home(
        hass, living_area, register_entity_in_area
    )
    cid = entry.entry_id
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)

    result = await hass.config_entries.options.async_init(cid)
    await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_TRVS: [TRV_ENTITY],
            CONF_ACS: [AC_ENTITY],
            CONF_EXPOSE_AREA_CLIMATES: True,
        },
    )
    await hass.async_block_till_done()

    assert (
        ent_reg.async_get_entity_id(
            "climate", DOMAIN, f"{cid}_area_climate_{kitchen_area}"
        )
        is None
    )
    assert (
        ent_reg.async_get_entity_id(
            "number", DOMAIN, f"{cid}_area_offset_{kitchen_area}"
        )
        is None
    )
    assert _device_for(dev_reg, cid, area_device_identifier(cid, kitchen_area)) is None
    # Living Room's child device and climate remain intact.
    assert (
        ent_reg.async_get_entity_id(
            "climate", DOMAIN, f"{cid}_area_climate_{living_area}"
        )
        is not None
    )


# --- Regressions found in review -------------------------------------------------

_TEMP = {"device_class": "temperature"}


async def _call(
    hass: HomeAssistant,
    service: str,
    entity_id: str | list[str],
    domain: str = CLIMATE_DOMAIN,
    **data: object,
) -> None:
    await hass.services.async_call(
        domain, service, {ATTR_ENTITY_ID: entity_id, **data}, blocking=True
    )
    await hass.async_block_till_done()


async def _setup_three_room_home(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    *,
    kitchen_sensor: str | None = KITCHEN_TEMP_SENSOR,
) -> tuple[MockConfigEntry, str, str]:
    """Living Room (TRV) + Kitchen (TRV) + Bedroom (AC only)."""
    kitchen = _create_area(hass, "Kitchen", kitchen_sensor)
    bedroom = _create_area(hass, "Bedroom", BEDROOM_TEMP_SENSOR)
    register_entity_in_area(TRV_ENTITY, living_area)
    register_entity_in_area(KITCHEN_TRV, kitchen)
    register_entity_in_area(BEDROOM_AC, bedroom)
    hass.states.async_set(TRV_ENTITY, "off", TRV_ATTRS)
    hass.states.async_set(KITCHEN_TRV, "off", TRV_ATTRS)
    hass.states.async_set(BEDROOM_AC, "off", AC_ATTRS)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=DEFAULT_TITLE,
        data={CONF_TRVS: [TRV_ENTITY, KITCHEN_TRV], CONF_ACS: [BEDROOM_AC]},
        entry_id="sc_three_rooms",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry, kitchen, bedroom


def _add_valve_number(hass: HomeAssistant, entry: MockConfigEntry, trv: str) -> str:
    """Give ``trv`` a device with a valve-opening number at 50 %."""
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("test", trv)}
    )
    ent_reg = er.async_get(hass)
    ent_reg.async_update_entity(trv, device_id=device.id)
    name = f"{trv.split('.')[1]}_valve_opening_degree"
    number = ent_reg.async_get_or_create(
        "number", "test", name, suggested_object_id=name, device_id=device.id
    ).entity_id
    hass.states.async_set(number, "50")
    return number


async def test_services_on_a_room_without_trvs_leave_other_rooms_alone(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
) -> None:
    """An empty TRV list is an AC-only room, not the whole home."""
    entry, _, bedroom = await _setup_three_room_home(
        hass, living_area, register_entity_in_area
    )
    coordinator: SmartClimateCoordinator = entry.runtime_data
    for trv in (TRV_ENTITY, KITCHEN_TRV):
        runtime(coordinator, trv).mpc = MpcController()
        _add_valve_number(hass, entry, trv)
    written = async_mock_service(hass, "number", "set_value")
    bedroom_id = entity_id_for("climate", f"{entry.entry_id}_area_climate_{bedroom}")

    await _call(hass, SERVICE_RESET_MPC_LEARNING, bedroom_id, DOMAIN)
    assert runtime(coordinator, TRV_ENTITY).mpc is not None
    assert runtime(coordinator, KITCHEN_TRV).mpc is not None

    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, SERVICE_RUN_VALVE_MAINTENANCE, bedroom_id, DOMAIN)
    assert err.value.translation_key == "no_maintenance_valves"
    assert written == []


async def test_maintenance_on_several_rooms_exercises_each_valve_once(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
) -> None:
    """Home Assistant makes one parallel call for each targeted room."""
    entry, kitchen = await _setup_two_room_home(
        hass, living_area, register_entity_in_area
    )
    cid = entry.entry_id
    numbers = [_add_valve_number(hass, entry, t) for t in (TRV_ENTITY, KITCHEN_TRV)]
    written = async_mock_service(hass, "number", "set_value")
    rooms = [
        entity_id_for("climate", f"{cid}_area_climate_{area}")
        for area in (living_area, kitchen)
    ]
    with patch(
        "custom_components.climate_orchestrator.maintenance.asyncio.sleep",
        new=AsyncMock(),
    ):
        # The master covers both rooms again, and must not add a second run.
        await _call(
            hass,
            SERVICE_RUN_VALVE_MAINTENANCE,
            [entity_id_for("climate", cid), *rooms],
            DOMAIN,
        )
        both = [(c.data[ATTR_ENTITY_ID], c.data["value"]) for c in written]
        written.clear()
        await _call(hass, SERVICE_RUN_VALVE_MAINTENANCE, rooms, DOMAIN)
    # Open, close, then the value from before the run.
    for number in numbers:
        assert [v for n, v in both if n == number] == [100.0, 0.0, 50.0]
        assert [
            c.data["value"] for c in written if c.data[ATTR_ENTITY_ID] == number
        ] == [100.0, 0.0, 50.0]


async def test_room_names_contain_the_area_and_ids_contain_it_once(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
) -> None:
    """HomeKit and notifications use the friendly name, which has no area."""
    entry, kitchen = await _setup_two_room_home(
        hass, living_area, register_entity_in_area
    )
    cid = entry.entry_id
    names = {
        hass.states.get(entity_id_for("climate", f"{cid}_area_climate_{area}")).name
        for area in (living_area, kitchen)
    }
    assert names == {"Living Room Thermostat", "Kitchen Thermostat"}
    assert [
        entity_id_for("climate", f"{cid}_area_climate_{kitchen}"),
        entity_id_for("number", f"{cid}_area_offset_{kitchen}"),
        entity_id_for("sensor", f"{cid}_{KITCHEN_TRV}_device_action"),
        entity_id_for("sensor", f"{cid}_{KITCHEN_TRV}_mpc_learning_status"),
    ] == [
        "climate.kitchen_thermostat",
        "number.kitchen_thermostat_band_offset",
        "sensor.kitchen_thermostat_trv_kitchen_action",
        "sensor.kitchen_thermostat_trv_kitchen_mpc_learning_status",
    ]


async def test_room_boost_stops_at_its_own_target(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
) -> None:
    """One boosted room cannot cool the home average to its boosted target."""
    entry, _, bedroom = await _setup_three_room_home(
        hass, living_area, register_entity_in_area
    )
    cid = entry.entry_id
    for sensor in (AREA_TEMP_SENSOR, KITCHEN_TEMP_SENSOR, BEDROOM_TEMP_SENSOR):
        hass.states.async_set(sensor, "24.0", _TEMP)
    await set_desired_preset(hass, entity_id_for("climate", cid))
    bedroom_id = entity_id_for("climate", f"{cid}_area_climate_{bedroom}")
    await _call(hass, SERVICE_SET_PRESET_MODE, bedroom_id, preset_mode=PRESET_BOOST)
    boosted = hass.states.get(bedroom_id).attributes
    assert boosted[ATTR_TEMPERATURE] == _HOME_COOL - BOOST_OFFSET_DEFAULT
    assert boosted[ATTR_HVAC_ACTION] == HVACAction.COOLING

    hass.states.async_set(BEDROOM_TEMP_SENSOR, "22.0", _TEMP)
    await refresh(hass, entry)
    assert hass.states.get(bedroom_id).attributes[ATTR_HVAC_ACTION] == HVACAction.IDLE


@pytest.mark.parametrize("previous", ["home", "manual"])
async def test_room_boost_does_not_add_to_a_home_boost(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
    previous: str,
) -> None:
    """Card and control both use one push, also from a manual band."""
    entry, kitchen = await _setup_two_room_home(
        hass, living_area, register_entity_in_area
    )
    cid = entry.entry_id
    for sensor in (AREA_TEMP_SENSOR, KITCHEN_TEMP_SENSOR):
        hass.states.async_set(sensor, "18.0", _TEMP)
    master_id = entity_id_for("climate", cid)
    await set_desired_preset(hass, master_id)
    heat = _HOME_HEAT
    if previous == "manual":
        heat = 19.0
        await _call(
            hass,
            SERVICE_SET_TEMPERATURE,
            master_id,
            target_temp_low=heat,
            target_temp_high=_HOME_COOL,
        )
    await _call(hass, SERVICE_SET_PRESET_MODE, master_id, preset_mode=PRESET_BOOST)
    kitchen_id = entity_id_for("climate", f"{cid}_area_climate_{kitchen}")
    boosted = heat + BOOST_OFFSET_DEFAULT
    assert hass.states.get(kitchen_id).attributes[ATTR_TEMPERATURE] == boosted

    setpoints = async_mock_service(hass, CLIMATE_DOMAIN, SERVICE_SET_TEMPERATURE)
    hass.states.async_set(KITCHEN_TRV, "heat", {**TRV_ATTRS, "temperature": 10.0})
    await _call(hass, SERVICE_SET_PRESET_MODE, kitchen_id, preset_mode=PRESET_BOOST)
    assert hass.states.get(kitchen_id).attributes[ATTR_TEMPERATURE] == boosted
    # The 0.3 tolerance on top is rounded to the TRV's 0.5 step.
    assert [
        c.data[ATTR_TEMPERATURE]
        for c in setpoints
        if KITCHEN_TRV in c.data[ATTR_ENTITY_ID]
    ][-1] == boosted + 0.5


async def test_room_heat_boost_replaces_a_home_cool_boost(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
) -> None:
    """Without this the room gets a band with no width, and heats and cools in turn."""
    entry, _ = await _setup_two_room_home(hass, living_area, register_entity_in_area)
    cid = entry.entry_id
    hass.states.async_set(AREA_TEMP_SENSOR, "18.0", _TEMP)
    hass.states.async_set(KITCHEN_TEMP_SENSOR, "30.0", _TEMP)
    master_id = entity_id_for("climate", cid)
    await set_desired_preset(hass, master_id)
    await _call(hass, SERVICE_SET_PRESET_MODE, master_id, preset_mode=PRESET_BOOST)
    assert hass.states.get(master_id).attributes["boost_direction"] == "cool"

    living_id = entity_id_for("climate", f"{cid}_area_climate_{living_area}")
    await _call(hass, SERVICE_SET_PRESET_MODE, living_id, preset_mode=PRESET_BOOST)
    living = hass.states.get(living_id).attributes
    assert living["boost_direction"] == "heat"
    assert living[ATTR_TARGET_TEMP_LOW] == _HOME_HEAT + BOOST_OFFSET_DEFAULT
    assert living[ATTR_TARGET_TEMP_HIGH] == _HOME_COOL


async def test_muted_room_does_not_drive_the_others(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
) -> None:
    """A hot room that is off must not start the AC of a room in its band."""
    entry, kitchen, bedroom = await _setup_three_room_home(
        hass, living_area, register_entity_in_area
    )
    cid = entry.entry_id
    # Exact thresholds: only the living room has a humidity sensor.
    await _call(
        hass,
        SERVICE_TURN_OFF,
        entity_id_for("switch", f"{cid}_comfort_index_targeting"),
        "switch",
    )
    await set_desired_preset(hass, entity_id_for("climate", cid))
    kitchen_id = entity_id_for("climate", f"{cid}_area_climate_{kitchen}")
    bedroom_id = entity_id_for("climate", f"{cid}_area_climate_{bedroom}")
    hass.states.async_set(KITCHEN_TEMP_SENSOR, "30.0", _TEMP)
    hass.states.async_set(BEDROOM_TEMP_SENSOR, "24.0", _TEMP)
    hass.states.async_set(AREA_TEMP_SENSOR, "24.0", _TEMP)
    await refresh(hass, entry)
    bedroom_state = hass.states.get(bedroom_id)
    assert bedroom_state.attributes[ATTR_HVAC_ACTION] == HVACAction.COOLING

    await _call(hass, SERVICE_TURN_OFF, kitchen_id)
    assert entry.runtime_data.data.home_avg_temperature == 24.0
    bedroom_state = hass.states.get(bedroom_id)
    assert bedroom_state.attributes[ATTR_HVAC_ACTION] == HVACAction.IDLE


async def test_room_without_a_reading_rejects_a_target(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
) -> None:
    """The offset does not touch the home average, so the card must not show it."""
    entry, kitchen, _ = await _setup_three_room_home(
        hass, living_area, register_entity_in_area, kitchen_sensor=None
    )
    cid = entry.entry_id
    await set_desired_preset(hass, entity_id_for("climate", cid))
    kitchen_id = entity_id_for("climate", f"{cid}_area_climate_{kitchen}")
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, SERVICE_SET_TEMPERATURE, kitchen_id, temperature=23.0)
    assert err.value.translation_key == "room_has_no_reading"

    await _call(
        hass,
        "set_value",
        entity_id_for("number", f"{cid}_area_offset_{kitchen}"),
        "number",
        value=2.0,
    )
    attributes = hass.states.get(kitchen_id).attributes
    assert attributes["band_offset"] == 2.0
    assert attributes[ATTR_TEMPERATURE] == _HOME_HEAT


async def test_target_fails_loudly_when_the_offset_number_is_disabled(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
) -> None:
    """The number stores the target, so without it the value would be lost."""
    entry, kitchen = await _setup_two_room_home(
        hass, living_area, register_entity_in_area
    )
    cid = entry.entry_id
    er.async_get(hass).async_update_entity(
        entity_id_for("number", f"{cid}_area_offset_{kitchen}"),
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    assert await hass.config_entries.async_reload(cid)
    await hass.async_block_till_done()
    await set_desired_preset(hass, entity_id_for("climate", cid))
    kitchen_id = entity_id_for("climate", f"{cid}_area_climate_{kitchen}")
    await _call(hass, SERVICE_SET_PRESET_MODE, kitchen_id, preset_mode=PRESET_BOOST)

    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, SERVICE_SET_TEMPERATURE, kitchen_id, temperature=22.0)
    assert err.value.translation_key == "band_offset_not_loaded"
    # A rejected target must not end the boost.
    assert hass.states.get(kitchen_id).attributes[ATTR_PRESET_MODE] == PRESET_BOOST


@pytest.mark.parametrize(
    ("attribute", "service", "first", "second"),
    [
        (ATTR_FAN_MODE, SERVICE_SET_FAN_MODE, "low", "high"),
        (ATTR_SWING_MODE, SERVICE_SET_SWING_MODE, "off", "vertical"),
    ],
)
async def test_room_and_master_show_the_mode_of_the_ac(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
    attribute: str,
    service: str,
    first: str,
    second: str,
) -> None:
    """Two entities control one AC, so neither may keep its own last value."""
    entry, _ = await _setup_two_room_home(hass, living_area, register_entity_in_area)
    cid = entry.entry_id
    ac = {**AC_ATTRS, f"{attribute}s": [first, second]}
    hass.states.async_set(AC_ENTITY, "off", {**ac, attribute: first})
    await refresh(hass, entry)
    async_mock_service(hass, CLIMATE_DOMAIN, service)
    component: EntityComponent = hass.data[CLIMATE_DOMAIN]
    room = component.get_entity(
        entity_id_for("climate", f"{cid}_area_climate_{living_area}")
    )
    master = component.get_entity(entity_id_for("climate", cid))
    await getattr(room, f"async_{service}")(first)
    await getattr(master, f"async_{service}")(second)

    hass.states.async_set(AC_ENTITY, "off", {**ac, attribute: second})
    await refresh(hass, entry)
    for entity in (room, master):
        assert hass.states.get(entity.entity_id).attributes[attribute] == second


async def test_mute_and_boost_survive_a_reload_while_unavailable(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
) -> None:
    """Home Assistant drops the attributes of an unavailable entity."""
    entry, kitchen = await _setup_two_room_home(
        hass, living_area, register_entity_in_area
    )
    cid = entry.entry_id
    await set_desired_preset(hass, entity_id_for("climate", cid))
    kitchen_id = entity_id_for("climate", f"{cid}_area_climate_{kitchen}")
    living_id = entity_id_for("climate", f"{cid}_area_climate_{living_area}")
    await _call(hass, SERVICE_TURN_OFF, kitchen_id)
    await _call(hass, SERVICE_SET_PRESET_MODE, living_id, preset_mode=PRESET_BOOST)
    for entity_id in (
        TRV_ENTITY,
        KITCHEN_TRV,
        AC_ENTITY,
        AREA_TEMP_SENSOR,
        KITCHEN_TEMP_SENSOR,
    ):
        hass.states.async_set(entity_id, STATE_UNAVAILABLE)
    await refresh(hass, entry)
    assert hass.states.get(kitchen_id).state == STATE_UNAVAILABLE

    assert await hass.config_entries.async_reload(cid)
    await hass.async_block_till_done()
    coordinator: SmartClimateCoordinator = entry.runtime_data
    assert not coordinator.areas.is_area_enabled(kitchen)
    assert coordinator.areas.area_boost_direction(living_area) == "heat"


@pytest.mark.parametrize(
    ("trvs", "acs", "mode", "low", "high"),
    [
        ([TRV_ENTITY], [], HVACMode.HEAT, 22.0, MAX_TEMP),
        ([], [AC_ENTITY], HVACMode.COOL, MIN_TEMP, 22.0),
    ],
)
async def test_master_single_target_moves_the_edge_of_its_hardware(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
    trvs: list[str],
    acs: list[str],
    mode: HVACMode,
    low: float,
    high: float,
) -> None:
    """A heat-only or cool-only home has one target, and the room follows it."""
    for entity_id in (*trvs, *acs):
        register_entity_in_area(entity_id, living_area)
        hass.states.async_set(entity_id, "off", TRV_ATTRS if trvs else AC_ATTRS)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=DEFAULT_TITLE,
        data={CONF_TRVS: trvs, CONF_ACS: acs},
        entry_id="sc_single",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    master_id = entity_id_for("climate", "sc_single")
    await set_desired_preset(hass, master_id, mode)
    await _call(hass, SERVICE_SET_TEMPERATURE, master_id, temperature=22.0)

    master = hass.states.get(master_id).attributes
    assert master[ATTR_PRESET_MODE] == "manual"
    assert (master["base_target_temp_low"], master["base_target_temp_high"]) == (
        low,
        high,
    )
    room_id = entity_id_for("climate", f"sc_single_area_climate_{living_area}")
    assert hass.states.get(room_id).attributes[ATTR_TEMPERATURE] == 22.0


async def test_one_call_turns_on_the_home_and_its_rooms(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
) -> None:
    """Home Assistant runs one call on all entities in parallel, in any order."""
    entry, _ = await _setup_two_room_home(hass, living_area, register_entity_in_area)
    cid = entry.entry_id
    # A room first: that is the order that raised ``master_is_off``.
    climates = [
        entity_id_for("climate", f"{cid}_area_climate_{living_area}"),
        entity_id_for("climate", cid),
    ]
    await _call(hass, SERVICE_TURN_OFF, climates)
    component: EntityComponent = hass.data[CLIMATE_DOMAIN]
    await asyncio.gather(*(component.get_entity(e).async_turn_on() for e in climates))
    assert {hass.states.get(e).state for e in climates} == {HVACMode.HEAT_COOL}


async def test_room_target_during_a_home_boost_leaves_the_boost(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
) -> None:
    """The room shows, uses and keeps the target that the user set."""
    entry, kitchen = await _setup_two_room_home(
        hass, living_area, register_entity_in_area
    )
    cid = entry.entry_id
    for sensor in (AREA_TEMP_SENSOR, KITCHEN_TEMP_SENSOR):
        hass.states.async_set(sensor, "18.0", _TEMP)
    master_id = entity_id_for("climate", cid)
    kitchen_id = entity_id_for("climate", f"{cid}_area_climate_{kitchen}")
    living_id = entity_id_for("climate", f"{cid}_area_climate_{living_area}")

    def kitchen_target() -> float:
        return hass.states.get(kitchen_id).attributes[ATTR_TEMPERATURE]

    await set_desired_preset(hass, master_id)
    await _call(hass, SERVICE_SET_PRESET_MODE, master_id, preset_mode=PRESET_BOOST)
    boosted = _HOME_HEAT + BOOST_OFFSET_DEFAULT
    assert kitchen_target() == boosted

    setpoints = async_mock_service(hass, CLIMATE_DOMAIN, SERVICE_SET_TEMPERATURE)
    hass.states.async_set(KITCHEN_TRV, "heat", {**TRV_ATTRS, "temperature": 10.0})
    target = _HOME_HEAT + 0.5
    # The mock replaced the service, so call the entity.
    component: EntityComponent = hass.data[CLIMATE_DOMAIN]
    await component.get_entity(kitchen_id).async_set_temperature(temperature=target)
    await hass.async_block_till_done()
    assert kitchen_target() == target
    assert setpoints[-1].data[ATTR_ENTITY_ID] == KITCHEN_TRV
    assert setpoints[-1].data[ATTR_TEMPERATURE] == target + 0.5
    living = hass.states.get(living_id).attributes
    assert living[ATTR_TARGET_TEMP_LOW] == boosted

    assert await hass.config_entries.async_reload(cid)
    await hass.async_block_till_done()
    assert hass.states.get(master_id).attributes[ATTR_PRESET_MODE] == PRESET_BOOST
    assert kitchen_target() == target

    await _call(hass, SERVICE_SET_PRESET_MODE, master_id, preset_mode="home")
    assert kitchen_target() == target
    await _call(hass, SERVICE_SET_PRESET_MODE, master_id, preset_mode=PRESET_BOOST)
    assert kitchen_target() == target + BOOST_OFFSET_DEFAULT


async def test_room_target_applies_the_mode_sent_with_it(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
) -> None:
    """Home Assistant passes the mode to the entity and does nothing else with it."""
    entry, kitchen = await _setup_two_room_home(
        hass, living_area, register_entity_in_area
    )
    cid = entry.entry_id
    kitchen_id = entity_id_for("climate", f"{cid}_area_climate_{kitchen}")
    await set_desired_preset(hass, entity_id_for("climate", cid))
    target = _HOME_HEAT + 1.0
    for mode in (HVACMode.OFF, HVACMode.HEAT):
        await _call(
            hass,
            SERVICE_SET_TEMPERATURE,
            kitchen_id,
            temperature=target,
            hvac_mode=mode,
        )
        state = hass.states.get(kitchen_id)
        assert (state.state, state.attributes[ATTR_TEMPERATURE]) == (mode, target)

    with pytest.raises(ServiceValidationError) as exc_info:
        await _call(
            hass,
            SERVICE_SET_TEMPERATURE,
            kitchen_id,
            temperature=_HOME_HEAT,
            hvac_mode=HVACMode.COOL,
        )
    assert exc_info.value.translation_key == "not_valid_hvac_mode"
    assert hass.states.get(kitchen_id).attributes[ATTR_TEMPERATURE] == target


async def test_muted_room_does_not_hide_the_reason_of_the_home(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
) -> None:
    """``room_off`` is the reason of the home only if all rooms are off."""
    entry, kitchen = await _setup_two_room_home(
        hass, living_area, register_entity_in_area
    )
    cid = entry.entry_id
    await set_desired_preset(hass, entity_id_for("climate", cid))
    kitchen_id = entity_id_for("climate", f"{cid}_area_climate_{kitchen}")
    living_id = entity_id_for("climate", f"{cid}_area_climate_{living_area}")

    def reason() -> str:
        return hass.states.get(
            entity_id_for("sensor", f"{cid}_hvac_action_reason")
        ).state

    await _call(hass, SERVICE_TURN_OFF, kitchen_id)
    assert reason() == "idle"
    hass.states.async_set(AC_ENTITY, STATE_UNAVAILABLE)
    await refresh(hass, entry)
    assert reason() == "unavailable"

    await _call(hass, SERVICE_TURN_OFF, living_id)
    assert hass.states.get(living_id).attributes["action_reason"] == "room_off"
    hass.states.async_set(AC_ENTITY, "off", AC_ATTRS)
    await refresh(hass, entry)
    assert reason() == "room_off"


async def test_muting_a_room_is_not_a_temperature_slope(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
    freezer: FrozenDateTimeFactory,
) -> None:
    """The home average moves when a room leaves it, but no room got colder."""
    entry, kitchen = await _setup_two_room_home(
        hass, living_area, register_entity_in_area
    )
    cid = entry.entry_id
    await set_desired_preset(hass, entity_id_for("climate", cid))
    hass.states.async_set(KITCHEN_TEMP_SENSOR, "24.0", _TEMP)
    kitchen_id = entity_id_for("climate", f"{cid}_area_climate_{kitchen}")
    # Drop the samples from before the sensor change.
    await _call(hass, SERVICE_TURN_OFF, kitchen_id)
    await _call(hass, SERVICE_TURN_ON, kitchen_id)
    for _ in range(3):
        freezer.tick(timedelta(minutes=1))
        await refresh(hass, entry)
    coordinator: SmartClimateCoordinator = entry.runtime_data
    assert coordinator.temperature_slope == 0.0

    await _call(hass, SERVICE_TURN_OFF, kitchen_id)
    freezer.tick(timedelta(minutes=1))
    await refresh(hass, entry)
    assert coordinator.temperature_slope == 0.0

"""Tests for offset-backed per-area climate entities and child devices (ADR-0011)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta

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
    mock_restore_cache,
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
    """Turning a room on while master is off raises ServiceValidationError."""
    cid = init_integration.entry_id
    living_id = entity_id_for("climate", f"{cid}_area_climate_{living_area}")
    assert hass.states.get(living_id).state == HVACMode.OFF

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_HVAC_MODE,
            {ATTR_ENTITY_ID: living_id, ATTR_HVAC_MODE: HVACMode.HEAT_COOL},
            blocking=True,
        )
    assert exc_info.value.translation_key == "master_is_off"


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

    mock_restore_cache(
        hass,
        [
            State(
                "climate.climate_orchestrator", HVACMode.HEAT, {"preset_mode": "home"}
            ),
            State(
                "climate.living_room_thermostat",
                HVACMode.OFF,
                {"room_enabled": True},  # was off only because master was off
            ),
            State(
                "climate.kitchen_thermostat",
                HVACMode.OFF,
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
    mock_restore_cache(
        hass,
        [
            State(
                "climate.living_room_thermostat",
                HVACMode.HEAT_COOL,
                {
                    "room_enabled": True,
                    "preset_mode": PRESET_BOOST,
                    "boost_direction": "cool",
                    "boost_until": active_until.isoformat(),
                },
            ),
            State(
                "climate.kitchen_thermostat",
                HVACMode.HEAT,
                {
                    "room_enabled": True,
                    "preset_mode": PRESET_BOOST,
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

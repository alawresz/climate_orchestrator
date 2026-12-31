"""Tests for the whole-home climate entity."""

from __future__ import annotations

from collections.abc import Callable

from homeassistant.components.climate import (
    ATTR_HVAC_ACTION,
    ATTR_HVAC_MODE,
    ATTR_PRESET_MODE,
    ATTR_TARGET_TEMP_HIGH,
    ATTR_TARGET_TEMP_LOW,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_PRESET_MODE,
    SERVICE_SET_TEMPERATURE,
    HVACAction,
    HVACMode,
)
from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import ServiceValidationError
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_mock_service,
    mock_restore_cache,
)

from custom_components.climate_orchestrator.const import (
    BOOST_OFFSET_DEFAULT,
    CONF_ACS,
    CONF_TRVS,
    DEFAULT_PRESETS,
    DEFAULT_TITLE,
    DOMAIN,
    MIN_TEMP,
)
from custom_components.climate_orchestrator.control.comfort import apparent_temperature
from custom_components.climate_orchestrator.coordinator import SmartClimateCoordinator
from tests.conftest import AC_ENTITY, AREA_HUMIDITY_SENSOR, AREA_TEMP_SENSOR, TRV_ENTITY
from tests.ha.helpers import (
    AC_ATTRS,
    TRV_ATTRS,
    refresh,
    set_desired_preset,
    set_rmot,
)


@pytest.fixture
def climate_id(
    init_integration: MockConfigEntry,
    entity_id_for: Callable[[str, str], str],
) -> str:
    """The whole-home climate entity_id (unique_id == entry_id)."""
    return entity_id_for("climate", init_integration.entry_id)


async def test_reports_home_averages(hass: HomeAssistant, climate_id: str) -> None:
    """Current temperature is the feels-like value (comfort targeting on by
    default); the raw dry-bulb average is kept as an attribute."""
    state = hass.states.get(climate_id)
    assert state is not None
    # Comfort index targeting is on by default -> apparent (feels-like) temp.
    # The entity rounds current_temperature to 0.1 deg for display.
    assert state.attributes["current_temperature"] == pytest.approx(
        apparent_temperature(21.0, 45.0), abs=0.05
    )
    assert state.attributes["dry_bulb_temperature"] == 21.0
    assert state.attributes["current_humidity"] == 45.0


async def test_current_temperature_is_dry_bulb_without_comfort(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    climate_id: str,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """With comfort index targeting off, current temp is the dry-bulb average."""
    cid = init_integration.entry_id
    await hass.services.async_call(
        "switch",
        "turn_off",
        {ATTR_ENTITY_ID: entity_id_for("switch", f"{cid}_comfort_index_targeting")},
        blocking=True,
    )
    state = hass.states.get(climate_id)
    assert state.attributes["current_temperature"] == 21.0


async def test_adaptive_comfort_relaxes_displayed_cool_edge(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    climate_id: str,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """With adaptive comfort on and a hot running-mean, the high handle shows the
    relaxed cool edge while the base band stays in its attribute."""
    cid = init_integration.entry_id
    coordinator: SmartClimateCoordinator = init_integration.runtime_data
    set_rmot(coordinator, 30.0)  # above onset (cool edge + bias)

    await hass.services.async_call(
        "switch",
        "turn_on",
        {ATTR_ENTITY_ID: entity_id_for("switch", f"{cid}_adaptive_cooling_comfort")},
        blocking=True,
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    state = hass.states.get(climate_id)
    base_high = state.attributes["base_target_temp_high"]
    # Displayed cool edge is relaxed above the user-set base; heat edge unmoved.
    assert state.attributes["target_temp_high"] > base_high
    assert (
        state.attributes["target_temp_low"] == state.attributes["base_target_temp_low"]
    )


async def test_set_band_switches_to_manual(
    hass: HomeAssistant, climate_id: str
) -> None:
    """Setting the two setpoints moves the preset to 'manual'."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {
            ATTR_ENTITY_ID: climate_id,
            ATTR_TARGET_TEMP_LOW: 19.0,
            ATTR_TARGET_TEMP_HIGH: 24.0,
        },
        blocking=True,
    )
    state = hass.states.get(climate_id)
    assert state.attributes["target_temp_low"] == 19.0
    assert state.attributes["target_temp_high"] == 24.0
    assert state.attributes[ATTR_PRESET_MODE] == "manual"


async def test_set_preset_applies_band_edges(
    hass: HomeAssistant, climate_id: str
) -> None:
    """Selecting a preset applies its two band edges as the setpoints."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: climate_id, ATTR_PRESET_MODE: "sleep"},
        blocking=True,
    )
    state = hass.states.get(climate_id)
    low, high = DEFAULT_PRESETS["sleep"]
    assert state.attributes["target_temp_low"] == low
    assert state.attributes["target_temp_high"] == high


async def test_hvac_action_off_idle_off(hass: HomeAssistant, climate_id: str) -> None:
    """Defaults to OFF; HEAT_COOL is IDLE in a neutral room; off again."""
    state = hass.states.get(climate_id)
    assert state.state == HVACMode.OFF
    assert state.attributes[ATTR_HVAC_ACTION] == HVACAction.OFF

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: climate_id, ATTR_HVAC_MODE: HVACMode.HEAT_COOL},
        blocking=True,
    )
    state = hass.states.get(climate_id)
    assert state.state == HVACMode.HEAT_COOL
    assert state.attributes[ATTR_HVAC_ACTION] == HVACAction.IDLE

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: climate_id},
        blocking=True,
    )
    state = hass.states.get(climate_id)
    assert state.state == HVACMode.OFF
    assert state.attributes[ATTR_HVAC_ACTION] == HVACAction.OFF


async def test_restores_mode_and_preset_across_restart(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
) -> None:
    """After a restart the entity comes back in its previous mode/preset."""
    register_entity_in_area(TRV_ENTITY, living_area)
    register_entity_in_area(AC_ENTITY, living_area)
    hass.states.async_set(TRV_ENTITY, "off")
    hass.states.async_set(AC_ENTITY, "off")
    # Seed the state the entity had before the (simulated) restart.
    mock_restore_cache(
        hass,
        [
            State(
                "climate.climate_orchestrator",
                HVACMode.HEAT_COOL,
                {"preset_mode": "sleep"},
            )
        ],
    )

    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("climate.climate_orchestrator")
    assert state.state == HVACMode.HEAT_COOL  # not reset to OFF
    assert state.attributes[ATTR_PRESET_MODE] == "sleep"


async def test_restores_single_setpoint_manual_band(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
) -> None:
    """A heat-only entity restores its one manual setpoint, not a band.

    Single-setpoint hardware persists ``temperature`` (no low/high pair); the
    restore path must map it back onto the edge the hardware actually uses.
    """
    register_entity_in_area(TRV_ENTITY, living_area)
    hass.states.async_set(TRV_ENTITY, "heat", {"hvac_modes": ["off", "heat"]})
    mock_restore_cache(
        hass,
        [
            State(
                "climate.climate_orchestrator",
                HVACMode.HEAT,
                {"preset_mode": "manual", "temperature": 19.5},
            )
        ],
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=DEFAULT_TITLE,
        data={CONF_TRVS: [TRV_ENTITY]},  # no ACs: single heat setpoint
        entry_id="sc_manual_single",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id_for("climate", entry.entry_id))
    assert state.attributes[ATTR_PRESET_MODE] == "manual"
    assert state.attributes["temperature"] == 19.5


async def test_stays_available_when_one_device_drops(
    hass: HomeAssistant, init_integration: MockConfigEntry, climate_id: str
) -> None:
    """One device dropping does not take the whole-home entity down."""
    hass.states.async_set(TRV_ENTITY, STATE_UNAVAILABLE)
    coordinator: SmartClimateCoordinator = init_integration.runtime_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(climate_id).state != STATE_UNAVAILABLE


async def test_unavailable_only_when_everything_gone(
    hass: HomeAssistant, init_integration: MockConfigEntry, climate_id: str
) -> None:
    """The entity goes unavailable only when no device or temp source remains."""
    for entity in (TRV_ENTITY, AC_ENTITY, AREA_TEMP_SENSOR, AREA_HUMIDITY_SENSOR):
        hass.states.async_set(entity, STATE_UNAVAILABLE)
    coordinator: SmartClimateCoordinator = init_integration.runtime_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(climate_id).state == STATE_UNAVAILABLE


async def test_unavailable_when_the_coordinator_update_fails(
    hass: HomeAssistant, init_integration: MockConfigEntry, climate_id: str
) -> None:
    """A failed coordinator update takes the entity unavailable, and back."""
    coordinator: SmartClimateCoordinator = init_integration.runtime_data
    coordinator.async_set_update_error(RuntimeError("update failed"))
    await hass.async_block_till_done()
    assert hass.states.get(climate_id).state == STATE_UNAVAILABLE

    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(climate_id).state != STATE_UNAVAILABLE


async def test_turn_on_enters_the_supported_mode(
    hass: HomeAssistant, climate_id: str
) -> None:
    """climate.turn_on lands in the hardware's on-mode, not a guess."""
    assert hass.states.get(climate_id).state == HVACMode.OFF
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: climate_id},
        blocking=True,
    )
    assert hass.states.get(climate_id).state == HVACMode.HEAT_COOL


async def _set_band(
    hass: HomeAssistant, climate_id: str, low: float, high: float, **data: object
) -> None:
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {
            ATTR_ENTITY_ID: climate_id,
            ATTR_TARGET_TEMP_LOW: low,
            ATTR_TARGET_TEMP_HIGH: high,
            **data,
        },
        blocking=True,
    )
    await hass.async_block_till_done()


async def _reload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()


def _base_band(hass: HomeAssistant, climate_id: str) -> tuple[float, float]:
    attributes = hass.states.get(climate_id).attributes
    return attributes["base_target_temp_low"], attributes["base_target_temp_high"]


async def test_target_applies_the_mode_sent_with_it(
    hass: HomeAssistant, climate_id: str
) -> None:
    """Home Assistant passes the mode to the entity and does nothing else with it."""
    for mode in (HVACMode.HEAT_COOL, HVACMode.OFF):
        await _set_band(hass, climate_id, 19.0, 25.0, hvac_mode=mode)
        assert hass.states.get(climate_id).state == mode
        assert _base_band(hass, climate_id) == (19.0, 25.0)

    with pytest.raises(ServiceValidationError) as exc_info:
        await _set_band(hass, climate_id, 18.0, 24.0, hvac_mode=HVACMode.COOL)
    assert exc_info.value.translation_key == "not_valid_hvac_mode"
    assert _base_band(hass, climate_id) == (19.0, 25.0)


async def test_manual_band_survives_a_reload_during_a_boost(
    hass: HomeAssistant, init_integration: MockConfigEntry, climate_id: str
) -> None:
    """The displayed target contains the boost, which must not become permanent."""
    hass.states.async_set(AREA_TEMP_SENSOR, "18.0", {"device_class": "temperature"})
    await _set_band(hass, climate_id, 19.0, 25.0)
    await set_desired_preset(hass, climate_id, preset="boost")
    await _reload(hass, init_integration)
    assert _base_band(hass, climate_id) == (19.0 + BOOST_OFFSET_DEFAULT, 25.0)

    await set_desired_preset(hass, climate_id, preset="manual")
    assert _base_band(hass, climate_id) == (19.0, 25.0)


async def test_manual_band_does_not_drift_with_the_adaptive_shift(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    climate_id: str,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """The displayed cool edge contains the shift, so each restart added it again."""
    switch_id = entity_id_for(
        "switch", f"{init_integration.entry_id}_adaptive_cooling_comfort"
    )
    await hass.services.async_call(
        "switch", SERVICE_TURN_ON, {ATTR_ENTITY_ID: switch_id}, blocking=True
    )
    await _set_band(hass, climate_id, 21.0, 25.0)
    for _ in range(3):
        set_rmot(init_integration.runtime_data, 30.0)
        await refresh(hass, init_integration)
        assert hass.states.get(climate_id).attributes[ATTR_TARGET_TEMP_HIGH] > 25.0
        await _reload(hass, init_integration)
        assert _base_band(hass, climate_id) == (21.0, 25.0)


async def test_mode_and_preset_survive_a_reload_while_unavailable(
    hass: HomeAssistant, init_integration: MockConfigEntry, climate_id: str
) -> None:
    """The state of an unavailable entity has no mode, so the home came back off."""
    await set_desired_preset(hass, climate_id, preset="sleep")
    for entity_id in (TRV_ENTITY, AC_ENTITY, AREA_TEMP_SENSOR, AREA_HUMIDITY_SENSOR):
        hass.states.async_set(entity_id, STATE_UNAVAILABLE)
    await refresh(hass, init_integration)
    assert hass.states.get(climate_id).state == STATE_UNAVAILABLE
    await _reload(hass, init_integration)

    hass.states.async_set(TRV_ENTITY, "heat", TRV_ATTRS)
    hass.states.async_set(AC_ENTITY, "off", AC_ATTRS)
    await refresh(hass, init_integration)
    state = hass.states.get(climate_id)
    assert state.state == HVACMode.HEAT_COOL
    assert state.attributes[ATTR_PRESET_MODE] == "sleep"


@pytest.mark.parametrize(
    ("trvs", "acs", "attributes", "expected"),
    [
        (
            [TRV_ENTITY],
            [AC_ENTITY],
            {
                "target_temp_low": 19.0,
                "target_temp_high": 26.1,
                "base_target_temp_low": 19.0,
                "base_target_temp_high": 25.0,
            },
            (19.0, 25.0),
        ),
        (
            [],
            [AC_ENTITY],
            {
                "temperature": 26.1,
                "base_target_temp_low": MIN_TEMP,
                "base_target_temp_high": 25.0,
            },
            (MIN_TEMP, 25.0),
        ),
        ([], [AC_ENTITY], {"temperature": 25.5}, (MIN_TEMP, 25.5)),
    ],
)
async def test_upgrade_restores_the_band_without_the_shift(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
    trvs: list[str],
    acs: list[str],
    attributes: dict[str, float],
    expected: tuple[float, float],
) -> None:
    """Release 0.36 has no restore data, only the state."""
    for entity_id in (*trvs, *acs):
        register_entity_in_area(entity_id, living_area)
        hass.states.async_set(
            entity_id, "off", TRV_ATTRS if entity_id in trvs else AC_ATTRS
        )
    mode = HVACMode.HEAT_COOL if trvs else HVACMode.COOL
    mock_restore_cache(
        hass,
        [
            State(
                "climate.climate_orchestrator",
                mode,
                {"preset_mode": "manual", **attributes},
            )
        ],
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=DEFAULT_TITLE,
        data={CONF_TRVS: trvs, CONF_ACS: acs},
        entry_id="sc_upgrade",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    climate_id = entity_id_for("climate", entry.entry_id)
    assert hass.states.get(climate_id).state == mode
    assert _base_band(hass, climate_id) == expected


@pytest.mark.parametrize("outage", [False, True])
async def test_running_device_gets_no_off_command_without_a_master_state(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    climate_id: str,
    outage: bool,
) -> None:
    """The master has no state during a reload, and after all devices were offline."""
    temperature = {"device_class": "temperature"}
    heating = {**TRV_ATTRS, "temperature": 22.0}
    hass.states.async_set(AREA_TEMP_SENSOR, "17.0", temperature)
    hass.states.async_set(TRV_ENTITY, "heat", heating)
    hass.states.async_set(AC_ENTITY, "off", AC_ATTRS)
    await set_desired_preset(hass, climate_id)
    modes = async_mock_service(hass, CLIMATE_DOMAIN, SERVICE_SET_HVAC_MODE)
    setpoints = async_mock_service(hass, CLIMATE_DOMAIN, SERVICE_SET_TEMPERATURE)

    if outage:
        for entity_id in (TRV_ENTITY, AC_ENTITY, AREA_TEMP_SENSOR):
            hass.states.async_set(entity_id, STATE_UNAVAILABLE)
        await refresh(hass, init_integration)
        assert hass.states.get(climate_id).state == STATE_UNAVAILABLE
        # This event starts the refresh cooldown, so one cycle sees all the others.
        hass.states.async_set(AREA_TEMP_SENSOR, STATE_UNKNOWN, temperature)
        await hass.async_block_till_done()
        hass.states.async_set(AREA_TEMP_SENSOR, "17.0", temperature)
        hass.states.async_set(TRV_ENTITY, "heat", heating)
        await refresh(hass, init_integration)
        assert hass.states.get(climate_id).attributes[ATTR_HVAC_ACTION] == (
            HVACAction.HEATING
        )
    else:
        hass.states.async_set(TRV_ENTITY, "heat", {**heating, "temperature": 10.0})
        await _reload(hass, init_integration)
        # Setup ends with one full control cycle.
        assert setpoints[-1].data[ATTR_ENTITY_ID] == TRV_ENTITY
    assert [call.data for call in modes] == []


async def test_cool_boost_is_not_weakened_by_the_adaptive_shift(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    climate_id: str,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """The devices use the band on the card."""
    cid = init_integration.entry_id
    for key, service in (
        ("adaptive_cooling_comfort", SERVICE_TURN_ON),
        ("comfort_index_targeting", SERVICE_TURN_OFF),
    ):
        await hass.services.async_call(
            "switch",
            service,
            {ATTR_ENTITY_ID: entity_id_for("switch", f"{cid}_{key}")},
            blocking=True,
        )
    _, cool = DEFAULT_PRESETS["home"]
    hass.states.async_set(AC_ENTITY, "off", AC_ATTRS)
    # Between the boosted cool edge and the shifted one.
    hass.states.async_set(
        AREA_TEMP_SENSOR,
        str(cool - BOOST_OFFSET_DEFAULT + 0.5),
        {"device_class": "temperature"},
    )
    set_rmot(init_integration.runtime_data, 30.0)
    await set_desired_preset(hass, climate_id, preset="boost")
    state = hass.states.get(climate_id)
    assert state.attributes["boost_direction"] == "cool"
    assert state.attributes[ATTR_TARGET_TEMP_HIGH] == cool - BOOST_OFFSET_DEFAULT
    assert state.attributes[ATTR_HVAC_ACTION] == HVACAction.COOLING


async def test_custom_preset_number_applies_immediately_and_survives_reload(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    climate_id: str,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """Editing a preset number takes effect in that cycle and across a reload."""
    cid = init_integration.entry_id
    await hass.services.async_call(
        "switch",
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: entity_id_for("switch", f"{cid}_comfort_index_targeting")},
        blocking=True,
    )
    hass.states.async_set(AREA_TEMP_SENSOR, "21.5", {"device_class": "temperature"})
    hass.states.async_set(TRV_ENTITY, "off", TRV_ATTRS)
    hass.states.async_set(AC_ENTITY, "off", AC_ATTRS)
    await set_desired_preset(hass, climate_id, preset="home")

    modes = async_mock_service(hass, CLIMATE_DOMAIN, SERVICE_SET_HVAC_MODE)
    preset_heat = entity_id_for("number", f"{cid}_preset_home_heat")
    await hass.services.async_call(
        "number",
        "set_value",
        {ATTR_ENTITY_ID: preset_heat, "value": 23.0},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert any(
        c.data == {ATTR_ENTITY_ID: TRV_ENTITY, ATTR_HVAC_MODE: HVACMode.HEAT}
        for c in modes
    )

    modes.clear()
    hass.states.async_set(TRV_ENTITY, "heat", {**TRV_ATTRS, "temperature": 23.5})
    await _reload(hass, init_integration)
    assert [c.data for c in modes] == []


async def test_heat_boost_keeps_the_adaptive_cooling_shift(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    climate_id: str,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """A whole-home heat boost keeps the adaptive cooling relaxation."""
    cid = init_integration.entry_id
    for key, service in (
        ("adaptive_cooling_comfort", SERVICE_TURN_ON),
        ("comfort_index_targeting", SERVICE_TURN_OFF),
    ):
        await hass.services.async_call(
            "switch",
            service,
            {ATTR_ENTITY_ID: entity_id_for("switch", f"{cid}_{key}")},
            blocking=True,
        )
    heat, cool = DEFAULT_PRESETS["home"]
    hass.states.async_set(
        AREA_TEMP_SENSOR, str(heat - 1.0), {"device_class": "temperature"}
    )
    set_rmot(init_integration.runtime_data, 30.0)
    await set_desired_preset(hass, climate_id, preset="boost")
    state = hass.states.get(climate_id)
    assert state.attributes["boost_direction"] == "heat"
    assert state.attributes[ATTR_TARGET_TEMP_LOW] == heat + BOOST_OFFSET_DEFAULT
    assert state.attributes[ATTR_TARGET_TEMP_HIGH] > cool

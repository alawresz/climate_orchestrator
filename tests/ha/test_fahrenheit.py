"""Control on a Home Assistant system set to Fahrenheit.

All control code runs in Celsius, so every value is converted where it enters or
leaves. Missing one reads a 70 °F room as 70 °C.
"""

from __future__ import annotations

from collections.abc import Callable

from homeassistant.const import ATTR_ENTITY_ID, ATTR_TEMPERATURE
from homeassistant.core import HomeAssistant, ServiceCall, State, SupportsResponse
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_mock_service,
    mock_restore_cache,
)

from custom_components.climate_orchestrator.const import (
    CONF_OUTDOOR_SENSOR,
    CONF_WEATHER_ENTITY,
)
from custom_components.climate_orchestrator.control.hysteresis import Demand
from custom_components.climate_orchestrator.devices.adapter import ClimateAdapter
from tests.conftest import (
    AC_ENTITY,
    AREA_HUMIDITY_SENSOR,
    AREA_TEMP_SENSOR,
    TRV_ENTITY,
)
from tests.ha.helpers import (
    forecast_cache,
    refresh,
    runtime,
    select_calibration_mode,
    set_desired_preset,
    settle_command,
    setup_trv_with_number,
)

CALIBRATION = "number.trv_1_local_temperature_calibration"
FAHRENHEIT = {"unit_of_measurement": "°F", "device_class": "temperature"}


@pytest.fixture(autouse=True)
def _fahrenheit(hass: HomeAssistant) -> None:
    hass.config.units = US_CUSTOMARY_SYSTEM


@pytest.fixture
async def entry(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    entity_id_for: Callable[[str, str], str],
) -> MockConfigEntry:
    """The TRV + AC setup with whole-degree Fahrenheit attributes, switched on."""
    hass.states.async_set(
        TRV_ENTITY,
        "off",
        {
            "hvac_modes": ["off", "heat"],
            "current_temperature": 68,
            "temperature": 45,
            "min_temp": 45,
            "max_temp": 95,
            "target_temp_step": 0.5,
        },
    )
    hass.states.async_set(
        AC_ENTITY,
        "off",
        {
            "hvac_modes": ["off", "cool"],
            "current_temperature": 80,
            "temperature": 75,
            "min_temp": 61,
            "max_temp": 86,
            "target_temp_step": 0.5,
        },
    )
    await set_desired_preset(hass, entity_id_for("climate", init_integration.entry_id))
    return init_integration


@pytest.mark.parametrize(
    ("room", "unit", "trv", "ac"),
    [
        ("70", "°F", Demand.IDLE, Demand.IDLE),  # 21.1 °C, inside the band
        ("64", "°F", Demand.HEAT, Demand.IDLE),  # 17.8 °C
        ("82", "°F", Demand.IDLE, Demand.COOL),  # 27.8 °C
        ("17.8", "°C", Demand.HEAT, Demand.IDLE),  # the sensor's unit wins
    ],
)
async def test_room_is_judged_in_celsius(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    room: str,
    unit: str,
    trv: Demand,
    ac: Demand,
) -> None:
    """A room at 70 °F must not call for cooling."""
    async_mock_service(hass, "climate", "set_hvac_mode")
    async_mock_service(hass, "climate", "set_temperature")
    hass.states.async_set(
        AREA_TEMP_SENSOR, room, {**FAHRENHEIT, "unit_of_measurement": unit}
    )
    await refresh(hass, entry)
    decisions = entry.runtime_data.last_decisions
    assert (decisions[TRV_ENTITY].demand, decisions[AC_ENTITY].demand) == (trv, ac)


async def test_setpoint_is_sent_in_fahrenheit_and_only_once(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    """The TRV shows whole degrees, which must not look like a new target."""
    sent: list[float] = []

    async def _set_mode(call: ServiceCall) -> None:
        entity_id = call.data[ATTR_ENTITY_ID]
        state = hass.states.get(entity_id)
        hass.states.async_set(entity_id, call.data["hvac_mode"], state.attributes)

    async def _set_temperature(call: ServiceCall) -> None:
        sent.append(call.data[ATTR_TEMPERATURE])
        state = hass.states.get(TRV_ENTITY)
        hass.states.async_set(
            TRV_ENTITY,
            state.state,
            {**state.attributes, "temperature": round(call.data[ATTR_TEMPERATURE])},
        )

    hass.services.async_register("climate", "set_hvac_mode", _set_mode)
    hass.services.async_register("climate", "set_temperature", _set_temperature)
    hass.states.async_set(AREA_TEMP_SENSOR, "64", FAHRENHEIT)
    for _ in range(3):
        await refresh(hass, entry)
    # 21.0 °C, which the TRV shows as 70.
    assert sent == [69.8]


@pytest.mark.parametrize("celsius", [step / 2 for step in range(14, 61)])
def test_whole_degree_display_is_never_a_new_target(
    hass: HomeAssistant, celsius: float
) -> None:
    """For every 0.5 °C setpoint, the rounded readback counts as reached."""
    hass.states.async_set(
        TRV_ENTITY,
        "heat",
        {"temperature": round(celsius * 1.8 + 32), "target_temp_step": 0.5},
    )
    adapter = ClimateAdapter(hass, TRV_ENTITY)
    target = adapter.read().target_temp
    assert target is not None
    assert abs(target - celsius) < adapter.capabilities().write_step


async def test_a_one_degree_change_is_a_manual_override(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    """The readback of our own setpoint is not; a human's 1 °F is."""
    async_mock_service(hass, "climate", "set_hvac_mode")
    async_mock_service(hass, "climate", "set_temperature")
    hass.states.async_set(AREA_TEMP_SENSOR, "64", FAHRENHEIT)
    await refresh(hass, entry)
    attrs = hass.states.get(TRV_ENTITY).attributes
    coordinator = entry.runtime_data

    settle_command(coordinator, TRV_ENTITY)
    hass.states.async_set(TRV_ENTITY, "heat", {**attrs, "temperature": 70})
    await hass.async_block_till_done()
    assert runtime(coordinator, TRV_ENTITY).override_until is None

    settle_command(coordinator, TRV_ENTITY)
    hass.states.async_set(TRV_ENTITY, "heat", {**attrs, "temperature": 71})
    await hass.async_block_till_done()
    assert runtime(coordinator, TRV_ENTITY).override_until is not None


async def test_outdoor_and_forecast_are_converted(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
) -> None:
    """A weather entity can have another unit than the system."""
    register_entity_in_area(TRV_ENTITY, living_area)
    hass.states.async_set(TRV_ENTITY, "off")
    hass.states.async_set("sensor.outdoor", "50", FAHRENHEIT)
    hass.states.async_set("weather.home", "sunny", {"temperature_unit": "°F"})

    async def _forecast(_call: ServiceCall) -> dict[str, object]:
        return {"weather.home": {"forecast": [{"temperature": 41}]}}

    hass.services.async_register(
        "weather",
        "get_forecasts",
        _forecast,
        supports_response=SupportsResponse.ONLY,
    )
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry,
        options={
            CONF_OUTDOOR_SENSOR: "sensor.outdoor",
            CONF_WEATHER_ENTITY: "weather.home",
        },
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    await hass.services.async_call(
        "switch",
        "turn_on",
        {
            ATTR_ENTITY_ID: entity_id_for(
                "switch", f"{config_entry.entry_id}_forecast_preconditioning"
            )
        },
        blocking=True,
    )
    await refresh(hass, config_entry)
    assert config_entry.runtime_data.running_mean_outdoor == pytest.approx(10.0)
    assert forecast_cache(config_entry.runtime_data) == [5.0]


@pytest.mark.parametrize(
    ("attrs", "before", "expected"),
    [
        # TRV reads 71.6 °F (22 °C), room 62.6 °F (17 °C): correction -5 °C.
        ({"unit_of_measurement": "°C"}, "0", -5.0),
        ({"unit_of_measurement": "°F", "device_class": "temperature_delta"}, "0", -9.0),
        (FAHRENHEIT, "32", 23.0),  # converted by Home Assistant as absolute
    ],
)
async def test_offset_is_written_in_the_unit_of_its_number(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
    attrs: dict[str, str],
    before: str,
    expected: float,
) -> None:
    """A correction is a difference, so 0 °C is 0 °F and not 32 °F."""
    await setup_trv_with_number(
        hass,
        config_entry,
        living_area,
        number_suffix="local_temperature_calibration",
        trv_attrs={"current_temperature": 71.6},
    )
    hass.states.async_set(CALIBRATION, before, attrs)
    hass.states.async_set(AREA_TEMP_SENSOR, "62.6", FAHRENHEIT)
    hass.states.async_set(AREA_HUMIDITY_SENSOR, "unavailable")
    set_value = async_mock_service(hass, "number", "set_value")
    await select_calibration_mode(hass, config_entry.entry_id, "offset")
    await set_desired_preset(hass, entity_id_for("climate", config_entry.entry_id))
    await refresh(hass, config_entry)
    assert [c.data["value"] for c in set_value] == [pytest.approx(expected)]


async def test_manual_band_survives_a_restart(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
) -> None:
    """The restored attributes are in °F; the band is in °C."""
    for device in (TRV_ENTITY, AC_ENTITY):
        register_entity_in_area(device, living_area)
        hass.states.async_set(device, "off")
    mock_restore_cache(
        hass,
        [
            State(
                "climate.climate_orchestrator",
                "heat_cool",
                {
                    "preset_mode": "manual",
                    "target_temp_low": 68,
                    "target_temp_high": 77,
                },
            )
        ],
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    state = hass.states.get("climate.climate_orchestrator")
    assert state is not None
    assert state.attributes["base_target_temp_low"] == 20.0
    assert state.attributes["base_target_temp_high"] == 25.0
    assert state.attributes["target_temp_low"] == 68


@pytest.mark.parametrize(
    ("low", "high", "expected"),
    [
        (69, 78, (71, 78)),  # only the high handle
        (71, 76, (71, 78)),  # only the low handle
        (69, 76, (69, 76)),  # neither: 69 °F reads back as 20.56, not 20.5
        (71, 78, (71, 78)),
    ],
)
async def test_room_drag_compares_the_rounded_handles(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
    low: int,
    high: int,
    expected: tuple[int, int],
) -> None:
    """The untouched handle comes back in whole degrees and must not count."""
    room = entity_id_for("climate", f"{entry.entry_id}_area_climate_{living_area}")
    before = hass.states.get(room).attributes
    assert (before["target_temp_low"], before["target_temp_high"]) == (69, 76)
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {ATTR_ENTITY_ID: room, "target_temp_low": low, "target_temp_high": high},
        blocking=True,
    )
    after = hass.states.get(room).attributes
    assert (after["target_temp_low"], after["target_temp_high"]) == expected

"""Tests for area-sensor resolution and home-wide aggregation."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.climate_orchestrator.models import HomeAvgSource
from custom_components.climate_orchestrator.sensing.registry import build_snapshot
from tests.conftest import (
    AC_ENTITY,
    AREA_HUMIDITY_SENSOR,
    AREA_TEMP_SENSOR,
    TRV_ENTITY,
)

FP300 = "Presence sensor FP300"


async def test_resolves_area_sensors_and_home_average(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
) -> None:
    """A device resolves to its area sensors and feeds the home average."""
    register_entity_in_area(TRV_ENTITY, living_area)
    hass.states.async_set(TRV_ENTITY, "heat")
    hass.states.async_set(AREA_TEMP_SENSOR, "20.0")
    hass.states.async_set(AREA_HUMIDITY_SENSOR, "50")

    data = build_snapshot(hass, [TRV_ENTITY])

    assert data.home_avg_temperature == 20.0
    assert data.home_avg_humidity == 50.0
    reading = data.readings[TRV_ENTITY]
    assert reading.area_temperature_sensor == AREA_TEMP_SENSOR
    assert reading.area_temperature == 20.0
    assert data.available_devices == frozenset({TRV_ENTITY})
    assert not data.degraded


async def test_offline_sensor_dropped_from_average(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
) -> None:
    """An unavailable area sensor drops out instead of poisoning the mean."""
    register_entity_in_area(TRV_ENTITY, living_area)
    hass.states.async_set(TRV_ENTITY, "heat")
    hass.states.async_set(AREA_TEMP_SENSOR, STATE_UNAVAILABLE)

    data = build_snapshot(hass, [TRV_ENTITY])

    assert data.home_avg_temperature is None
    assert data.readings[TRV_ENTITY].area_temperature is None


async def test_unavailable_device_is_degraded_but_average_survives(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
) -> None:
    """An offline device is flagged degraded; the area average still computes."""
    register_entity_in_area(TRV_ENTITY, living_area)
    hass.states.async_set(TRV_ENTITY, STATE_UNAVAILABLE)
    hass.states.async_set(AREA_TEMP_SENSOR, "19.0")

    data = build_snapshot(hass, [TRV_ENTITY])

    assert data.unavailable_devices == frozenset({TRV_ENTITY})
    assert data.degraded
    assert data.home_avg_temperature == 19.0


async def test_device_without_area_has_no_sensors(hass: HomeAssistant) -> None:
    """A device with no area resolves to no sensors and no aggregate."""
    hass.states.async_set(TRV_ENTITY, "heat")

    data = build_snapshot(hass, [TRV_ENTITY])

    reading = data.readings[TRV_ENTITY]
    assert reading.area_id is None
    assert reading.area_temperature_sensor is None
    assert data.home_avg_temperature is None


async def test_two_areas_average_together(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
) -> None:
    """The home average spans every distinct area sensor in use."""
    bedroom_temp = "sensor.bedroom_temperature"
    hass.states.async_set(bedroom_temp, "23.0", {"device_class": "temperature"})
    area_reg = ar.async_get(hass)
    bedroom = area_reg.async_get_or_create("Bedroom")
    area_reg.async_update(bedroom.id, temperature_entity_id=bedroom_temp)

    register_entity_in_area(TRV_ENTITY, living_area)
    register_entity_in_area(AC_ENTITY, bedroom.id)
    hass.states.async_set(TRV_ENTITY, "heat")
    hass.states.async_set(AC_ENTITY, "cool")
    hass.states.async_set(AREA_TEMP_SENSOR, "21.0")

    data = build_snapshot(hass, [TRV_ENTITY, AC_ENTITY])

    # Living 21.0 + Bedroom 23.0 -> 22.0
    assert data.home_avg_temperature == 22.0


async def test_muted_area_counts_only_when_no_other_area_has_a_reading(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
) -> None:
    """A room without its own sensor still needs some home average."""
    bedroom_temp = "sensor.bedroom_temperature"
    hass.states.async_set(bedroom_temp, "30.0", {"device_class": "temperature"})
    area_reg = ar.async_get(hass)
    bedroom = area_reg.async_get_or_create("Bedroom")
    area_reg.async_update(bedroom.id, temperature_entity_id=bedroom_temp)
    register_entity_in_area(TRV_ENTITY, living_area)
    register_entity_in_area(AC_ENTITY, bedroom.id)
    hass.states.async_set(AREA_TEMP_SENSOR, "21.0")
    devices = [TRV_ENTITY, AC_ENTITY]

    data = build_snapshot(hass, devices, muted_areas={bedroom.id})
    assert data.home_avg_temperature == 21.0
    assert data.readings[AC_ENTITY].area_temperature == 30.0
    assert bedroom_temp in data.tracked_entities

    everything = build_snapshot(hass, devices, muted_areas={bedroom.id, living_area})
    assert everything.home_avg_temperature == 25.5

    hass.states.async_set(AREA_TEMP_SENSOR, STATE_UNAVAILABLE)
    data = build_snapshot(hass, devices, muted_areas={bedroom.id})
    assert data.home_avg_temperature == 30.0


async def test_window_open_detected_from_area_binary_sensor(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
) -> None:
    """An open window/door binary sensor in the area flags the device."""
    register_entity_in_area(TRV_ENTITY, living_area)
    hass.states.async_set(TRV_ENTITY, "heat")
    hass.states.async_set(AREA_TEMP_SENSOR, "21.0")

    registry = er.async_get(hass)
    window = registry.async_get_or_create(
        "binary_sensor",
        "test",
        "u_window",
        suggested_object_id="living_window",
        original_device_class="window",
    )
    registry.async_update_entity(window.entity_id, area_id=living_area)

    hass.states.async_set(window.entity_id, "on")
    assert build_snapshot(hass, [TRV_ENTITY]).readings[TRV_ENTITY].window_open is True

    hass.states.async_set(window.entity_id, "off")
    assert build_snapshot(hass, [TRV_ENTITY]).readings[TRV_ENTITY].window_open is False


async def test_home_override_sensor_replaces_computed_average(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
) -> None:
    """User-provided home sensors override the computed mean and are tracked."""
    register_entity_in_area(TRV_ENTITY, living_area)
    hass.states.async_set(TRV_ENTITY, "heat")
    hass.states.async_set(AREA_TEMP_SENSOR, "20.0")
    hass.states.async_set(AREA_HUMIDITY_SENSOR, "50")
    hass.states.async_set("sensor.whole_home_temp", "23.5")

    data = build_snapshot(hass, [TRV_ENTITY], home_temp_sensor="sensor.whole_home_temp")

    assert data.home_avg_temperature == 23.5
    assert data.home_temp_source is HomeAvgSource.EXTERNAL
    # Humidity has no override: computed, from the area sensor.
    assert data.home_avg_humidity == 50.0
    assert data.home_humidity_source is HomeAvgSource.COMPUTED
    # The override is tracked so its state changes re-trigger the update.
    assert "sensor.whole_home_temp" in data.tracked_entities
    # Per-device readings still come from the *area* sensor, not the override.
    assert data.readings[TRV_ENTITY].area_temperature == 20.0


async def test_unusable_home_override_falls_back_to_computed(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
) -> None:
    """An unavailable/stale override falls back to the computed mean."""
    register_entity_in_area(TRV_ENTITY, living_area)
    hass.states.async_set(TRV_ENTITY, "heat")
    hass.states.async_set(AREA_TEMP_SENSOR, "20.0")
    hass.states.async_set("sensor.whole_home_temp", STATE_UNAVAILABLE)

    data = build_snapshot(hass, [TRV_ENTITY], home_temp_sensor="sensor.whole_home_temp")

    assert data.home_avg_temperature == 20.0
    assert data.home_temp_source is HomeAvgSource.FALLBACK


async def test_stale_home_override_falls_back_to_computed(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
) -> None:
    """The staleness guard applies to the override like any other sensor."""
    register_entity_in_area(TRV_ENTITY, living_area)
    hass.states.async_set(TRV_ENTITY, "heat")
    hass.states.async_set(AREA_TEMP_SENSOR, "20.0")
    hass.states.async_set("sensor.whole_home_temp", "30.0")

    later = dt_util.utcnow() + timedelta(hours=2)
    data = build_snapshot(
        hass,
        [TRV_ENTITY],
        home_temp_sensor="sensor.whole_home_temp",
        max_age_seconds=3600.0,
        now=later,
    )

    # Both the area sensor and the override are older than the cutoff: the
    # override is flagged stale and the computed mean is empty too.
    assert data.home_avg_temperature is None
    assert data.home_temp_source is HomeAvgSource.FALLBACK
    assert "sensor.whole_home_temp" in data.stale_sensors


def _device_in_area(hass: HomeAssistant, area_id: str) -> str:
    """Create a registry device assigned to ``area_id`` and return its id.

    The device-registry helpers require a real config entry to attach to.
    """
    entry = MockConfigEntry(domain="test")
    entry.add_to_hass(hass)
    device_reg = dr.async_get(hass)
    device = device_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={("test", f"dev_{area_id}")},
    )
    device_reg.async_update_device(device.id, area_id=area_id)
    return device.id


async def test_entity_inherits_its_devices_area(
    hass: HomeAssistant, living_area: str
) -> None:
    """An entity with no own area resolves through its device's area.

    This is the *common* real-world topology: TRVs usually carry the area
    assignment on the device, and the climate entity inherits it.
    """
    device_id = _device_in_area(hass, living_area)
    er.async_get(hass).async_get_or_create(
        "climate",
        "test",
        "u_trv_on_device",
        suggested_object_id="trv_1",
        device_id=device_id,
    )
    hass.states.async_set(TRV_ENTITY, "heat")

    reading = build_snapshot(hass, [TRV_ENTITY]).readings[TRV_ENTITY]
    assert reading.area_id == living_area
    assert reading.area_temperature_sensor == AREA_TEMP_SENSOR
    assert reading.area_temperature == 21.0  # the living_area fixture's value


async def test_window_sensor_on_a_device_in_the_area_is_found(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
) -> None:
    """A window sensor attached at device level still guards the area.

    Zigbee door/window sensors typically have the area on their *device*;
    the binary_sensor entity itself carries no area of its own.
    """
    register_entity_in_area(TRV_ENTITY, living_area)
    hass.states.async_set(TRV_ENTITY, "heat")

    device_id = _device_in_area(hass, living_area)
    window = er.async_get(hass).async_get_or_create(
        "binary_sensor",
        "test",
        "u_device_window",
        suggested_object_id="device_window",
        device_id=device_id,
        original_device_class="window",
    )
    hass.states.async_set(window.entity_id, "on")

    assert build_snapshot(hass, [TRV_ENTITY]).readings[TRV_ENTITY].window_open is True


async def test_entity_with_a_deleted_area_resolves_no_sensors(
    hass: HomeAssistant,
) -> None:
    """An area id that no longer exists in the registry yields no sensors.

    Deleting an area doesn't reload the entry, so a snapshot can race the
    registry cleanup and see a dangling area id.
    """
    registry = er.async_get(hass)
    entry = registry.async_get_or_create(
        "climate", "test", "u_ghost_area", suggested_object_id="trv_1"
    )
    areas = ar.async_get(hass)
    ghost = areas.async_create("Ghost Area")
    registry.async_update_entity(entry.entity_id, area_id=ghost.id)
    # Not async_delete: it also clears the entity's area id, which hides the race.
    del areas.areas[ghost.id]
    hass.states.async_set(TRV_ENTITY, "heat")

    reading = build_snapshot(hass, [TRV_ENTITY]).readings[TRV_ENTITY]
    assert reading.area_id == ghost.id
    assert reading.area_temperature_sensor is None
    assert reading.area_temperature is None


async def test_non_finite_sensor_reading_is_dropped(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
) -> None:
    """A sensor reporting 'nan' is treated as missing, not averaged.

    float("nan") parses without raising, so without the finiteness guard a
    single such reading would silently poison the home average (NaN compares
    False against everything, freezing control).
    """
    register_entity_in_area(TRV_ENTITY, living_area)
    hass.states.async_set(TRV_ENTITY, "heat")
    hass.states.async_set(AREA_TEMP_SENSOR, "nan")

    data = build_snapshot(hass, [TRV_ENTITY])
    assert data.readings[TRV_ENTITY].area_temperature is None
    assert data.home_avg_temperature is None


async def test_truncated_reading_keeps_the_last_decimal_value(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    area_sensor_model: Callable[[str], None],
) -> None:
    """20.97 repeated as 20 must not start heating; a real change must pass."""
    register_entity_in_area(TRV_ENTITY, living_area)
    area_sensor_model(FP300)
    hass.states.async_set(TRV_ENTITY, "heat")
    memory: dict[str, float] = {}

    def _read(state: str) -> float | None:
        hass.states.async_set(AREA_TEMP_SENSOR, state)
        data = build_snapshot(hass, [TRV_ENTITY], last_decimal=memory)
        return data.readings[TRV_ENTITY].area_temperature

    assert _read("20") == 20.0  # nothing to compare with yet
    assert _read("20.97") == 20.97
    assert _read("20") == 20.97
    assert _read("20.92") == 20.92
    assert _read("18") == 18.0  # too far away to be a cut-off value
    assert _read("20") == 20.0


@pytest.mark.parametrize(
    ("previous", "cut_off", "expected"),
    [
        ("21.01", "20", 20.99),
        ("22.09", "21", 21.99),
        ("20.97", "21", 21.0),
        ("0.4", "0", 0.4),
        ("-0.4", "0", -0.4),
        ("-2.3", "-1", -1.99),
        ("-0.5", "-1", -1.0),
    ],
)
async def test_truncated_reading_ahead_of_the_full_value(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    area_sensor_model: Callable[[str], None],
    previous: str,
    cut_off: str,
    expected: float,
) -> None:
    """The FP300 sends 20 about 0.1 s before 20.82, when 21.01 came before."""
    register_entity_in_area(TRV_ENTITY, living_area)
    area_sensor_model(FP300)
    hass.states.async_set(TRV_ENTITY, "heat")
    memory: dict[str, float] = {}
    for state in (previous, cut_off):
        hass.states.async_set(AREA_TEMP_SENSOR, state)
        data = build_snapshot(hass, [TRV_ENTITY], last_decimal=memory)
    assert data.readings[TRV_ENTITY].area_temperature == pytest.approx(expected)


@pytest.mark.parametrize("model", [None, "Temperature and humidity sensor T1"])
async def test_whole_number_from_another_sensor_is_not_changed(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    area_sensor_model: Callable[[str], None],
    model: str | None,
) -> None:
    """A sensor with 0.5 steps really is at 20.0 after 20.5."""
    register_entity_in_area(TRV_ENTITY, living_area)
    if model is not None:
        area_sensor_model(model)
    hass.states.async_set(TRV_ENTITY, "heat")
    memory: dict[str, float] = {}
    for state in ("20.5", "20.0", "21.5", "20.0"):
        hass.states.async_set(AREA_TEMP_SENSOR, state)
        data = build_snapshot(hass, [TRV_ENTITY], last_decimal=memory)
        assert data.readings[TRV_ENTITY].area_temperature == float(state)
    assert memory == {}

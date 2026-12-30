"""Per-area comfort band offset: an offset number per area biases that area."""

from __future__ import annotations

from collections.abc import Callable

from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_mock_service,
)

from tests.conftest import AREA_TEMP_SENSOR, TRV_ENTITY
from tests.ha.helpers import TRV_ATTRS, refresh, set_desired_preset


async def test_area_offset_number_created_per_area(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """A managed area gets exactly one band-offset number, defaulting to 0."""
    cid = init_integration.entry_id
    offset = entity_id_for("number", f"{cid}_area_offset_{living_area}")
    state = hass.states.get(offset)
    assert state is not None
    assert float(state.state) == 0.0


async def test_positive_offset_makes_area_heat(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """Raising an area's offset starts heating a room that was in band."""
    cid = init_integration.entry_id
    climate = entity_id_for("climate", cid)
    offset = entity_id_for("number", f"{cid}_area_offset_{living_area}")

    # Exact thresholds: drop the comfort transform so the band edges are literal.
    await hass.services.async_call(
        "switch",
        "turn_off",
        {ATTR_ENTITY_ID: entity_id_for("switch", f"{cid}_comfort_index_targeting")},
        blocking=True,
    )
    await hass.services.async_call(
        "climate",
        "set_hvac_mode",
        {ATTR_ENTITY_ID: climate, "hvac_mode": "heat_cool"},
        blocking=True,
    )

    # 21.0 sits inside the home band (heat edge 20.5) -> idle.
    hass.states.async_set(AREA_TEMP_SENSOR, "21.0", {"device_class": "temperature"})
    await refresh(hass, init_integration)
    assert hass.states.get(climate).attributes["hvac_action"] == "idle"

    # +3 offset pulls the perceived reading to 18.0 (< 20.5) -> heating.
    await hass.services.async_call(
        "number",
        "set_value",
        {ATTR_ENTITY_ID: offset, "value": 3.0},
        blocking=True,
    )
    await refresh(hass, init_integration)
    assert hass.states.get(climate).attributes["hvac_action"] == "heating"


async def test_negative_offset_stops_area_heating(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """A negative offset runs the room cooler, judged on its own reading."""
    cid = init_integration.entry_id
    climate = entity_id_for("climate", cid)
    offset = entity_id_for("number", f"{cid}_area_offset_{living_area}")
    for switch in ("comfort_index_targeting", "home_average_trigger"):
        await hass.services.async_call(
            "switch",
            "turn_off",
            {ATTR_ENTITY_ID: entity_id_for("switch", f"{cid}_{switch}")},
            blocking=True,
        )
    await hass.services.async_call(
        "climate",
        "set_hvac_mode",
        {ATTR_ENTITY_ID: climate, "hvac_mode": "heat_cool"},
        blocking=True,
    )
    hass.states.async_set(AREA_TEMP_SENSOR, "20.0", {"device_class": "temperature"})
    await refresh(hass, init_integration)
    assert hass.states.get(climate).attributes["hvac_action"] == "heating"

    await hass.services.async_call(
        "number",
        "set_value",
        {ATTR_ENTITY_ID: offset, "value": -2.0},
        blocking=True,
    )
    await refresh(hass, init_integration)
    assert hass.states.get(climate).attributes["hvac_action"] == "idle"


async def test_area_offset_is_a_slider(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """Phone number keypads have no minus key, so a text box blocks negatives."""
    cid = init_integration.entry_id
    state = hass.states.get(entity_id_for("number", f"{cid}_area_offset_{living_area}"))
    assert state.attributes["mode"] == "slider"
    assert state.attributes["min"] == -5.0


@pytest.mark.parametrize(("offset", "setpoint"), [(2.0, 23.0), (-2.0, 19.0)])
async def test_offset_shifts_the_device_setpoint(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
    offset: float,
    setpoint: float,
) -> None:
    """The TRV closes at its own setpoint, so that must move with the room band.

    Home heat edge 20.5 + 0.3 tolerance, shifted by the offset, rounded to a 0.5 step.
    """
    cid = init_integration.entry_id
    await hass.services.async_call(
        "switch",
        "turn_off",
        {ATTR_ENTITY_ID: entity_id_for("switch", f"{cid}_comfort_index_targeting")},
        blocking=True,
    )
    hass.states.async_set(TRV_ENTITY, "heat", {**TRV_ATTRS, "temperature": 10.0})
    hass.states.async_set(AREA_TEMP_SENSOR, "17.0", {"device_class": "temperature"})
    await hass.services.async_call(
        "number",
        "set_value",
        {
            ATTR_ENTITY_ID: entity_id_for("number", f"{cid}_area_offset_{living_area}"),
            "value": offset,
        },
        blocking=True,
    )
    set_temperature = async_mock_service(hass, "climate", "set_temperature")
    await set_desired_preset(hass, entity_id_for("climate", cid))
    await refresh(hass, init_integration)
    assert [
        c.data["temperature"]
        for c in set_temperature
        if TRV_ENTITY in c.data[ATTR_ENTITY_ID]
    ][-1] == setpoint

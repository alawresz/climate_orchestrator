"""The user's own TRV number values survive control, restarts and removal."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, ServiceCall, State
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    mock_restore_cache,
)

from custom_components.climate_orchestrator.const import CONF_TRVS
from tests.conftest import AREA_TEMP_SENSOR, TRV_ENTITY
from tests.ha.helpers import (
    refresh,
    select_calibration_mode,
    set_desired_preset,
    setup_trv_with_number,
)

VALVE = "number.trv_1_valve_opening_degree"
CLOSING = "number.trv_1_valve_closing_degree"
CALIBRATION = "number.trv_1_local_temperature_calibration"

type Written = list[tuple[str, float]]


def _record_writes(hass: HomeAssistant, calls: Written) -> None:
    """Record number writes and let them change the state.

    Call after setup, which registers the real service. Like Home Assistant,
    this drops a write to an unavailable entity without an error.
    """

    async def _set_value(call: ServiceCall) -> None:
        entity_id = call.data[ATTR_ENTITY_ID]
        state = hass.states.get(entity_id)
        if state is None or state.state == STATE_UNAVAILABLE:
            return
        calls.append((entity_id, call.data["value"]))
        hass.states.async_set(entity_id, str(call.data["value"]))

    hass.services.async_register("number", "set_value", _set_value)


@pytest.fixture
def written() -> Written:
    """The number writes, in order."""
    return []


def _add_number(hass: HomeAssistant, suffix: str, value: str) -> str:
    """Add another number to the TRV's device."""
    registry = er.async_get(hass)
    trv = registry.async_get(TRV_ENTITY)
    assert trv is not None
    number = registry.async_get_or_create(
        "number",
        "test",
        f"u_{suffix}",
        suggested_object_id=f"trv_1_{suffix}",
        device_id=trv.device_id,
    )
    hass.states.async_set(number.entity_id, value)
    return number.entity_id


@pytest.fixture
async def mpc_closed(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
    written: Written,
) -> MockConfigEntry:
    """A TRV with the user's limits 60/90 that MPC holds closed."""
    await setup_trv_with_number(hass, config_entry, living_area, number_value="60")
    _record_writes(hass, written)
    _add_number(hass, "valve_closing_degree", "90")
    hass.states.async_set(AREA_TEMP_SENSOR, "25.0")
    await select_calibration_mode(hass, config_entry.entry_id, "mpc")
    await set_desired_preset(hass, entity_id_for("climate", config_entry.entry_id))
    await refresh(hass, config_entry)
    assert written == [(VALVE, 0.0), (CLOSING, 100.0)]
    written.clear()
    return config_entry


async def test_removing_the_entry_restores_the_numbers(
    hass: HomeAssistant,
    mpc_closed: MockConfigEntry,
    written: Written,
    hass_storage: dict[str, Any],
) -> None:
    """Otherwise the TRV stays behind with its valve closed."""
    store = f"climate_orchestrator.{mpc_closed.entry_id}.trv_numbers"
    assert store in hass_storage
    await hass.config_entries.async_remove(mpc_closed.entry_id)
    await hass.async_block_till_done()
    assert written == [(VALVE, 60.0), (CLOSING, 90.0)]
    assert store not in hass_storage


async def test_removal_names_the_numbers_it_could_not_restore(
    hass: HomeAssistant,
    mpc_closed: MockConfigEntry,
    written: Written,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An offline TRV cannot be written; the user must know which one."""
    hass.states.async_set(VALVE, STATE_UNAVAILABLE)
    await hass.config_entries.async_remove(mpc_closed.entry_id)
    await hass.async_block_till_done()
    assert written == [(CLOSING, 90.0)]
    assert f"could not restore {VALVE};" in caplog.text


async def test_restart_in_mpc_keeps_the_saved_values(
    hass: HomeAssistant, mpc_closed: MockConfigEntry, written: Written
) -> None:
    """A restart must not move the valve, nor take 0% for the user's value."""
    await hass.config_entries.async_reload(mpc_closed.entry_id)
    await hass.async_block_till_done()
    await refresh(hass, mpc_closed)
    assert written == []

    await select_calibration_mode(hass, mpc_closed.entry_id, "target")
    await refresh(hass, mpc_closed)
    assert written == [(VALVE, 60.0), (CLOSING, 90.0)]


async def test_removing_a_trv_from_the_options_restores_it(
    hass: HomeAssistant, mpc_closed: MockConfigEntry, written: Written
) -> None:
    """Nothing controls that TRV any more, so nothing else would open it."""
    hass.config_entries.async_update_entry(mpc_closed, options={CONF_TRVS: []})
    await hass.async_block_till_done()
    await refresh(hass, mpc_closed)
    assert written == [(VALVE, 60.0), (CLOSING, 90.0)]


async def test_renamed_number_is_restored(
    hass: HomeAssistant, mpc_closed: MockConfigEntry, written: Written
) -> None:
    """A new entity id must not look like a number we never touched."""
    er.async_get(hass).async_update_entity(
        VALVE, new_entity_id="number.kitchen_valve_opening_degree"
    )
    hass.states.async_set("number.kitchen_valve_opening_degree", "0")
    await refresh(hass, mpc_closed)
    await select_calibration_mode(hass, mpc_closed.entry_id, "target")
    await refresh(hass, mpc_closed)
    assert ("number.kitchen_valve_opening_degree", 60.0) in written


async def test_offline_number_is_restored_when_it_returns(
    hass: HomeAssistant, mpc_closed: MockConfigEntry, written: Written
) -> None:
    """Home Assistant drops the write without an error while it is offline."""
    hass.states.async_set(VALVE, STATE_UNAVAILABLE)
    await select_calibration_mode(hass, mpc_closed.entry_id, "target")
    await refresh(hass, mpc_closed)
    assert written == [(CLOSING, 90.0)]

    hass.states.async_set(VALVE, "0")
    await refresh(hass, mpc_closed)
    assert written[1:] == [(VALVE, 60.0)]


async def test_unreadable_number_is_not_written(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """A value we cannot read is a value we cannot give back."""
    calls: list[str] = []

    async def _set_value(call: ServiceCall) -> None:
        calls.append(call.data[ATTR_ENTITY_ID])

    coordinator = await setup_trv_with_number(
        hass, config_entry, living_area, number_value="unknown"
    )
    hass.services.async_register("number", "set_value", _set_value)
    hass.states.async_set(AREA_TEMP_SENSOR, "25.0")
    await select_calibration_mode(hass, config_entry.entry_id, "mpc")
    await set_desired_preset(hass, entity_id_for("climate", config_entry.entry_id))
    await refresh(hass, config_entry)
    assert await coordinator.async_run_valve_maintenance(dwell=0)
    assert calls == []


@pytest.mark.parametrize(
    ("mode", "opening", "closing", "expected"),
    [
        # 0.33.3 and later wrote both limits.
        ("mpc", "0", "100", [(VALVE, 100.0), (CLOSING, 100.0)]),
        # Earlier releases wrote only the opening, so 42 is the user's.
        ("mpc", "0", "42", [(VALVE, 100.0), (CLOSING, 42.0)]),
        ("offset", "60", "90", [(CALIBRATION, 0.0)]),
    ],
)
async def test_upgrade_does_not_take_our_own_writes_for_the_users(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
    hass_storage: dict[str, Any],
    written: Written,
    mode: str,
    opening: str,
    closing: str,
    expected: Written,
) -> None:
    """Giving back a closed MPC valve would leave a TRV that cannot heat."""
    cid = config_entry.entry_id
    await setup_trv_with_number(hass, config_entry, living_area, number_value=opening)
    _record_writes(hass, written)
    _add_number(hass, "valve_closing_degree", closing)
    _add_number(hass, "local_temperature_calibration", "8.5")
    hass.states.async_set(AREA_TEMP_SENSOR, "25.0")
    await hass.config_entries.async_unload(cid)
    del hass_storage[f"climate_orchestrator.{cid}.trv_numbers"]

    mock_restore_cache(
        hass, [State(entity_id_for("select", f"{cid}_calibration_mode"), mode)]
    )
    await hass.config_entries.async_setup(cid)
    await hass.async_block_till_done()
    await set_desired_preset(hass, entity_id_for("climate", cid))
    await refresh(hass, config_entry)
    written.clear()
    await select_calibration_mode(hass, cid, "target")
    await refresh(hass, config_entry)
    assert written == expected


async def test_upgrade_waits_until_both_limits_are_readable(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
    hass_storage: dict[str, Any],
    written: Written,
) -> None:
    """Writing earlier would save our own 0% as the user's opening."""
    cid = config_entry.entry_id
    await setup_trv_with_number(hass, config_entry, living_area, number_value="0")
    _record_writes(hass, written)
    _add_number(hass, "valve_closing_degree", STATE_UNAVAILABLE)
    hass.states.async_set(AREA_TEMP_SENSOR, "17.0")
    await hass.config_entries.async_unload(cid)
    del hass_storage[f"climate_orchestrator.{cid}.trv_numbers"]
    mock_restore_cache(
        hass, [State(entity_id_for("select", f"{cid}_calibration_mode"), "mpc")]
    )
    await hass.config_entries.async_setup(cid)
    await hass.async_block_till_done()
    await set_desired_preset(hass, entity_id_for("climate", cid))
    await refresh(hass, config_entry)
    assert written == []

    hass.states.async_set(CLOSING, "100")
    await refresh(hass, config_entry)
    assert written == [(VALVE, 100.0), (CLOSING, 0.0)]
    written.clear()
    await select_calibration_mode(hass, cid, "target")
    await refresh(hass, config_entry)
    assert written == [(VALVE, 100.0), (CLOSING, 100.0)]

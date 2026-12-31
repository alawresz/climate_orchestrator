"""Tests for MPC/offset calibration driving a TRV's valve number."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from unittest.mock import patch

from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_mock_service,
)

from custom_components.climate_orchestrator.control.comfort import (
    effective_temperature,
)
from custom_components.climate_orchestrator.control.hysteresis import Demand
from custom_components.climate_orchestrator.control.mpc.controller import MpcController
from custom_components.climate_orchestrator.coordinator import SmartClimateCoordinator
from tests.conftest import (
    AC_ENTITY,
    AREA_HUMIDITY_SENSOR,
    AREA_TEMP_SENSOR,
    TRV_ENTITY,
)
from tests.ha.helpers import (
    expire_offset_interval,
    expire_persist_limiter,
    has_runtime,
    maintenance_clock,
    mpc_payload,
    mpc_store,
    refresh,
    rmot,
    runtime,
    select_calibration_mode,
    set_desired_preset,
    set_maintenance_clock,
    set_rmot,
    setup_trv_with_number,
    state_payload,
    state_store,
)

VALVE_NUMBER = "number.trv_1_valve_opening_degree"
CLOSING_NUMBER = "number.trv_1_valve_closing_degree"
CALIBRATION_NUMBER = "number.trv_1_local_temperature_calibration"
# The TRV reports its own (low) internal reading alongside the room sensor.
_TRV_ATTRS = {"current_temperature": 18.0, "temperature": 21.0}


async def _engage_mpc_heating(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_id_for: Callable[[str, str], str],
) -> SmartClimateCoordinator:
    """Switch to MPC, then turn the system on into a cold room and recompute."""
    cid = config_entry.entry_id
    await select_calibration_mode(hass, cid, "mpc")
    await set_desired_preset(hass, entity_id_for("climate", cid))
    hass.states.async_set(AREA_TEMP_SENSOR, "17.0")
    coordinator: SmartClimateCoordinator = config_entry.runtime_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    return coordinator


async def test_mpc_mode_writes_valve_number(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """In MPC mode a heating TRV gets its valve opening written."""
    await setup_trv_with_number(hass, config_entry, living_area, trv_attrs=_TRV_ATTRS)
    set_value = async_mock_service(hass, "number", "set_value")
    await _engage_mpc_heating(hass, config_entry, entity_id_for)
    assert any(call.data[ATTR_ENTITY_ID] == VALVE_NUMBER for call in set_value)


async def _add_closing_number(hass: HomeAssistant, value: str) -> None:
    """Give the TRV the TRVZB's second limit."""
    registry = er.async_get(hass)
    trv = registry.async_get(TRV_ENTITY)
    assert trv is not None
    registry.async_get_or_create(
        "number",
        "test",
        "u_valve_closing_degree",
        suggested_object_id="trv_1_valve_closing_degree",
        device_id=trv.device_id,
    )
    hass.states.async_set(CLOSING_NUMBER, value)


def _emulate_numbers(hass: HomeAssistant) -> list[tuple[str, float]]:
    """Let number writes change the state, as a real TRV does."""
    written: list[tuple[str, float]] = []

    async def _set_value(call: ServiceCall) -> None:
        written.append((call.data[ATTR_ENTITY_ID], call.data["value"]))
        hass.states.async_set(call.data[ATTR_ENTITY_ID], str(call.data["value"]))

    hass.services.async_register("number", "set_value", _set_value)
    return written


@pytest.mark.parametrize(("room", "opening"), [("17.0", 100.0), ("25.0", 0.0)])
async def test_mpc_sets_both_valve_limits(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
    room: str,
    opening: float,
) -> None:
    """Opening alone leaves a TRV with closing 0 fully open at 0%."""
    await setup_trv_with_number(
        hass, config_entry, living_area, number_value="50", trv_attrs=_TRV_ATTRS
    )
    await _add_closing_number(hass, "42")
    set_value = async_mock_service(hass, "number", "set_value")
    hass.states.async_set(AREA_TEMP_SENSOR, room)
    cid = config_entry.entry_id
    await select_calibration_mode(hass, cid, "mpc")
    await set_desired_preset(hass, entity_id_for("climate", cid))
    await refresh(hass, config_entry)
    last = {c.data[ATTR_ENTITY_ID]: c.data["value"] for c in set_value}
    assert last == {VALVE_NUMBER: opening, CLOSING_NUMBER: 100.0 - opening}


async def test_mpc_writes_whole_percents(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """The TRV truncates 22.9 to 22, which then looks like a change each cycle."""
    await setup_trv_with_number(hass, config_entry, living_area, trv_attrs=_TRV_ATTRS)
    set_value = async_mock_service(hass, "number", "set_value")
    with patch(
        "custom_components.climate_orchestrator.control.mpc.controller"
        ".preconditioned_valve_pct",
        return_value=22.9,
    ):
        await _engage_mpc_heating(hass, config_entry, entity_id_for)
    assert set_value
    assert {c.data["value"] for c in set_value} == {23.0}


@pytest.mark.parametrize("mode", ["mpc", "target"])
async def test_leaving_offset_mode_restores_the_calibration(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
    mode: str,
) -> None:
    """A stale +8.5 makes a cold TRV read 29.5; the user's -2 must come back."""
    await _setup_offset_heating(hass, config_entry, living_area)
    written = _emulate_calibrated_trv(hass, raw=22.0, offset=-2.0)
    await set_desired_preset(hass, entity_id_for("climate", config_entry.entry_id))
    await refresh(hass, config_entry)
    await select_calibration_mode(hass, config_entry.entry_id, mode)
    await refresh(hass, config_entry)
    assert written == [-5.0, -2.0]


@pytest.mark.parametrize("humidity", ["42", "75"])
@pytest.mark.parametrize("comfort", [True, False])
async def test_mpc_aims_where_the_engine_stops(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
    humidity: str,
    comfort: bool,
) -> None:
    """A valve shut at 20.3 leaves a dry room, which feels like 20.0, heating."""
    coordinator = await setup_trv_with_number(
        hass, config_entry, living_area, trv_attrs=_TRV_ATTRS
    )
    async_mock_service(hass, "number", "set_value")
    cid = config_entry.entry_id
    switch = entity_id_for("switch", f"{cid}_comfort_index_targeting")
    await hass.services.async_call(
        "switch",
        "turn_on" if comfort else "turn_off",
        {ATTR_ENTITY_ID: switch},
        blocking=True,
    )
    await select_calibration_mode(hass, cid, "mpc")
    await set_desired_preset(hass, entity_id_for("climate", cid))
    hass.states.async_set(AREA_HUMIDITY_SENSOR, humidity)
    hass.states.async_set(AREA_TEMP_SENSOR, "17.0")
    with patch(
        "custom_components.climate_orchestrator.control.mpc.controller"
        ".preconditioned_valve_pct",
        return_value=50.0,
    ) as optimise:
        await refresh(hass, config_entry)
    target = optimise.call_args.kwargs["target"]

    # Just below MPC's target the engine still wants heat; just above, it stops.
    for room, demand in ((target - 0.05, Demand.HEAT), (target + 0.05, Demand.IDLE)):
        hass.states.async_set(AREA_TEMP_SENSOR, f"{room:.2f}")
        await refresh(hass, config_entry)
        assert coordinator.last_decisions[TRV_ENTITY].demand is demand


async def test_mpc_aims_at_the_offset_band(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """A room at 22.0 with a +3 offset is cold, so MPC must open the valve."""
    await setup_trv_with_number(hass, config_entry, living_area, trv_attrs=_TRV_ATTRS)
    set_value = async_mock_service(hass, "number", "set_value")
    cid = config_entry.entry_id
    hass.states.async_set(
        entity_id_for("number", f"{cid}_area_offset_{living_area}"), "3.0"
    )
    await select_calibration_mode(hass, cid, "mpc")
    await set_desired_preset(hass, entity_id_for("climate", cid))
    hass.states.async_set(AREA_TEMP_SENSOR, "22.0")
    await refresh(hass, config_entry)
    written = [
        c.data["value"] for c in set_value if c.data[ATTR_ENTITY_ID] == VALVE_NUMBER
    ]
    assert written
    assert written[-1] > 0.0


async def test_mpc_closes_valve_when_not_heating(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """In MPC mode a non-heating TRV is driven fully shut (valve -> 0)."""
    await setup_trv_with_number(hass, config_entry, living_area, trv_attrs=_TRV_ATTRS)
    # Pretend the valve was left open from an earlier heating run.
    hass.states.async_set(VALVE_NUMBER, "80")
    set_value = async_mock_service(hass, "number", "set_value")

    cid = config_entry.entry_id
    await select_calibration_mode(hass, cid, "mpc")
    # A warm room -> the heater idles (it can't cool), so the valve must close.
    await set_desired_preset(hass, entity_id_for("climate", cid))
    hass.states.async_set(AREA_TEMP_SENSOR, "25.0")
    coordinator: SmartClimateCoordinator = config_entry.runtime_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    written = [
        c.data["value"] for c in set_value if c.data[ATTR_ENTITY_ID] == VALVE_NUMBER
    ]
    assert 0.0 in written


async def test_mpc_diagnostic_sensors_reflect_learned_state(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """Once a controller exists, the status moves and the model rides as attrs."""
    await setup_trv_with_number(hass, config_entry, living_area, trv_attrs=_TRV_ATTRS)
    async_mock_service(hass, "number", "set_value")
    await _engage_mpc_heating(hass, config_entry, entity_id_for)

    cid = config_entry.entry_id
    status = hass.states.get(
        entity_id_for("sensor", f"{cid}_{TRV_ENTITY}_mpc_learning_status")
    )
    assert status.state in ("learning", "ready")
    assert status.attributes["heating_gain"] >= 0.0
    assert status.attributes["heat_loss"] >= 0.0
    # A fresh controller's first observation only anchors the model; the first
    # (dt, temp -> next_temp) sample pair lands on the *next* cycle.
    assert status.attributes["samples"] >= 0


async def test_mpc_state_is_persisted(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """A controller is created and its state is serialisable for persistence."""
    await setup_trv_with_number(hass, config_entry, living_area, trv_attrs=_TRV_ATTRS)
    async_mock_service(hass, "number", "set_value")
    coordinator = await _engage_mpc_heating(hass, config_entry, entity_id_for)

    persisted = mpc_payload(coordinator)
    assert TRV_ENTITY in persisted
    assert "gain" in persisted[TRV_ENTITY]


async def test_offset_mode_writes_calibration_number(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """In offset mode a heating TRV gets its local-calibration number written.

    The offset feeds the TRV the room temperature: ``area - TRV's own reading``.
    """
    await setup_trv_with_number(
        hass,
        config_entry,
        living_area,
        number_suffix="local_temperature_calibration",
        trv_attrs={"current_temperature": 18.0},
    )

    hass.states.async_set(AREA_HUMIDITY_SENSOR, "unavailable")
    set_value = async_mock_service(hass, "number", "set_value")
    cid = config_entry.entry_id
    await select_calibration_mode(hass, cid, "offset")
    await set_desired_preset(hass, entity_id_for("climate", cid))
    hass.states.async_set(AREA_TEMP_SENSOR, "17.0")
    coordinator: SmartClimateCoordinator = config_entry.runtime_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    written = [
        c.data["value"]
        for c in set_value
        if c.data[ATTR_ENTITY_ID] == CALIBRATION_NUMBER
    ]
    assert written  # the calibration number was written while heating
    # area 17.0 - TRV's own 18.0 = -1.0
    assert written[-1] == pytest.approx(-1.0, abs=0.01)


def _emulate_calibrated_trv(
    hass: HomeAssistant, *, raw: float, offset: float = 0.0, echo: bool = True
) -> list[float]:
    """Emulate TRV firmware that adds its calibration to the reported reading.

    With ``echo`` off the number updates but the climate reading stays stale,
    like a battery TRV that has not sent a new report yet.
    """
    written: list[float] = []

    def _report(value: float) -> None:
        state = hass.states.get(TRV_ENTITY)
        hass.states.async_set(
            TRV_ENTITY,
            state.state,
            {**state.attributes, "current_temperature": round(raw + value, 1)},
        )

    async def _set_value(call: ServiceCall) -> None:
        if call.data[ATTR_ENTITY_ID] != CALIBRATION_NUMBER:
            return
        written.append(call.data["value"])
        hass.states.async_set(CALIBRATION_NUMBER, str(call.data["value"]))
        if echo:
            _report(call.data["value"])

    hass.services.async_register("number", "set_value", _set_value)
    hass.states.async_set(CALIBRATION_NUMBER, str(offset))
    _report(offset)
    return written


async def _setup_offset_heating(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    living_area: str,
) -> SmartClimateCoordinator:
    """Set up an offset-mode TRV in a cold room (17.0) with the system on.

    Without a humidity reading, the room feels like its sensor value.
    """
    coordinator = await setup_trv_with_number(
        hass,
        config_entry,
        living_area,
        number_suffix="local_temperature_calibration",
        trv_attrs={"current_temperature": 22.0},
    )
    hass.states.async_set(AREA_TEMP_SENSOR, "17.0")
    hass.states.async_set(AREA_HUMIDITY_SENSOR, "unavailable")
    await select_calibration_mode(hass, config_entry.entry_id, "offset")
    return coordinator


async def test_offset_mode_settles_after_one_write(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """The TRV's reading already includes its calibration: write once, then hold.

    Ignoring the active calibration flips it between the correction and zero
    on every cycle, and each flip moves the valve motor.
    """
    await _setup_offset_heating(hass, config_entry, living_area)
    written = _emulate_calibrated_trv(hass, raw=22.0)
    await set_desired_preset(hass, entity_id_for("climate", config_entry.entry_id))
    for _ in range(6):
        await refresh(hass, config_entry)
    assert written == [-5.0]


async def test_offset_mode_feeds_the_feels_like_temperature(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """In a dry room the TRV must not reach its setpoint before the engine does."""
    await _setup_offset_heating(hass, config_entry, living_area)
    hass.states.async_set(AREA_HUMIDITY_SENSOR, "30")
    written = _emulate_calibrated_trv(hass, raw=22.0)
    await set_desired_preset(hass, entity_id_for("climate", config_entry.entry_id))
    await refresh(hass, config_entry)
    settings = config_entry.runtime_data.current_settings()
    feels_like = effective_temperature(
        17.0, 30.0, influence=settings.comfort_humidity_influence
    )
    assert feels_like < 16.5
    assert hass.states.get(TRV_ENTITY).attributes[
        "current_temperature"
    ] == pytest.approx(feels_like, abs=0.1)

    # A small humidity change stays below the write limit, to save the battery.
    hass.states.async_set(AREA_HUMIDITY_SENSOR, "33")
    await refresh(hass, config_entry)
    assert len(written) == 1


@pytest.mark.parametrize(("room", "expected"), [("17.4", []), ("17.6", [-4.4])])
async def test_offset_mode_ignores_small_drift(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
    room: str,
    expected: list[float],
) -> None:
    """Drift under half a degree is not worth a radio write and a valve move."""
    await _setup_offset_heating(hass, config_entry, living_area)
    written = _emulate_calibrated_trv(hass, raw=22.0, offset=-5.0)
    hass.states.async_set(AREA_TEMP_SENSOR, room)
    await set_desired_preset(hass, entity_id_for("climate", config_entry.entry_id))
    await refresh(hass, config_entry)
    assert written == expected


async def test_offset_mode_rate_limits_and_waits_for_a_fresh_reading(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """A second correction needs both the interval and a new TRV reading.

    Correcting again from the pre-write reading would add the same error a
    second time and wind the calibration up to its limit.
    """
    coordinator = await _setup_offset_heating(hass, config_entry, living_area)
    written = _emulate_calibrated_trv(hass, raw=22.0, echo=False)
    await set_desired_preset(hass, entity_id_for("climate", config_entry.entry_id))
    await refresh(hass, config_entry)
    assert written == [-5.0]

    # Interval over, but the TRV still shows the pre-write 22.0.
    expire_offset_interval(coordinator, TRV_ENTITY)
    await refresh(hass, config_entry)
    assert written == [-5.0]

    # The radiator warmed the TRV by 2 degrees: raw 24.0, calibrated 19.0.
    state = hass.states.get(TRV_ENTITY)
    hass.states.async_set(
        TRV_ENTITY, state.state, {**state.attributes, "current_temperature": 19.0}
    )
    await refresh(hass, config_entry)
    assert written == [-5.0, -7.0]


@pytest.mark.parametrize("mode", ["offset", "target"])
async def test_leaving_mpc_restores_both_valve_limits(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
    mode: str,
) -> None:
    """The user's own limits come back, once, whether the room heats or not."""
    coordinator = await setup_trv_with_number(
        hass, config_entry, living_area, number_value="60", trv_attrs=_TRV_ATTRS
    )
    await _add_closing_number(hass, "90")
    written = _emulate_numbers(hass)
    hass.states.async_set(AREA_TEMP_SENSOR, "25.0")
    cid = config_entry.entry_id
    await select_calibration_mode(hass, cid, "mpc")
    await set_desired_preset(hass, entity_id_for("climate", cid))
    await refresh(hass, config_entry)
    assert written == [(VALVE_NUMBER, 0.0), (CLOSING_NUMBER, 100.0)]
    written.clear()

    await select_calibration_mode(hass, cid, mode)
    await refresh(hass, config_entry)
    await refresh(hass, config_entry)
    assert written == [(VALVE_NUMBER, 60.0), (CLOSING_NUMBER, 90.0)]
    assert coordinator.valve_position(TRV_ENTITY) is None


async def test_valve_limit_is_left_alone_without_mpc(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """A valve MPC never drove may hold a limit the user set on purpose."""
    await setup_trv_with_number(
        hass, config_entry, living_area, number_value="60", trv_attrs=_TRV_ATTRS
    )
    set_value = async_mock_service(hass, "number", "set_value")
    hass.states.async_set(AREA_TEMP_SENSOR, "17.0")
    await set_desired_preset(hass, entity_id_for("climate", config_entry.entry_id))
    await refresh(hass, config_entry)
    assert not set_value


async def test_persisted_state_restored_on_load(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """A fresh coordinator restores MPC + maintenance/rmot/bias/demand state."""
    config_entry.add_to_hass(hass)
    saver = SmartClimateCoordinator(hass, config_entry)
    runtime(saver, TRV_ENTITY).mpc = MpcController()
    set_maintenance_clock(saver, 12345.0)
    set_rmot(saver, 18.5)
    runtime(saver, AC_ENTITY).ac_bias_integral = 1.25
    runtime(saver, TRV_ENTITY).demand = Demand.HEAT
    await mpc_store(saver).async_save(mpc_payload(saver))
    await state_store(saver).async_save(state_payload(saver))

    fresh = SmartClimateCoordinator(hass, config_entry)
    await fresh.async_load_mpc()

    assert runtime(fresh, TRV_ENTITY).mpc is not None
    assert maintenance_clock(fresh) == 12345.0
    assert rmot(fresh) == 18.5
    assert runtime(fresh, AC_ENTITY).ac_bias_integral == 1.25
    assert runtime(fresh, TRV_ENTITY).demand is Demand.HEAT


async def test_mpc_module_is_imported_off_the_event_loop(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """The scipy-backed MPC module loads via the import executor, and is cached.

    Importing scipy walks site-packages (listdir/open/read_text) and imports
    submodules lazily — all blocking I/O. Done inline it trips Home Assistant's
    blocking-call detector during setup, so it must go through
    ``async_add_import_executor_job``.
    """
    config_entry.add_to_hass(hass)
    saver = SmartClimateCoordinator(hass, config_entry)
    runtime(saver, TRV_ENTITY).mpc = MpcController()
    await mpc_store(saver).async_save(mpc_payload(saver))

    fresh = SmartClimateCoordinator(hass, config_entry)
    with patch.object(
        hass, "async_add_import_executor_job", wraps=hass.async_add_import_executor_job
    ) as import_job:
        await fresh.async_load_mpc()
        assert import_job.call_count == 1
        # Second use reuses the cached module rather than re-importing.
        assert await fresh.calibration._async_mpc_module() is not None  # noqa: SLF001
        assert import_job.call_count == 1

    assert runtime(fresh, TRV_ENTITY).mpc is not None


async def test_offset_fallback_without_calibration_number(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """Offset mode without a discoverable calibration number degrades gracefully."""
    cid = init_integration.entry_id
    await select_calibration_mode(hass, cid, "offset")
    set_value = async_mock_service(hass, "number", "set_value")
    await set_desired_preset(hass, entity_id_for("climate", cid))
    hass.states.async_set(AREA_TEMP_SENSOR, "17.0")
    coordinator: SmartClimateCoordinator = init_integration.runtime_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    # No calibration number on the TRV's (absent) device -> no writes, no crash.
    assert not set_value
    assert hass.states.get(entity_id_for("climate", cid)).state != "unavailable"


async def test_mpc_fallback_without_valve_number(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """MPC mode without a discoverable valve number degrades gracefully."""
    cid = init_integration.entry_id
    await select_calibration_mode(hass, cid, "mpc")
    set_value = async_mock_service(hass, "number", "set_value")
    await set_desired_preset(hass, entity_id_for("climate", cid))
    hass.states.async_set(AREA_TEMP_SENSOR, "17.0")
    coordinator: SmartClimateCoordinator = init_integration.runtime_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    # No valve number on the TRV's (absent) device -> no valve writes, no crash.
    assert not [c for c in set_value if "valve" in c.data[ATTR_ENTITY_ID]]
    assert hass.states.get(entity_id_for("climate", cid)).state != "unavailable"


async def test_corrupt_persisted_mpc_state_does_not_break_load(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """A corrupt store entry is discarded (fresh learning), not a setup crash."""
    config_entry.add_to_hass(hass)
    saver = SmartClimateCoordinator(hass, config_entry)
    await mpc_store(saver).async_save(
        {TRV_ENTITY: {"gain": "garbage"}, AC_ENTITY: MpcController().to_dict()}
    )

    fresh = SmartClimateCoordinator(hass, config_entry)
    await fresh.async_load_mpc()

    assert runtime(fresh, TRV_ENTITY).mpc is None  # corrupt entry discarded
    assert runtime(fresh, AC_ENTITY).mpc is not None  # valid entry restored


async def test_persisted_state_for_unmanaged_devices_is_dropped(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Store keys for devices no longer in the config don't resurrect.

    The persist methods dump the runtime dict wholesale, so a stale key
    restored once would otherwise cycle store -> runtime -> store forever.
    """
    config_entry.add_to_hass(hass)
    saver = SmartClimateCoordinator(hass, config_entry)
    await mpc_store(saver).async_save(
        {
            TRV_ENTITY: MpcController().to_dict(),
            "climate.removed_trv": MpcController().to_dict(),
        }
    )
    await state_store(saver).async_save(
        {
            "last": 12345.0,
            "rmot": 18.5,
            "ac_bias_integral": {AC_ENTITY: 1.0, "climate.removed_ac": 2.0},
            "last_demand": {TRV_ENTITY: "heat", "climate.removed_trv": "heat"},
        }
    )

    fresh = SmartClimateCoordinator(hass, config_entry)
    await fresh.async_load_mpc()
    assert runtime(fresh, TRV_ENTITY).mpc is not None
    assert not has_runtime(fresh, "climate.removed_trv")
    assert not has_runtime(fresh, "climate.removed_ac")
    # The next persist no longer carries the stale keys.
    assert "climate.removed_trv" not in mpc_payload(fresh)
    assert "climate.removed_ac" not in state_payload(fresh)["ac_bias_integral"]


async def test_cut_off_reading_after_a_restart_does_not_heat(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    area_sensor_model: Callable[[str], None],
) -> None:
    """The first reading after a restart is often the cut-off one."""
    area_sensor_model("Presence sensor FP300")
    before: SmartClimateCoordinator = init_integration.runtime_data
    hass.states.async_set(AREA_TEMP_SENSOR, "21.38")
    await before.async_refresh()
    await hass.async_block_till_done()
    saved = state_payload(before)
    assert saved["last_decimal"][AREA_TEMP_SENSOR] == 21.38
    await state_store(before).async_save(saved)

    fresh = SmartClimateCoordinator(hass, init_integration)
    await fresh.async_load_mpc()
    hass.states.async_set(AREA_TEMP_SENSOR, "21")
    await fresh.async_refresh()
    assert fresh.data.readings[TRV_ENTITY].area_temperature == 21.38


async def test_learned_state_saves_are_rate_limited(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Slow-moving learned state is persisted at most every _PERSIST_INTERVAL.

    Saving "on change" would mean one flash write per cycle forever (rmot is
    a continuously-updated EMA) — SD-card wear on typical HA boxes.
    """
    coordinator: SmartClimateCoordinator = init_integration.runtime_data
    with patch.object(state_store(coordinator), "async_delay_save") as delay_save:
        # Setup's first cycle already scheduled a save: within the interval.
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert delay_save.call_count == 0

        # Interval elapsed but nothing changed -> still no write scheduled.
        expire_persist_limiter(coordinator)
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert delay_save.call_count == 0

        # Interval elapsed and the payload changed -> exactly one schedule.
        set_rmot(coordinator, 12.34)
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert delay_save.call_count == 1


async def test_learned_mpc_saves_are_rate_limited_and_deduped(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The MPC store gets the same flash-wear discipline as the slow state.

    A due interval with an unchanged payload must not schedule a rewrite of
    the same bytes.
    """
    coordinator: SmartClimateCoordinator = init_integration.runtime_data
    runtime(coordinator, TRV_ENTITY).mpc = MpcController()
    with patch.object(mpc_store(coordinator), "async_delay_save") as delay_save:
        # Interval elapsed and a learned controller exists -> one schedule.
        expire_persist_limiter(coordinator)
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert delay_save.call_count == 1

        # Due again but the learned state hasn't moved -> no redundant write.
        expire_persist_limiter(coordinator)
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert delay_save.call_count == 1


async def test_same_major_minor_drift_is_read_forward_compatibly(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    """A same-major payload with a different minor version loads as-is.

    Minor drift within the same schema major is forward-compatible by policy:
    the migrate hook passes the payload through and the loaders validate
    field-by-field anyway.
    """
    config_entry.add_to_hass(hass)
    key = f"climate_orchestrator.{config_entry.entry_id}.mpc"
    hass_storage[key] = {
        "version": 1,
        "minor_version": 2,
        "key": key,
        "data": {TRV_ENTITY: MpcController().to_dict()},
    }

    fresh = SmartClimateCoordinator(hass, config_entry)
    await fresh.async_load_mpc()
    assert runtime(fresh, TRV_ENTITY).mpc is not None  # not discarded


async def test_future_version_store_is_discarded_not_fatal(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    """A store written by a newer release (downgrade) must not break setup.

    ``Store`` raises ``UnsupportedStorageVersionError`` for a newer major —
    learned state is re-learnable, so it's discarded with a warning instead.
    """
    config_entry.add_to_hass(hass)
    for suffix in ("mpc", "maintenance"):
        key = f"climate_orchestrator.{config_entry.entry_id}.{suffix}"
        hass_storage[key] = {
            "version": 99,
            "minor_version": 1,
            "key": key,
            "data": {"schema": "from the future"},
        }

    fresh = SmartClimateCoordinator(hass, config_entry)
    await fresh.async_load_mpc()  # must not raise
    assert runtime(fresh, TRV_ENTITY).mpc is None
    assert maintenance_clock(fresh) is None


async def test_unknown_older_schema_migrates_to_empty(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    """An unrecognised *older* major is discarded by the migrate hook."""
    config_entry.add_to_hass(hass)
    key = f"climate_orchestrator.{config_entry.entry_id}.mpc"
    hass_storage[key] = {
        "version": 0,
        "minor_version": 1,
        "key": key,
        "data": {TRV_ENTITY: {"pre_release": True}},
    }

    fresh = SmartClimateCoordinator(hass, config_entry)
    await fresh.async_load_mpc()  # must not raise
    assert runtime(fresh, TRV_ENTITY).mpc is None

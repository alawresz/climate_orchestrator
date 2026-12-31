"""Tests for Home Assistant Context propagation into entities and service calls."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
from homeassistant.auth.models import User
from homeassistant.components.climate import (
    ATTR_FAN_MODE,
    ATTR_HVAC_MODE,
    ATTR_TARGET_TEMP_HIGH,
    ATTR_TARGET_TEMP_LOW,
    SERVICE_SET_FAN_MODE,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_TEMPERATURE,
)
from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
)
from homeassistant.const import ATTR_ENTITY_ID, STATE_OFF, STATE_ON
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_component import EntityComponent
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.climate_orchestrator.const import (
    CONF_AC_DRAIN_SENSOR,
    CONF_ACS,
    CONF_TRVS,
    DEFAULT_PRESETS,
    DEFAULT_TITLE,
    DOMAIN,
    EVENT_CLIMATE_ORCHESTRATOR,
    EVENT_TYPE_BOOST_ENDED,
    EVENT_TYPE_BOOST_STARTED,
    EVENT_TYPE_DRAIN_PAUSE_STARTED,
    EVENT_TYPE_WINDOW_PAUSE_STARTED,
    SERVICE_RESET_MPC_LEARNING,
    SERVICE_RUN_VALVE_MAINTENANCE,
)
from custom_components.climate_orchestrator.coordinator import SmartClimateCoordinator
from custom_components.climate_orchestrator.models import (
    DeviceReading,
    SmartClimateData,
)
from custom_components.climate_orchestrator.windows import WindowMonitor
from tests.conftest import AC_ENTITY, AREA_TEMP_SENSOR, TRV_ENTITY
from tests.ha.helpers import TRV_ATTRS


async def test_climate_service_call_propagates_context_to_sensors_and_devices(
    hass: HomeAssistant,
    hass_admin_user: User,
    init_integration: MockConfigEntry,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """Turning the Thermostat on attributes sensor updates and TRV writes to it."""
    cid = init_integration.entry_id
    climate_id = entity_id_for("climate", cid)
    action_id = entity_id_for("sensor", f"{cid}_{TRV_ENTITY}_device_action")
    reason_id = entity_id_for("sensor", f"{cid}_hvac_action_reason")

    hass.states.async_set(TRV_ENTITY, "off", TRV_ATTRS)
    hass.states.async_set(AREA_TEMP_SENSOR, "18.0", {"device_class": "temperature"})
    await hass.async_block_till_done()

    trv_calls = async_mock_service(hass, CLIMATE_DOMAIN, SERVICE_SET_TEMPERATURE)
    ctx = Context(user_id=hass_admin_user.id)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: climate_id, ATTR_HVAC_MODE: "heat_cool"},
        blocking=True,
        context=ctx,
    )
    await hass.async_block_till_done()

    action = hass.states.get(action_id)
    reason = hass.states.get(reason_id)
    assert action is not None
    assert action.state == "heating"
    assert reason is not None
    assert reason.state == "heating"
    assert action.context.id == ctx.id
    assert action.context.user_id == hass_admin_user.id
    assert reason.context.id == ctx.id
    assert any(
        c.data[ATTR_ENTITY_ID] == TRV_ENTITY and c.context.id == ctx.id
        for c in trv_calls
    )


async def test_sensor_state_change_propagates_context(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """A room temperature drop attributes the action and TRV write to the sensor."""
    cid = init_integration.entry_id
    climate_id = entity_id_for("climate", cid)
    action_id = entity_id_for("sensor", f"{cid}_{TRV_ENTITY}_device_action")
    reason_id = entity_id_for("sensor", f"{cid}_hvac_action_reason")

    hass.states.async_set(TRV_ENTITY, "off", TRV_ATTRS)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: climate_id, ATTR_HVAC_MODE: "heat_cool"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get(action_id).state == "idle"

    set_hvac = async_mock_service(hass, CLIMATE_DOMAIN, SERVICE_SET_HVAC_MODE)
    sensor_ctx = Context()
    hass.states.async_set(
        AREA_TEMP_SENSOR,
        "18.0",
        {"device_class": "temperature"},
        context=sensor_ctx,
    )
    await hass.async_block_till_done()

    action = hass.states.get(action_id)
    reason = hass.states.get(reason_id)
    assert action is not None
    assert action.state == "heating"
    assert reason is not None
    assert reason.state == "heating"
    assert action.context.id == sensor_ctx.id
    assert reason.context.id == sensor_ctx.id
    assert any(
        c.data[ATTR_ENTITY_ID] == TRV_ENTITY and c.context.id == sensor_ctx.id
        for c in set_hvac
    )


async def test_periodic_refresh_does_not_leak_previous_user_context(
    hass: HomeAssistant,
    hass_admin_user: User,
    init_integration: MockConfigEntry,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """A plain coordinator refresh right after a user call gets a fresh context."""
    cid = init_integration.entry_id
    climate_id = entity_id_for("climate", cid)
    action_id = entity_id_for("sensor", f"{cid}_{TRV_ENTITY}_device_action")
    coordinator: SmartClimateCoordinator = init_integration.runtime_data

    user_ctx = Context(user_id=hass_admin_user.id)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: climate_id, ATTR_HVAC_MODE: "heat_cool"},
        blocking=True,
        context=user_ctx,
    )
    await hass.async_block_till_done()
    assert hass.states.get(action_id).context.id == user_ctx.id

    # Immediate unattributed refresh (well within HA's 5s context expiry):
    # the coordinator must clear any prior context before writing state.
    with patch.object(coordinator, "device_action", return_value="heating"):
        await coordinator.async_refresh()
        await hass.async_block_till_done()

    action = hass.states.get(action_id)
    assert action is not None
    assert action.state == "heating"
    assert action.context.id != user_ctx.id
    assert action.context.user_id is None


async def test_config_entities_propagate_context(
    hass: HomeAssistant,
    hass_admin_user: User,
    init_integration: MockConfigEntry,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """Switch, number, and select changes propagate their service call context."""
    cid = init_integration.entry_id
    climate_id = entity_id_for("climate", cid)
    action_id = entity_id_for("sensor", f"{cid}_{TRV_ENTITY}_device_action")

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: climate_id, ATTR_HVAC_MODE: "heat_cool"},
        blocking=True,
    )
    await hass.async_block_till_done()

    # Raising the living-room band offset triggers heating under that call's context.
    num_ctx = Context(user_id=hass_admin_user.id)
    await hass.services.async_call(
        "number",
        "set_value",
        {
            ATTR_ENTITY_ID: entity_id_for("number", f"{cid}_area_offset_living_room"),
            "value": 2.0,
        },
        blocking=True,
        context=num_ctx,
    )
    await hass.async_block_till_done()
    assert hass.states.get(action_id).state == "heating"
    assert hass.states.get(action_id).context.id == num_ctx.id

    # Toggling comfort_index_targeting off changes current_temperature on the
    # climate entity (apparent -> dry-bulb 21.0) under the switch call's context.
    sw_ctx = Context(user_id=hass_admin_user.id)
    await hass.services.async_call(
        "switch",
        "turn_off",
        {ATTR_ENTITY_ID: entity_id_for("switch", f"{cid}_comfort_index_targeting")},
        blocking=True,
        context=sw_ctx,
    )
    await hass.async_block_till_done()
    assert hass.states.get(climate_id).context.id == sw_ctx.id

    # Switching calibration mode to MPC transitions mpc_learning_status -> learning
    # under the select call's context.
    mpc_status_id = entity_id_for("sensor", f"{cid}_{TRV_ENTITY}_mpc_learning_status")
    dev_entry = MockConfigEntry(domain="test")
    dev_entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=dev_entry.entry_id,
        identifiers={("test", "trv_sel_dev")},
    )
    ent_reg = er.async_get(hass)
    ent_reg.async_update_entity(TRV_ENTITY, device_id=device.id)
    valve = ent_reg.async_get_or_create(
        "number",
        "test",
        "trv_sel_valve",
        suggested_object_id="trv_1_valve_opening_degree",
        device_id=device.id,
    )
    hass.states.async_set(valve.entity_id, "100")

    sel_ctx = Context(user_id=hass_admin_user.id)
    await hass.services.async_call(
        "select",
        "select_option",
        {
            ATTR_ENTITY_ID: entity_id_for("select", f"{cid}_calibration_mode"),
            "option": "mpc",
        },
        blocking=True,
        context=sel_ctx,
    )
    await hass.async_block_till_done()
    assert hass.states.get(mpc_status_id).state == "learning"
    assert hass.states.get(mpc_status_id).context.id == sel_ctx.id


async def test_boost_start_propagates_context_and_timeout_clears_it(
    hass: HomeAssistant,
    hass_admin_user: User,
    init_integration: MockConfigEntry,
    entity_id_for: Callable[[str, str], str],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Starting boost attributes events/updates to the call; timer expiry does not."""
    cid = init_integration.entry_id
    climate_id = entity_id_for("climate", cid)
    events = async_capture_events(hass, EVENT_CLIMATE_ORCHESTRATOR)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: climate_id, ATTR_HVAC_MODE: "heat_cool"},
        blocking=True,
    )
    await hass.async_block_till_done()

    boost_ctx = Context(user_id=hass_admin_user.id)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        "set_preset_mode",
        {ATTR_ENTITY_ID: climate_id, "preset_mode": "boost"},
        blocking=True,
        context=boost_ctx,
    )
    await hass.async_block_till_done()

    started = [e for e in events if e.data["type"] == EVENT_TYPE_BOOST_STARTED]
    assert len(started) == 1
    assert started[0].context.id == boost_ctx.id

    # Advance past the 30-minute default boost duration.
    freezer.tick(timedelta(minutes=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    ended = [e for e in events if e.data["type"] == EVENT_TYPE_BOOST_ENDED]
    assert len(ended) == 1
    assert ended[0].context.id != boost_ctx.id
    assert hass.states.get(climate_id).context.id != boost_ctx.id


async def test_window_grace_recheck_preserves_opening_context(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Window pause after the grace delay keeps the window-open event's context."""
    cid = init_integration.entry_id
    climate_id = entity_id_for("climate", cid)
    action_id = entity_id_for("sensor", f"{cid}_{TRV_ENTITY}_device_action")
    ent_reg = er.async_get(hass)
    window_entry = ent_reg.async_get_or_create(
        "binary_sensor",
        "test",
        "u_living_window",
        suggested_object_id="living_window",
        original_device_class="window",
    )
    ent_reg.async_update_entity(window_entry.entity_id, area_id=living_area)
    window_sensor = window_entry.entity_id
    hass.states.async_set(window_sensor, STATE_OFF)
    hass.states.async_set(AREA_TEMP_SENSOR, "18.0", {"device_class": "temperature"})

    await hass.services.async_call(
        "number",
        "set_value",
        {
            ATTR_ENTITY_ID: entity_id_for("number", f"{cid}_window_open_delay"),
            "value": 1.0,
        },
        blocking=True,
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: climate_id, ATTR_HVAC_MODE: "heat_cool"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get(action_id).state == "heating"

    events = async_capture_events(hass, EVENT_CLIMATE_ORCHESTRATOR)
    window_ctx = Context()
    hass.states.async_set(
        window_sensor,
        STATE_ON,
        {"device_class": "window"},
        context=window_ctx,
    )
    # Step past the debouncer cooldown so the state-change refresh runs and
    # starts the 1-minute window grace timer under window_ctx.
    freezer.tick(timedelta(seconds=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    # Still within the 1-minute window_open_delay.
    assert hass.states.get(action_id).state == "heating"

    # Tick past the grace timer (+ debouncer cooldown) so the recheck runs.
    freezer.tick(timedelta(seconds=75))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    action = hass.states.get(action_id)
    assert action is not None
    assert action.state == "idle"
    assert action.context.id == window_ctx.id
    paused = [e for e in events if e.data["type"] == EVENT_TYPE_WINDOW_PAUSE_STARTED]
    assert paused
    assert all(e.context.id == window_ctx.id for e in paused)


async def test_drain_grace_recheck_preserves_trip_context(
    hass: HomeAssistant,
    living_area: str,
    register_entity_in_area: Callable[[str, str | None], str],
    entity_id_for: Callable[[str, str], str],
    freezer: FrozenDateTimeFactory,
) -> None:
    """AC drain pause after the grace window keeps the drain sensor's context."""
    drain_sensor = "binary_sensor.ac_drain"
    hass.states.async_set(drain_sensor, STATE_OFF)
    register_entity_in_area(TRV_ENTITY, living_area)
    register_entity_in_area(AC_ENTITY, living_area)
    hass.states.async_set(TRV_ENTITY, "off", TRV_ATTRS)
    hass.states.async_set(AC_ENTITY, "off", {"hvac_modes": ["off", "cool"]})
    hass.states.async_set(AREA_TEMP_SENSOR, "28.0", {"device_class": "temperature"})

    entry = MockConfigEntry(
        domain=DOMAIN,
        title=DEFAULT_TITLE,
        data={
            CONF_TRVS: [TRV_ENTITY],
            CONF_ACS: [AC_ENTITY],
            CONF_AC_DRAIN_SENSOR: drain_sensor,
        },
        entry_id="sc_drain_ctx",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    cid = entry.entry_id
    climate_id = entity_id_for("climate", cid)
    ac_action_id = entity_id_for("sensor", f"{cid}_{AC_ENTITY}_device_action")

    # Set a short drain grace (1 min) so we can advance past it cleanly.
    await hass.services.async_call(
        "number",
        "set_value",
        {
            ATTR_ENTITY_ID: entity_id_for("number", f"{cid}_ac_drain_grace"),
            "value": 1.0,
        },
        blocking=True,
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: climate_id, ATTR_HVAC_MODE: "heat_cool"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get(ac_action_id).state == "cooling"

    events = async_capture_events(hass, EVENT_CLIMATE_ORCHESTRATOR)
    drain_ctx = Context()
    hass.states.async_set(drain_sensor, STATE_ON, context=drain_ctx)
    freezer.tick(timedelta(seconds=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(ac_action_id).state == "cooling"

    freezer.tick(timedelta(seconds=75))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    ac_action = hass.states.get(ac_action_id)
    assert ac_action is not None
    assert ac_action.state == "idle"
    assert ac_action.context.id == drain_ctx.id
    paused = [e for e in events if e.data["type"] == EVENT_TYPE_DRAIN_PAUSE_STARTED]
    assert len(paused) == 1
    assert paused[0].context.id == drain_ctx.id


async def test_fan_forwarding_and_maintenance_services_propagate_context(
    hass: HomeAssistant,
    hass_admin_user: User,
    init_integration: MockConfigEntry,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """Fan forwarding, MPC reset, and valve maintenance forward call context."""
    cid = init_integration.entry_id
    climate_id = entity_id_for("climate", cid)

    hass.states.async_set(
        AC_ENTITY,
        "cool",
        {"hvac_modes": ["off", "cool"], "fan_modes": ["auto", "high"]},
    )
    fan_calls = async_mock_service(hass, CLIMATE_DOMAIN, SERVICE_SET_FAN_MODE)
    fan_ctx = Context(user_id=hass_admin_user.id)
    component: EntityComponent = hass.data[CLIMATE_DOMAIN]
    climate_entity = component.get_entity(climate_id)
    assert climate_entity is not None
    climate_entity.async_set_context(fan_ctx)
    await climate_entity.async_set_fan_mode("high")
    await hass.async_block_till_done()
    assert any(
        c.data[ATTR_ENTITY_ID] == AC_ENTITY
        and c.data[ATTR_FAN_MODE] == "high"
        and c.context.id == fan_ctx.id
        for c in fan_calls
    )

    # Set up a valve number on the same device as TRV_ENTITY for valve maintenance.
    dev_entry = MockConfigEntry(domain="test")
    dev_entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=dev_entry.entry_id,
        identifiers={("test", "trv_dev")},
    )
    ent_reg = er.async_get(hass)
    ent_reg.async_update_entity(TRV_ENTITY, device_id=device.id)
    valve = ent_reg.async_get_or_create(
        "number",
        "test",
        "trv_valve_opening",
        suggested_object_id="trv_1_valve_opening_degree",
        device_id=device.id,
    )
    hass.states.async_set(valve.entity_id, "100")

    number_calls = async_mock_service(hass, "number", "set_value")
    maint_ctx = Context(user_id=hass_admin_user.id)
    with patch(
        "custom_components.climate_orchestrator.coordinator.asyncio.sleep",
        new=AsyncMock(),
    ):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_RUN_VALVE_MAINTENANCE,
            {ATTR_ENTITY_ID: climate_id},
            blocking=True,
            context=maint_ctx,
        )
        await hass.async_block_till_done()
    assert number_calls
    assert all(c.context.id == maint_ctx.id for c in number_calls)

    # Put a learned MPC controller in place so reset transitions status -> idle.
    mpc_status_id = entity_id_for("sensor", f"{cid}_{TRV_ENTITY}_mpc_learning_status")
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: climate_id, ATTR_HVAC_MODE: "heat_cool"},
        blocking=True,
    )
    hass.states.async_set(AREA_TEMP_SENSOR, "18.0", {"device_class": "temperature"})
    await hass.services.async_call(
        "select",
        "select_option",
        {
            ATTR_ENTITY_ID: entity_id_for("select", f"{cid}_calibration_mode"),
            "option": "mpc",
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get(mpc_status_id).state == "learning"

    # Switch back off MPC or verify reset triggers a refresh under reset_ctx.
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: climate_id, ATTR_HVAC_MODE: "off"},
        blocking=True,
    )
    await hass.async_block_till_done()

    reset_ctx = Context(user_id=hass_admin_user.id)
    await hass.services.async_call(
        DOMAIN,
        SERVICE_RESET_MPC_LEARNING,
        {ATTR_ENTITY_ID: climate_id},
        blocking=True,
        context=reset_ctx,
    )
    await hass.async_block_till_done()
    assert hass.states.get(mpc_status_id).state == "idle"
    assert hass.states.get(mpc_status_id).context.id == reset_ctx.id


async def test_cycle_context_cleared_if_cycle_raises(
    init_integration: MockConfigEntry,
) -> None:
    """An unexpected exception during a cycle still clears ``cycle_context``."""
    coordinator: SmartClimateCoordinator = init_integration.runtime_data
    ctx = Context()
    with patch.object(
        coordinator, "_async_run_cycle", side_effect=RuntimeError("boom")
    ):
        await coordinator.async_refresh_with_context(ctx)
    assert coordinator.last_update_success is False
    assert coordinator.cycle_context is None


@pytest.mark.parametrize(
    "waiting", [Context(user_id="alice"), Context(parent_id="automation")]
)
async def test_sensor_event_does_not_replace_a_waiting_cause(
    hass: HomeAssistant, init_integration: MockConfigEntry, waiting: Context
) -> None:
    """The second call waits for the cycle of the first one, and an event comes in."""
    coordinator: SmartClimateCoordinator = init_integration.runtime_data
    first = Context(user_id="bob")
    causes: list[Context | None] = []
    gate = asyncio.Event()

    async def _cycle() -> SmartClimateData:
        causes.append(coordinator.cycle_context)
        await gate.wait()
        return coordinator.data

    with patch.object(coordinator, "_async_run_cycle", side_effect=_cycle):
        calls = [
            hass.async_create_task(coordinator.async_refresh_with_context(cause))
            for cause in (first, waiting)
        ]
        await asyncio.sleep(0)
        hass.states.async_set(AREA_TEMP_SENSOR, "18.0", {"device_class": "temperature"})
        await asyncio.sleep(0)
        gate.set()
        await asyncio.gather(*calls)
        await hass.async_block_till_done()
    assert causes[:2] == [first, waiting]


async def test_window_recheck_uses_the_newly_opened_rooms_context(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A second room's grace expiry uses its own context, not an earlier open room's."""
    seen: list[Context | None] = []
    now = 100.0
    monitor = WindowMonitor(hass, lambda: seen.append(monitor.recheck_context))
    ctx_kitchen = Context(user_id="kitchen_user")
    ctx_bedroom = Context(user_id="bedroom_user")
    kitchen = DeviceReading(
        "climate.k", True, "kitchen", None, None, 20.0, None, window_open=True
    )
    bedroom = DeviceReading(
        "climate.b", True, "bedroom", None, None, 20.0, None, window_open=True
    )

    with patch(
        "custom_components.climate_orchestrator.windows.time.monotonic",
        side_effect=lambda: now,
    ):
        monitor.suppresses(kitchen, 60.0, context=ctx_kitchen)
        now = 161.0
        freezer.tick(timedelta(seconds=61))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert seen == [ctx_kitchen]
        assert monitor.recheck_context is None

        # Kitchen stays open; bedroom opens later and its grace expires.
        now = 200.0
        monitor.suppresses(kitchen, 60.0, context=None)
        monitor.suppresses(bedroom, 60.0, context=ctx_bedroom)
        assert monitor.recheck_context is ctx_bedroom
        now = 261.0
        freezer.tick(timedelta(seconds=61))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert seen == [ctx_kitchen, ctx_bedroom]
    monitor.shutdown()


async def test_area_climate_target_propagates_context_to_offset_number(
    hass: HomeAssistant,
    hass_admin_user: User,
    init_integration: MockConfigEntry,
    living_area: str,
    entity_id_for: Callable[[str, str], str],
) -> None:
    """Changing a room thermostat's target attributes the offset-number update."""
    cid = init_integration.entry_id
    room_id = entity_id_for("climate", f"{cid}_area_climate_{living_area}")
    offset_id = entity_id_for("number", f"{cid}_area_offset_{living_area}")

    low, high = DEFAULT_PRESETS["home"]
    user_ctx = Context(user_id=hass_admin_user.id)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {
            ATTR_ENTITY_ID: room_id,
            ATTR_TARGET_TEMP_LOW: low + 1.0,
            ATTR_TARGET_TEMP_HIGH: high,
        },
        blocking=True,
        context=user_ctx,
    )
    await hass.async_block_till_done()
    offset_state = hass.states.get(offset_id)
    assert offset_state is not None
    assert float(offset_state.state) == 1.0
    assert offset_state.context.id == user_ctx.id

    # Calling without a user context must not reuse the previous user's context.
    component: EntityComponent = hass.data["entity_components"][CLIMATE_DOMAIN]
    room_entity = component.get_entity(room_id)
    assert room_entity is not None
    room_entity.async_set_context(None)
    await room_entity.async_set_temperature(
        target_temp_low=low + 2.0, target_temp_high=high + 1.0
    )
    await hass.async_block_till_done()
    offset_state = hass.states.get(offset_id)
    assert offset_state is not None
    assert float(offset_state.state) == 2.0
    assert offset_state.context.id != user_ctx.id

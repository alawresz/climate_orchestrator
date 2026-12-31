"""TRV calibration: MPC valve writes, local offsets, and the user's own numbers.

``TrvCalibrator`` owns every write to a TRV's ``number`` entities. A number is
saved in :class:`OriginalNumbers` before its first write and given back when the
current calibration mode stops using it.
"""

from __future__ import annotations

from importlib import import_module
import logging
import time
from typing import TYPE_CHECKING, Any

from homeassistant.core import callback

from .const import (
    CALIBRATION_MPC,
    CALIBRATION_OFFSET,
    MPC_POOR_FIT_RATIO,
    MPC_POOR_FIT_SECONDS,
    OFFSET_MIN_CHANGE,
    OFFSET_MIN_INTERVAL_SECONDS,
)
from .control.comfort import dry_bulb_temperature
from .control.hysteresis import Demand
from .devices.original_numbers import OriginalNumbers
from .devices.profiles import profile_for_entity
from .devices.trv import (
    VALVE_CLOSING_HINTS,
    find_related_number,
    local_offset,
    offset_value,
    read_offset,
)
from .models import OffsetWrite
from .repairs import calibration_issue, mpc_poor_fit_issue
from .settings import calibration_mode_known
from .util import float_state

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine
    from types import ModuleType

    from homeassistant.core import Context, HomeAssistant

    from .adaptation import WeatherAdaptation
    from .control.engine import DeviceDecision

    # At runtime only _async_mpc_module may import this: it pulls in scipy,
    # which is slow, blocking, and useless to a target/offset-only install.
    from .control.mpc.controller import MpcController
    from .coordinator import SmartClimateCoordinator
    from .devices.adapter import ClimateAdapter
    from .models import DeviceReading, SmartClimateData
    from .runtime import CycleContext

# Skip number writes within this of the current value (update minimization).
NUMBER_WRITE_EPSILON = 0.1
_LOGGER = logging.getLogger(__name__)


class TrvCalibrator:
    """Drives the valve and calibration numbers of one config entry's TRVs."""

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: SmartClimateCoordinator,
        adaptation: WeatherAdaptation,
    ) -> None:
        """Bind to the coordinator; call ``numbers.async_load`` before use."""
        self._hass = hass
        self._coordinator = coordinator
        self._adaptation = adaptation
        self.numbers = OriginalNumbers(hass, coordinator.entry.entry_id)
        # Cached scipy-backed MPC module (see _async_mpc_module).
        self._mpc_module: ModuleType | None = None

    async def _async_mpc_module(self) -> ModuleType:
        """Import the scipy-backed MPC module off the event loop.

        Importing scipy walks site-packages (listdir/open/read_text) and pulls
        in submodules lazily, all of which is blocking I/O; doing it inline
        trips Home Assistant's blocking-call detector. ``async_add_import_
        executor_job`` is the sanctioned way to import heavy third-party
        modules from async code. Cached because the first import pays the
        cost; later ones are a dict lookup in ``sys.modules``.
        """
        if self._mpc_module is None:
            self._mpc_module = await self._hass.async_add_import_executor_job(
                import_module, ".control.mpc.controller", __package__
            )
        return self._mpc_module

    async def async_restore_models(self, data: dict[str, Any]) -> None:
        """Rebuild the learned controllers from their persisted payloads.

        Only currently-managed entities are restored: the persist methods dump
        every device runtime wholesale, so without this filter a device removed
        from the config would cycle store -> runtime -> store forever.
        """
        managed = set(self._coordinator.device_ids)
        # This loads scipy, so call only when there is persisted MPC state.
        mpc_module = await self._async_mpc_module()
        controller_cls: type[MpcController] = mpc_module.MpcController

        for trv_id, payload in data.items():
            if trv_id not in managed:
                _LOGGER.debug(
                    "climate_orchestrator: dropping persisted MPC state for"
                    " unmanaged %s",
                    trv_id,
                )
                continue
            try:
                self._coordinator.device_runtime(trv_id).mpc = controller_cls.from_dict(
                    payload
                )
            except KeyError, TypeError, ValueError:
                # A corrupt entry costs that TRV its learned state (it
                # re-learns in hours), never the whole integration setup.
                _LOGGER.warning(
                    "climate_orchestrator: discarding corrupt MPC state for %s",
                    trv_id,
                )

    def _valve_hints_for(self, entity_id: str) -> tuple[str, ...]:
        """Valve-number hints for a device: its profile's, else the configured."""
        profile = profile_for_entity(self._hass, entity_id)
        return profile.resolve_valve_hints(self._coordinator.valve_hints)

    def _calibration_hints_for(self, entity_id: str) -> tuple[str, ...]:
        """Calibration-number hints for a device: its profile's, else configured."""
        profile = profile_for_entity(self._hass, entity_id)
        return profile.resolve_calibration_hints(self._coordinator.calibration_hints)

    @callback
    def valve_number(self, trv_id: str) -> str | None:
        """Find the TRV's valve-opening number."""
        return find_related_number(self._hass, trv_id, self._valve_hints_for(trv_id))

    @callback
    def _valve_numbers(self, trv_id: str) -> tuple[str | None, str | None]:
        """Find the TRV's opening and closing limit numbers."""
        return (
            self.valve_number(trv_id),
            find_related_number(self._hass, trv_id, VALVE_CLOSING_HINTS),
        )

    def writes(
        self,
        entity_id: str,
        decision: DeviceDecision,
        reading: DeviceReading,
        ctx: CycleContext,
        adapter: ClimateAdapter,
    ) -> list[Coroutine[Any, Any, None]]:
        """Extra valve/offset writes for a TRV (dispatch by calibration mode).

        While heating, MPC drives the valve opening and offset mode corrects
        the local calibration. When *not* heating in MPC mode the valve is
        driven fully shut; otherwise it would linger at its last commanded
        opening (a common cause of a TRV that "stays open" and keeps heating).
        """
        mode = ctx.settings.calibration_mode
        runtime = self._coordinator.device_runtime(entity_id)
        if mode != CALIBRATION_MPC:
            runtime.valve = None
        if mode != CALIBRATION_OFFSET:
            runtime.offset_write = None
        if decision.demand is not Demand.HEAT:
            return self._idle_valve_writes(entity_id, ctx)
        if mode == CALIBRATION_MPC:
            return self._mpc_valve_writes(entity_id, reading, ctx)
        if mode == CALIBRATION_OFFSET:
            return self._offset_writes(entity_id, reading, ctx, adapter)
        return []

    async def async_restore_unused_numbers(
        self, *, context: Context | None = None
    ) -> None:
        """Give back each TRV number that the current mode does not control.

        This covers a mode change, a TRV removed from the options, and a restart
        during valve maintenance. A stale calibration of 8.5 makes a cold TRV
        read 30 degrees, so it never heats.
        """
        # Before the select is restored, its mode reads as the default. Acting
        # on that would move every MPC valve at each start.
        if not calibration_mode_known(self._hass, self._coordinator.entry.entry_id):
            return
        mode = self._coordinator.current_settings().calibration_mode
        keep: set[str | None] = set()
        for trv_id in self._coordinator.trv_ids:
            if mode == CALIBRATION_MPC:
                keep.update(self._valve_numbers(trv_id))
            elif mode == CALIBRATION_OFFSET:
                hints = self._calibration_hints_for(trv_id)
                keep.add(find_related_number(self._hass, trv_id, hints))
        await self.numbers.async_restore(
            {n for n in keep if n is not None}, context=context
        )

    async def async_adopt_legacy_numbers(self, data: SmartClimateData) -> None:
        """Choose what to give back where an older release already wrote.

        The user's values are lost there. A closed MPC valve is the worst guess,
        because the TRV could not heat after leaving the mode, so use the TRVZB
        defaults: valve limits 100 and calibration 0.
        """
        if not self.numbers.legacy or not calibration_mode_known(
            self._hass, self._coordinator.entry.entry_id
        ):
            return
        mode = self._coordinator.current_settings().calibration_mode
        for trv_id in self.numbers.legacy & data.available_devices:
            values: dict[str, float] = {}
            opening, closing = self._valve_numbers(trv_id)
            if opening is not None and (
                mode == CALIBRATION_MPC
                or self._coordinator.device_runtime(trv_id).mpc is not None
            ):
                values[opening] = 100.0
                if closing is not None:
                    limits = [float_state(self._hass, n) for n in (opening, closing)]
                    if None in limits:
                        continue
                    # Releases before 0.33.3 did not write the closing limit.
                    if sum(v for v in limits if v is not None) == 100.0:
                        values[closing] = 100.0
            if mode == CALIBRATION_OFFSET:
                hints = self._calibration_hints_for(trv_id)
                number = find_related_number(self._hass, trv_id, hints)
                if number is not None:
                    values[number] = offset_value(self._hass.states.get(number), 0.0)
            await self.numbers.async_adopt(trv_id, values)

    async def async_write_number(
        self,
        entity_id: str,
        value: float,
        *,
        context: Context | None = None,
    ) -> None:
        """Write a number entity unconditionally (no no-op skipping).

        Valve maintenance must exercise the full travel even if the number
        already reads the target, hence no epsilon check here.
        """
        await self._hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": entity_id, "value": value},
            blocking=True,
            context=context,
        )

    async def _write_number_if_changed(self, entity_id: str, value: float) -> None:
        """Write a number entity, skipping no-op changes (update minimization)."""
        current = float_state(self._hass, entity_id)
        if current is not None and abs(current - value) < NUMBER_WRITE_EPSILON:
            return
        await self.async_write_number(
            entity_id, value, context=self._coordinator.cycle_context
        )

    async def _write_valve(self, entity_id: str, number: str, pct: float) -> None:
        """Hold the valve at ``pct``, whatever the TRV's own loop wants.

        The TRVZB moves between two limits: ``opening`` when its loop calls for
        heat and ``100 - closing`` when it does not. Set only the first, and
        with closing at 0 the valve is fully open at a commanded 0%.
        """
        _, closing = self._valve_numbers(entity_id)
        for limit, value in ((number, pct), (closing, 100.0 - pct)):
            if limit is not None and await self.numbers.async_take_over(
                entity_id, limit
            ):
                await self._write_number_if_changed(limit, value)

    def _idle_valve_writes(
        self, entity_id: str, ctx: CycleContext
    ) -> list[Coroutine[Any, Any, None]]:
        """Drive an MPC TRV's valve fully shut while it isn't heating."""
        if ctx.settings.calibration_mode != CALIBRATION_MPC:
            return []
        number = self.valve_number(entity_id)
        if number is None:
            return []
        self._coordinator.device_runtime(entity_id).valve = 0.0
        return [self._write_valve(entity_id, number, 0.0)]

    def _mpc_valve_writes(
        self, entity_id: str, reading: DeviceReading, ctx: CycleContext
    ) -> list[Coroutine[Any, Any, None]]:
        """Observe the room, optimise the valve opening, and write it."""
        area_temp = reading.area_temperature
        number = self.valve_number(entity_id)
        calibration_issue(self._hass, entity_id, "mpc", missing=number is None)
        if number is None or area_temp is None:
            return []
        # The engine stops at a feels-like target, but the model learns sensor
        # temperatures. Without the conversion, MPC shuts the valve in a dry room
        # before the engine is satisfied, and the call for heat does not end.
        target = dry_bulb_temperature(
            ctx.band.heat_target(ctx.settings.tolerance),
            reading.area_humidity,
            use_comfort=ctx.settings.comfort_index_targeting,
            influence=ctx.settings.comfort_humidity_influence,
        )
        return [self._mpc_observe_and_write(entity_id, number, area_temp, target, ctx)]

    async def _mpc_observe_and_write(
        self,
        entity_id: str,
        number: str,
        area_temp: float,
        target: float,
        ctx: CycleContext,
    ) -> None:
        """Run the MPC math in the executor, then write the valve opening.

        scipy (system identification + optimisation) is synchronous; running
        it in an executor job keeps the event loop unblocked. Each TRV has its
        own controller, so concurrent jobs never share state.
        """
        # Deferred import: this path is only reached in MPC calibration mode, so
        # scipy/numpy load on first MPC use rather than at integration setup.
        # Annotated because module attributes are ``Any``: without these the
        # valve figure would silently lose its type on the way out.
        mpc_module = await self._async_mpc_module()
        preconditioned_valve_pct: Callable[..., float] = (
            mpc_module.preconditioned_valve_pct
        )
        controller_cls: type[MpcController] = mpc_module.MpcController

        ambient = ctx.outdoor if ctx.outdoor is not None else area_temp
        runtime = self._coordinator.device_runtime(entity_id)
        if runtime.mpc is None:
            runtime.mpc = controller_cls()
        controller = runtime.mpc
        last_valve = 0.0 if runtime.valve is None else runtime.valve
        series = self._adaptation.precondition_series(ctx.dt_min, ctx.settings)

        def _observe_and_optimize() -> float:
            controller.observe(
                temp=area_temp, valve=last_valve, outdoor=ambient, dt=ctx.dt_min
            )
            # Plan from the Kalman-filtered estimate (smooths sensor noise);
            # raw reading as a guard, though observe() always seeds one.
            estimate = controller.estimated_temperature
            return preconditioned_valve_pct(
                controller,
                temp=area_temp if estimate is None else estimate,
                target=target,
                outdoor=ambient,
                series=series,
                dt=ctx.dt_min,
            )

        # The numbers take whole percents. A fraction reads back truncated and
        # is then written again on every cycle.
        raw_pct = await self._hass.async_add_executor_job(_observe_and_optimize)
        pct = float(round(raw_pct))
        runtime.valve = pct / 100.0
        self._evaluate_mpc_fit(entity_id, controller)
        await self._write_valve(entity_id, number, pct)

    @callback
    def _evaluate_mpc_fit(self, entity_id: str, controller: MpcController) -> None:
        """Raise/clear the poor-fit repair, debounced over ``MPC_POOR_FIT_SECONDS``.

        A model that can't represent the room (a weather-compensated radiator
        being the usual culprit) fits poorly *persistently*; a cold snap or a
        one-off disturbance recovers. Only a sustained high relative error
        raises the notice.
        """
        runtime = self._coordinator.device_runtime(entity_id)
        error = controller.relative_fit_error()
        if error is None or error < MPC_POOR_FIT_RATIO:
            self.clear_poor_fit(entity_id)
            return
        if runtime.poor_fit_since is None:
            runtime.poor_fit_since = time.monotonic()
        sustained = time.monotonic() - runtime.poor_fit_since >= MPC_POOR_FIT_SECONDS
        mpc_poor_fit_issue(self._hass, entity_id, active=sustained)

    @callback
    def clear_poor_fit(self, entity_id: str) -> None:
        """Reset the MPC poor-fit streak and clear its repair for a device.

        Called both when the fit recovers and when a TRV leaves MPC mode: the
        model assessment no longer applies, so the streak must not linger (a
        stale ``poor_fit_since`` would otherwise re-fire instantly on a later
        switch back to MPC), and any raised repair must clear.
        """
        self._coordinator.device_runtime(entity_id).poor_fit_since = None
        mpc_poor_fit_issue(self._hass, entity_id, active=False)

    def _offset_writes(
        self,
        entity_id: str,
        reading: DeviceReading,
        ctx: CycleContext,
        adapter: ClimateAdapter,
    ) -> list[Coroutine[Any, Any, None]]:
        """Write the local-calibration offset so the TRV sees the area temp.

        It sees the feels-like value, because the engine stops on that one. The
        humidity then moves the throttled calibration and not the setpoint.
        """
        # Only for a room with its own sensor: the home average is another room's.
        area_temp = (
            None if reading.area_temperature is None else ctx.room_effective(reading)
        )
        number = find_related_number(
            self._hass, entity_id, self._calibration_hints_for(entity_id)
        )
        calibration_issue(self._hass, entity_id, "offset", missing=number is None)
        runtime = self._coordinator.device_runtime(entity_id)
        reported = adapter.read().current_temp
        active = read_offset(self._hass.states.get(number)) if number else 0.0
        offset = local_offset(area_temp, reported, active)
        if number is None or offset is None or abs(offset - active) < OFFSET_MIN_CHANGE:
            return []
        # An unchanged reading predates the last write. A correction from it
        # would add the same error again and run away to the limit.
        if (last := runtime.offset_write) is not None and (
            reported == last.reported
            or time.monotonic() - last.written_at < OFFSET_MIN_INTERVAL_SECONDS
        ):
            return []
        return [self._write_offset(entity_id, number, offset, reported)]

    async def _write_offset(
        self, entity_id: str, number: str, offset: float, reported: float | None
    ) -> None:
        if not await self.numbers.async_take_over(entity_id, number):
            return
        await self.async_write_number(
            number,
            offset_value(self._hass.states.get(number), offset),
            context=self._coordinator.cycle_context,
        )
        self._coordinator.device_runtime(entity_id).offset_write = OffsetWrite(
            reported=reported, written_at=time.monotonic()
        )

"""Valve maintenance: periodic full-travel exercise of the TRV valves."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING

from homeassistant.core import callback

from .const import VALVE_MAINTENANCE_DWELL_SECONDS
from .control.hysteresis import Demand

if TYPE_CHECKING:
    from homeassistant.core import Context

    from .calibration import TrvCalibrator
    from .control.engine import DeviceDecision
    from .coordinator import SmartClimateCoordinator
    from .persistence import LearnedStateStores
    from .settings import RuntimeSettings

_LOGGER = logging.getLogger(__name__)


class ValveMaintenance:
    """Queue, schedule and run valve exercises for one config entry."""

    def __init__(
        self,
        coordinator: SmartClimateCoordinator,
        calibration: TrvCalibrator,
        stores: LearnedStateStores,
    ) -> None:
        """Bind to the coordinator and the calibrator that writes the valves."""
        self._coordinator = coordinator
        self._calibration = calibration
        self._stores = stores
        self.last_run: float | None = None
        """Wall-clock epoch of the last run (persisted across restarts)."""
        self._running = False
        # TRV -> valve number: waiting for the current run, or in it.
        self._queue: dict[str, str] = {}
        self._batch: dict[str, str] = {}

    @property
    def running(self) -> bool:
        """Whether valves move now; control must not restore numbers then."""
        return self._running

    async def async_run(
        self,
        trv_ids: list[str] | None = None,
        *,
        dwell: float = VALVE_MAINTENANCE_DWELL_SECONDS,
        context: Context | None = None,
    ) -> bool:
        """Exercise each TRV's valve fully open then closed, then restore control.

        Prevents the valve seizing/scaling when it sits at a fixed opening for a
        long time. A call during a run adds its valves to that run, because a
        service call on several rooms arrives as one call for each room.
        Returns whether any valve numbers were found; the service layer turns
        ``False`` into a translated ``ServiceValidationError``.
        """
        valves = {
            trv_id: number
            for trv_id in (self._coordinator.trv_ids if trv_ids is None else trv_ids)
            if (number := self._calibration.valve_number(trv_id))
        }
        if not valves:
            return False
        self._queue.update(
            (trv_id, number)
            for trv_id, number in valves.items()
            if trv_id not in self._batch
        )
        if self._running:
            return True
        self._running = True
        moved = False
        try:
            while self._queue:
                self._batch = self._queue
                self._queue = {}
                moved |= await self._async_exercise(self._batch, dwell, context)
        finally:
            self._queue = {}
            self._batch = {}
            self._running = False
            if moved:
                await self._coordinator.async_request_refresh_with_context(context)
        return True

    async def _async_exercise(
        self, valves: dict[str, str], dwell: float, context: Context | None
    ) -> bool:
        """Open and close one batch of valves; return whether any was readable."""
        taken: list[str] = []
        try:
            for trv_id, number in valves.items():
                if await self._calibration.numbers.async_take_over(trv_id, number):
                    taken.append(number)
            if not taken:
                # Stay due: an unreadable valve is usually a TRV that is offline.
                return False
            for opening in (100.0, 0.0):
                await asyncio.gather(
                    *(
                        self._calibration.async_write_number(
                            number, opening, context=context
                        )
                        for number in taken
                    ),
                    return_exceptions=True,
                )
                await asyncio.sleep(dwell)
            self.last_run = time.time()
            await self._stores.save_state_now()
        finally:
            if taken:
                # In MPC mode this keeps the valves; the next cycle sets them.
                await self._calibration.async_restore_unused_numbers(context=context)
        return True

    @callback
    def maybe_start(
        self, settings: RuntimeSettings, decisions: dict[str, DeviceDecision]
    ) -> None:
        """Kick off auto valve maintenance when due and the home isn't heating."""
        if not settings.auto_valve_maintenance or self._running:
            return
        now = time.time()
        if self.last_run is not None and self.last_run > now:
            # Wall-clock skew (NTP correction, restored backup from another
            # box): a future timestamp would silently defer maintenance for
            # up to a full interval past the lie, so restart the clock instead.
            self.last_run = now
        if self.last_run is None:
            # First run after install: start the clock rather than acting now.
            self.last_run = now
            self._coordinator.background(
                self._stores.save_state_now(), "maintenance clock save"
            )
            return
        if now - self.last_run < settings.valve_maintenance_interval * 86400:
            return
        trvs = set(self._coordinator.trv_ids)
        if any(d.demand is Demand.HEAT for key, d in decisions.items() if key in trvs):
            return  # don't interrupt active heating
        self._coordinator.background(self._async_run_due(), "auto valve maintenance")

    async def _async_run_due(self) -> None:
        """Run due auto maintenance, surfacing the found-no-valves case.

        ``async_run`` returning False means no valve
        opening numbers were found (hint mismatch, devices renamed). Left
        alone, the run would stay "due" and respawn a silent no-op every
        cycle, so restart the clock instead and say why, once per interval.
        """
        if await self.async_run():
            return
        self.last_run = time.time()
        await self._stores.save_state_now()
        _LOGGER.warning(
            "climate_orchestrator: auto valve maintenance found no valve"
            " opening numbers on the configured TRVs; retrying next interval"
            " (check the valve discovery hints)"
        )

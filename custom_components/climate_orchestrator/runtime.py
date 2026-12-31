"""Mutable runtime state of devices and areas, and the per-cycle context."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .control.comfort import effective_temperature
from .control.hysteresis import Demand

if TYPE_CHECKING:
    from .control.mpc.controller import MpcController
    from .devices.model import DeviceCommand
    from .models import (
        AcSetpoint,
        Band,
        DeviceReading,
        OffsetWrite,
        RuntimeSample,
        SmartClimateData,
    )
    from .settings import RuntimeSettings


@dataclass(slots=True)
class DeviceRuntime:
    """All mutable runtime state of one managed device, in one place.

    One instance per managed entity, created on first touch via
    ``SmartClimateCoordinator.device_runtime``: one object per device keeps init
    and cleanup atomic (no parallel per-field dicts to keep in sync).
    """

    demand: Demand = Demand.IDLE
    """Latched hysteresis demand (persisted across restarts)."""

    command: DeviceCommand | None = None
    """Last command actually sent (diagnostics sensors)."""

    ac_setpoint: AcSetpoint | None = None
    """Last written AC cooling setpoint, for write throttling."""

    run_samples: deque[RuntimeSample] = field(default_factory=deque)
    """Trailing (monotonic, running?) samples for the cycle/runtime counters."""

    mpc: MpcController | None = None
    """Learned MPC controller (TRVs in mpc calibration mode)."""

    valve: float | None = None
    """Last commanded valve fraction (0..1) in MPC mode."""

    commanded_at: float | None = None
    """Monotonic time of the last climate write (manual-override detection)."""

    offset_write: OffsetWrite | None = None
    """Last calibration write in offset mode, for write throttling."""

    ac_bias_integral: float = 0.0
    """Integral accumulator for the self-tuning AC setpoint bias."""

    command_failing: bool = False
    """Whether commands to this device are currently failing (log-once latch)."""

    ignored_mode: str | None = None
    """Commanded HVAC mode of the current non-compliance streak (watchdog)."""

    ignored_since: float | None = None
    """Monotonic time the current non-compliance streak started (watchdog)."""

    ignoring: bool = False
    """Whether the watchdog currently flags this device (edge for the event)."""

    override_until: float | None = None
    """Monotonic deadline of a manual-override takeover (None = not active)."""

    poor_fit_since: float | None = None
    """Monotonic time the MPC model's fit went (and stayed) poor; debounce."""


@dataclass(slots=True)
class AreaControlState:
    """Mutable runtime state for one managed Home Assistant area."""

    enabled: bool = True
    boost_direction: str | None = None

    left_home_boost: bool = False
    """Whether the user set a target here during the running home boost."""


@dataclass(frozen=True, slots=True)
class CycleContext:
    """Everything one control cycle resolves once and shares across devices.

    Passed as one bundle so the per-device helpers don't take long runs of
    positional same-typed floats, exactly the argument-swap bug class that
    neither mypy nor tests reliably catch.
    """

    settings: RuntimeSettings
    band: Band
    outdoor: float | None
    dt_min: float
    data: SmartClimateData

    def room_effective(self, reading: DeviceReading) -> float | None:
        """Return the device's comfort-adjusted room temperature (area, else home)."""
        comfort = self.settings.comfort_index_targeting
        influence = self.settings.comfort_humidity_influence
        area_temp = reading.area_temperature
        if area_temp is not None:
            humidity = reading.area_humidity
            return effective_temperature(
                area_temp, humidity, use_comfort=comfort, influence=influence
            )
        if self.data.home_avg_temperature is not None:
            return effective_temperature(
                self.data.home_avg_temperature,
                self.data.home_avg_humidity,
                use_comfort=comfort,
                influence=influence,
            )
        return None

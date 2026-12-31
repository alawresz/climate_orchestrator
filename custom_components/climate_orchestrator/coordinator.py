"""Coordinator for the Climate Orchestrator integration.

Owns the shared runtime snapshot and the control cycle: each cycle resolves
the area sensors into a snapshot, decides every managed device through the
control engine, and applies the minimal writes. It is event-driven
(state-change listeners over the managed devices and their area sensors) with
a periodic keepalive, and re-subscribes when the tracked set changes.
"""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import replace
from datetime import timedelta
import logging
import math
import time
from typing import TYPE_CHECKING, Any

from homeassistant.components.climate import HVACMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import (
    CALLBACK_TYPE,
    Context,
    Event,
    EventStateChangedData,
    HomeAssistant,
    callback,
)
from homeassistant.helpers.event import (
    async_track_state_change_event,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .adaptation import WeatherAdaptation
from .areas import AreaControl
from .calibration import TrvCalibrator
from .const import (
    AC_SETPOINT_KEEPALIVE_SECONDS,
    AC_SETPOINT_MIN_CHANGE,
    AC_SETPOINT_MIN_INTERVAL_SECONDS,
    ADAPTIVE_BIAS_DECAY,
    ADAPTIVE_BIAS_KI,
    CALIBRATION_MPC,
    CONF_AC_DRAIN_SENSOR,
    CONF_ACS,
    CONF_CALIBRATION_HINTS,
    CONF_EXPOSE_AREA_CLIMATES,
    CONF_HOME_HUMIDITY_SENSOR,
    CONF_HOME_TEMP_SENSOR,
    CONF_OUTDOOR_SENSOR,
    CONF_TRVS,
    CONF_VALVE_HINTS,
    CONF_WEATHER_ENTITY,
    CONTROL_FAILURE_ISSUE_THRESHOLD,
    DOMAIN,
    FORECAST_FAILURE_SECONDS,
    RUNTIME_WINDOW_SECONDS,
    STARTUP_GRACE_SECONDS,
    UPDATE_INTERVAL_SECONDS,
)
from .control.adaptive_bias import effective_bias, update_bias_integral
from .control.engine import (
    DeviceDecision,
    DeviceInput,
    DeviceKind,
    GlobalInput,
    decide,
)
from .control.hysteresis import Demand
from .control.runtime_stats import cycles_per_hour, runtime_fraction
from .control.slope import temperature_slope_per_min
from .control.throttle import throttle_setpoint
from .devices.adapter import ClimateAdapter
from .devices.command import build_command
from .devices.model import DeviceCommand, Mode, Writes
from .devices.reconcile import reconcile
from .devices.trv import (
    LOCAL_CALIBRATION_HINTS,
    VALVE_OPENING_HINTS,
)
from .drain import DrainMonitor
from .events import EventBridge
from .maintenance import ValveMaintenance
from .models import (
    AcSetpoint,
    Band,
    DeviceReading,
    RuntimeSample,
    SmartClimateData,
    Status,
)
from .persistence import LearnedStateStores
from .repairs import (
    capability_issues,
    clear_all_issues,
    environment_issues,
    toggle_issue,
)
from .runtime import CycleContext, DeviceRuntime
from .sensing.registry import build_snapshot
from .settings import (
    RuntimeSettings,
    area_band_offset,
    clamped_number_value,
    enabled_presets,
    resolve_settings,
)
from .supervision import DeviceSupervisor
from .util import finite_floats, float_state, sensor_celsius
from .windows import WindowMonitor

if TYPE_CHECKING:
    from collections.abc import Coroutine

    from .control.mpc.controller import MpcController

# Trailing window (seconds) and sample cap for the home temperature-slope figure.
_SLOPE_WINDOW_SECONDS = 900.0
_SLOPE_MAX_SAMPLES = 240
_LOGGER = logging.getLogger(__name__)

type SmartClimateConfigEntry = ConfigEntry["SmartClimateCoordinator"]


def _build_global_input(
    settings: RuntimeSettings,
    band: Band,
    data: SmartClimateData,
    outdoor: float | None,
    *,
    master_off: bool,
    drain_blocking: bool,
) -> GlobalInput:
    """Map the cycle's resolved settings/band/snapshot onto the engine input.

    Pure field mapping — the only logic is the two derived flags (dew-point
    threshold gated by its switch, outdoor gating requiring a reading).
    """
    return GlobalInput(
        band=band,
        release_offset=settings.release_offset,
        tolerance=settings.tolerance,
        home_temp=data.home_avg_temperature,
        home_humidity=data.home_avg_humidity,
        home_trigger=settings.home_average_trigger,
        outdoor_temp=outdoor,
        master_off=master_off,
        use_comfort=settings.comfort_index_targeting,
        comfort_influence=settings.comfort_humidity_influence,
        dew_point_threshold=(
            settings.dew_point_threshold if settings.dew_point_guard else None
        ),
        frost_temp=settings.frost_protection_temp,
        heat_off_outdoor=settings.heat_off_outdoor,
        cool_off_outdoor=settings.cool_off_outdoor,
        window_detection=settings.window_open_detection,
        ac_ignore_window=settings.ac_ignore_window,
        frost_protection=settings.frost_protection,
        outdoor_gating=settings.outdoor_temp_gating and outdoor is not None,
        ac_heating_assist=settings.ac_heating_assist,
        drain_blocking=drain_blocking,
    )


class SmartClimateCoordinator(DataUpdateCoordinator[SmartClimateData]):
    """Coordinate sensor resolution and (later) control for the whole home."""

    def __init__(self, hass: HomeAssistant, entry: SmartClimateConfigEntry) -> None:
        """Initialise the coordinator for a config entry."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=UPDATE_INTERVAL_SECONDS),
        )
        self.entry = entry
        self.hub_device_id: str | None = None
        self._unsub_state: CALLBACK_TYPE | None = None
        self._tracked: frozenset[str] = frozenset()
        # Post-restart warm-up bookkeeping: when we started, whether we've yet
        # seen a usable home temperature, and which devices have reported in.
        # Drives the tri-state status so transient startup gaps don't raise
        # repairs or notifications (docs/internals/device-control.md).
        self._started = time.monotonic()
        self._ever_ready = False
        self._seen_available: set[str] = set()
        self._last_decimal: dict[str, float] = {}
        # Consecutive control-cycle failures (drives the repair issue).
        self._control_failures = 0
        # The last control cycle's resolved settings (see current_settings).
        self._cycle_settings: RuntimeSettings | None = None
        # All mutable per-device state, one DeviceRuntime per managed entity.
        self._devices: dict[str, DeviceRuntime] = {}
        self.areas = AreaControl(hass, self)
        # The last cycle's decisions, replaced wholesale every control run (so
        # a removed device's decision doesn't linger in reasons/diagnostics).
        self.last_decisions: dict[str, DeviceDecision] = {}
        self._last_cycle: float | None = None
        # Per-area monotonic timestamp of when its window most recently opened,
        # plus a one-shot timer to re-run control when the grace delay expires.
        self._windows = WindowMonitor(hass, self._request_window_recheck)
        # AC drain-sensor debounce + its grace-delay recheck timer.
        self._drain = DrainMonitor(hass, self._request_drain_recheck)
        # Trailing (time, home-avg-temp) samples and the latest slope (K/min).
        self._temp_samples: deque[tuple[float, float]] = deque(
            maxlen=_SLOPE_MAX_SAMPLES
        )
        self._temp_slope: float | None = None
        # Adaptive comfort: running-mean outdoor temp and the shifted band.
        self._adaptation = WeatherAdaptation(hass)
        # Collaborators: bus events/notifications, and the per-device
        # watchdog + manual-override supervision.
        self._events = EventBridge(hass, entry.entry_id)
        self._supervisor = DeviceSupervisor(hass, entry.entry_id, self._events)
        self._stores = LearnedStateStores(
            hass,
            entry.entry_id,
            mpc_payload=self._mpc_persist_data,
            state_payload=self._state_persist_data,
        )
        self.calibration = TrvCalibrator(hass, self, self._adaptation)
        self.maintenance = ValveMaintenance(self, self.calibration, self._stores)
        # Trigger context propagated from the event or service call that kicked
        # off a refresh through downstream service calls and entity state
        # updates so Home Assistant's Activity log records the cause.
        self._pending_context: Context | None = None
        self._cycle_context: Context | None = None
        # Until the entities restore their state, and while they unload, each
        # setting reads as its default. Control would then act on those.
        self.control_paused = False

    @property
    def cycle_context(self) -> Context | None:
        """Trigger context for the active refresh cycle, if any."""
        return self._cycle_context

    @callback
    def _queue_context(self, context: Context | None) -> None:
        """Set the cause of the next cycle.

        A sensor event has no user and no parent. It must not replace a user or
        an automation that waits for the current cycle to end.
        """

        def has_origin(cause: Context | None) -> bool:
            return cause is not None and bool(cause.user_id or cause.parent_id)

        if has_origin(context) or not has_origin(self._pending_context):
            self._pending_context = context

    async def async_refresh_with_context(self, context: Context | None) -> None:
        """Run an immediate refresh attributed to ``context``."""
        self._queue_context(context)
        await self.async_refresh()

    async def async_request_refresh_with_context(self, context: Context | None) -> None:
        """Request a debounced refresh attributed to ``context``."""
        self._queue_context(context)
        await self.async_request_refresh()

    @callback
    def _request_refresh_with_context(
        self, context: Context | None, label: str
    ) -> None:
        """Queue a debounced refresh attributed to ``context``."""
        self._queue_context(context)
        self.background(self.async_request_refresh(), label)

    @callback
    def async_update_listeners(self) -> None:
        """Notify entity listeners under ``cycle_context``, then clear it."""
        try:
            super().async_update_listeners()
        finally:
            self._cycle_context = None

    @callback
    def current_settings(self) -> RuntimeSettings:
        """Return the latest control cycle's resolved settings.

        Entities read this instead of re-resolving ~29 entity states per
        property access; settings changes re-run control immediately, which
        refreshes the snapshot.
        """
        if self._cycle_settings is None:
            self._cycle_settings = resolve_settings(self.hass, self.entry.entry_id)
        return self._cycle_settings

    @callback
    def device_runtime(self, entity_id: str) -> DeviceRuntime:
        """Return the device's mutable runtime state, created on first touch.

        Once created, a device's runtime lives until the coordinator unloads
        (or the device is evicted on reconfiguration) — it carries learned
        MPC state, override deadlines, and command history.
        """
        if (runtime := self._devices.get(entity_id)) is None:
            runtime = self._devices[entity_id] = DeviceRuntime()
        return runtime

    @callback
    def background(self, coro: Coroutine[Any, Any, Any], name: str) -> None:
        """Run a fire-and-forget coroutine tied to the entry's lifecycle.

        Every spawned task goes through here so it is tracked by the config
        entry and cancelled on unload — a bare ``hass.async_create_task``
        could otherwise complete after shutdown (use-after-unload).
        """
        self.entry.async_create_background_task(
            self.hass, coro, name=f"{DOMAIN} {name}"
        )

    async def async_load_mpc(self) -> None:
        """Restore persisted MPC + maintenance state (call before first refresh).

        Only currently-managed entities are restored; see
        ``TrvCalibrator.async_restore_models`` for the reason.
        """
        managed = set(self.device_ids)
        data = await self._stores.load_mpc()
        if data:
            await self.calibration.async_restore_models(data)
        maint = await self._stores.load_state()
        await self.calibration.numbers.async_load(
            legacy_trvs=self.trv_ids if maint else ()
        )
        if maint:
            # isfinite: Python's json happily round-trips NaN/Infinity, so a
            # corrupted store could otherwise poison comparisons downstream.
            if isinstance(maint.get("last"), int | float) and math.isfinite(
                maint["last"]
            ):
                self.maintenance.last_run = float(maint["last"])
            if isinstance(maint.get("rmot"), int | float) and math.isfinite(
                maint["rmot"]
            ):
                self._adaptation.rmot = float(maint["rmot"])
            for k, v in finite_floats(maint.get("ac_bias_integral")).items():
                if k in managed:
                    self.device_runtime(k).ac_bias_integral = v
            if isinstance(demand := maint.get("last_demand"), dict):
                # StrEnum members compare equal to their string values, so the
                # raw persisted strings can be checked against the enum itself.
                for k, v in demand.items():
                    if k in managed and v in set(Demand):
                        self.device_runtime(k).demand = Demand(v)
            self._last_decimal = finite_floats(maint.get("last_decimal"))

    @callback
    def _state_persist_data(self) -> dict[str, Any]:
        """Slow-state payload; LearnedStateStores calls this and dedupes."""
        return {
            "last": self.maintenance.last_run,
            "rmot": self._adaptation.rmot,
            "ac_bias_integral": {
                k: rt.ac_bias_integral for k, rt in self._devices.items()
            },
            "last_demand": {k: rt.demand.value for k, rt in self._devices.items()},
            "last_decimal": {
                k: v for k, v in self._last_decimal.items() if k in self._tracked
            },
        }

    @callback
    def _mpc_persist_data(self) -> dict[str, Any]:
        """Learned-MPC payload; LearnedStateStores calls this and dedupes."""
        return {
            trv_id: controller.to_dict()
            for trv_id, rt in self._devices.items()
            if (controller := rt.mpc) is not None
        }

    @property
    def _options(self) -> dict[str, object]:
        """Merged config: options override the original setup data."""
        return {**self.entry.data, **self.entry.options}

    def _id_list(self, key: str) -> list[str]:
        """Read a configured list of entity ids (defensively typed)."""
        value = self._options.get(key)
        return [str(item) for item in value] if isinstance(value, list) else []

    @property
    def trv_ids(self) -> list[str]:
        """Managed radiator-valve entities."""
        return self._id_list(CONF_TRVS)

    @property
    def ac_ids(self) -> list[str]:
        """Managed air-conditioner entities."""
        return self._id_list(CONF_ACS)

    @property
    def device_ids(self) -> list[str]:
        """All managed climate entities (TRVs followed by ACs)."""
        return [*self.trv_ids, *self.ac_ids]

    @property
    def ac_drain_sensor(self) -> str | None:
        """The optional binary_sensor flagging a full AC condensate tank."""
        value = self._options.get(CONF_AC_DRAIN_SENSOR)
        return value if isinstance(value, str) and value else None

    @property
    def ac_drain_protection_available(self) -> bool:
        """Whether the drain toggle/grace entities are worth creating.

        Only when a drain sensor is configured *and* there's an AC to protect —
        the feature is a no-op otherwise.
        """
        return self.ac_drain_sensor is not None and bool(self.ac_ids)

    @property
    def enabled_presets(self) -> list[str]:
        """Named presets the user chose to expose (default: all)."""
        return enabled_presets(self._options)

    @property
    def expose_area_climates(self) -> bool:
        """Whether to create per-area child devices and climate entities."""
        value = self._options.get(CONF_EXPOSE_AREA_CLIMATES)
        return value if isinstance(value, bool) else True

    @property
    def outdoor_sensor(self) -> str | None:
        """The user-selected outdoor temperature sensor, if any."""
        value = self._options.get(CONF_OUTDOOR_SENSOR)
        return value if isinstance(value, str) else None

    @property
    def home_temp_sensor(self) -> str | None:
        """The user-provided whole-home average temperature sensor, if any."""
        value = self._options.get(CONF_HOME_TEMP_SENSOR)
        return value if isinstance(value, str) and value else None

    @property
    def home_humidity_sensor(self) -> str | None:
        """The user-provided whole-home average humidity sensor, if any."""
        value = self._options.get(CONF_HOME_HUMIDITY_SENSOR)
        return value if isinstance(value, str) and value else None

    @property
    def weather_entity(self) -> str | None:
        """The user-selected weather entity (forecast source), if any."""
        value = self._options.get(CONF_WEATHER_ENTITY)
        return value if isinstance(value, str) else None

    def _hint_tuple(self, key: str, default: tuple[str, ...]) -> tuple[str, ...]:
        """Parse a comma-separated hint string from options, else the default."""
        raw = self._options.get(key)
        if isinstance(raw, str):
            parts = tuple(h.strip().lower() for h in raw.split(",") if h.strip())
            if parts:
                return parts
        return default

    @property
    def valve_hints(self) -> tuple[str, ...]:
        """Name hints used to discover a TRV's valve-opening number entity."""
        return self._hint_tuple(CONF_VALVE_HINTS, VALVE_OPENING_HINTS)

    @property
    def calibration_hints(self) -> tuple[str, ...]:
        """Name hints used to discover a TRV's local-calibration number entity."""
        return self._hint_tuple(CONF_CALIBRATION_HINTS, LOCAL_CALIBRATION_HINTS)

    async def _async_update_data(self) -> SmartClimateData:
        """Resolve sensors and aggregates, keep listeners in sync, and actuate."""
        self._cycle_context = self._pending_context
        self._pending_context = None
        try:
            return await self._async_run_cycle()
        except BaseException:
            self._cycle_context = None
            raise

    async def _async_run_cycle(self) -> SmartClimateData:
        """Build the snapshot, keep subscriptions current, and run control."""
        max_age_min = clamped_number_value(
            self.hass, self.entry.entry_id, "sensor_max_age"
        )
        data = build_snapshot(
            self.hass,
            self.device_ids,
            outdoor_sensor=self.outdoor_sensor,
            home_temp_sensor=self.home_temp_sensor,
            home_humidity_sensor=self.home_humidity_sensor,
            max_age_seconds=max_age_min * 60.0,
            last_decimal=self._last_decimal,
            muted_areas=self.areas.muted_area_ids(),
        )
        data = replace(data, status=self._compute_status(data))
        self._update_temp_slope(data.home_avg_temperature)
        # Track the drain sensor too, so a full-tank trip (or its clear)
        # triggers a refresh rather than waiting for the next keepalive.
        tracked = data.tracked_entities
        if (drain := self.ac_drain_sensor) is not None:
            tracked = tracked | {drain}
        self._ensure_subscription(tracked)
        self._windows.prune(
            r.area_id for r in data.readings.values() if r.area_id is not None
        )
        # Actuation must never break the read-only snapshot/update — but a
        # *repeatedly* failing control loop must not stay silent in the log
        # either: count consecutive failures and raise a repair past the
        # threshold, cleared by the next clean cycle.
        try:
            await self._async_control(data)
        except Exception:
            self._control_failures += 1
            _LOGGER.exception(
                "climate_orchestrator: control cycle failed (%d consecutive)",
                self._control_failures,
            )
        else:
            self._control_failures = 0
        toggle_issue(
            self.hass,
            "control_loop_failing",
            self._control_failures >= CONTROL_FAILURE_ISSUE_THRESHOLD,
            "control_loop_failing",
        )
        return data

    # --- Control / actuation -------------------------------------------------

    @callback
    def _outdoor_temp(self) -> float | None:
        """Read the configured outdoor temperature sensor, if any."""
        sensor = self.outdoor_sensor
        value = float_state(self.hass, sensor)
        if sensor is None or value is None:
            return None
        return sensor_celsius(self.hass, sensor, value)

    @callback
    def _update_temp_slope(self, home_temp: float | None) -> None:
        """Record the latest home-average temperature and recompute the slope."""
        if home_temp is None:
            return
        now = time.monotonic()
        self._temp_samples.append((now, home_temp))
        cutoff = now - _SLOPE_WINDOW_SECONDS
        while self._temp_samples and self._temp_samples[0][0] < cutoff:
            self._temp_samples.popleft()
        # (The sample-count cap is the deque's maxlen — enforced even when
        # this method isn't reached for a while.)
        self._temp_slope = temperature_slope_per_min(self._temp_samples)

    @callback
    def restart_temperature_slope(self) -> None:
        """Forget the samples; a step in the home average is not a slope."""
        self._temp_samples.clear()

    @property
    def temperature_slope(self) -> float | None:
        """Latest home-average temperature slope in K/min (diagnostic)."""
        return self._temp_slope

    @callback
    def mpc_state(self, trv_id: str) -> MpcController | None:
        """Return the MPC controller learned for a TRV, if any (diagnostics)."""
        runtime = self._devices.get(trv_id)
        return runtime.mpc if runtime else None

    @callback
    def mpc_diagnostics(self) -> dict[str, dict[str, float | int | None]]:
        """Learned MPC parameters per TRV (gain, loss, fit errors, samples).

        ``params`` is pinned per controller (an atomic read of the frozen
        pair) so a re-identification on the executor thread can't hand back a
        gain from one fit with a loss from the next during a diagnostics dump.
        """
        return {
            trv_id: {
                "gain": (params := controller.params).gain,
                "loss": params.loss,
                "model_error": controller.fit_rmse(),
                "relative_fit_error": controller.relative_fit_error(),
                "samples": len(controller.history),
            }
            for trv_id, rt in self._devices.items()
            if (controller := rt.mpc) is not None
        }

    @callback
    def _cycle_minutes(self) -> float:
        """Minutes since the last control cycle (for MPC), with a sane default."""
        now = time.monotonic()
        if self._last_cycle is None:
            self._last_cycle = now
            return UPDATE_INTERVAL_SECONDS / 60.0
        elapsed = (now - self._last_cycle) / 60.0
        self._last_cycle = now
        return elapsed if elapsed > 0 else UPDATE_INTERVAL_SECONDS / 60.0

    @callback
    def _request_window_recheck(self) -> None:
        """Refresh control when a window's grace delay elapses (WindowMonitor)."""
        self._request_refresh_with_context(
            self._windows.recheck_context, "window recheck refresh"
        )

    @callback
    def _request_drain_recheck(self) -> None:
        """Refresh control when the drain grace window elapses (DrainMonitor)."""
        self._request_refresh_with_context(
            self._drain.active_context, "drain recheck refresh"
        )

    @callback
    def _drain_blocking(self, settings: RuntimeSettings) -> bool:
        """Whether a full condensate tank should hold the AC off this cycle.

        Reads the configured drain sensor (active = ``on``; an unknown or
        unavailable sensor is treated as *not* active, so a flaky sensor never
        cuts cooling) and applies the debounced grace window. With no sensor or
        the protection switch off, the monitor is reset so re-enabling starts a
        fresh grace period.
        """
        sensor = self.ac_drain_sensor
        if sensor is None or not settings.ac_drain_protection:
            self._drain.blocks(active=False, grace_seconds=0.0)
            return False
        state = self.hass.states.get(sensor)
        active = state is not None and state.state == STATE_ON
        return self._drain.blocks(
            active=active,
            grace_seconds=settings.ac_drain_grace * 60.0,
            context=self._cycle_context,
        )

    @callback
    def _drain_sensor_unavailable(self, settings: RuntimeSettings) -> bool:
        """Whether drain protection is on but its sensor can't be read.

        Protection then fails open (never cuts cooling), so it's silently inert
        despite being configured — the case the ``ac_drain_sensor_unavailable``
        repair surfaces. Only meaningful with a sensor configured, an AC to
        protect, and the toggle on.
        """
        sensor = self.ac_drain_sensor
        if sensor is None or not settings.ac_drain_protection or not self.ac_ids:
            return False
        state = self.hass.states.get(sensor)
        return state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN)

    @callback
    def _compute_status(self, data: SmartClimateData) -> Status:
        """Classify the orchestrator as initializing / ok / degraded.

        With nothing managed there's nothing to warm up (``OK``). The warm-up
        has two independent legs: a usable home temperature, and every managed
        device having reported in at least once. Area sensors usually beat the
        devices by tens of seconds after a restart, so a still-joining device
        keeps us ``INITIALIZING`` for the rest of the grace window rather than
        flashing ``DEGRADED``. A device that *was* seen and then went away is
        genuine degradation, grace window or not — and once the window elapses,
        whatever is still missing is a real fault (``DEGRADED``).
        """
        if not self.device_ids:
            return Status.OK
        if data.home_avg_temperature is not None:
            self._ever_ready = True
        unavailable = set(data.unavailable_devices)
        self._seen_available |= set(self.device_ids) - unavailable
        in_grace = time.monotonic() - self._started < STARTUP_GRACE_SECONDS
        if unavailable & self._seen_available or not in_grace:
            ok = self._ever_ready and not unavailable
            return Status.OK if ok else Status.DEGRADED
        if self._ever_ready and not unavailable:
            return Status.OK
        return Status.INITIALIZING

    @property
    def comfort_influence(self) -> float:
        """The comfort-index humidity influence factor (live)."""
        return clamped_number_value(
            self.hass, self.entry.entry_id, "comfort_humidity_influence"
        )

    @property
    def running_mean_outdoor(self) -> float | None:
        """Running-mean outdoor temperature driving adaptive comfort (°C)."""
        return self._adaptation.rmot

    @property
    def adaptive_band_high(self) -> float | None:
        """Would-be cool edge after the adaptive-comfort shift (preview).

        Only the cool edge is ever relaxed; the heat edge is never touched, so
        there is no matching "low" accessor.
        """
        return self._adaptation.adaptive_band_high

    @callback
    def _headline_reason(self, hvac_mode: str, decisions: list[DeviceDecision]) -> str:
        """Summarize a slice of per-device decisions into one reason code."""
        if hvac_mode == HVACMode.OFF:
            return "off"
        if not decisions:
            return "idle"
        reasons = {d.reason for d in decisions}
        if reasons == {"room_off"}:
            return "room_off"
        if any(d.demand is Demand.HEAT for d in decisions):
            return "frost_protection" if "frost_protection" in reasons else "heating"
        if any(d.demand is Demand.COOL for d in decisions):
            return "cooling"
        if any(d.dry_mode for d in decisions):
            return "dehumidifying"
        for reason in (
            "drain_full",
            "window_open",
            "outdoor_gating",
            "manual_override",
            "unavailable",
            "no_data",
        ):
            if reason in reasons:
                return reason
        return "idle"

    @callback
    def hvac_action_reason(self) -> str:
        """Return a single headline reason for the current heat/cool/idle state."""
        return self._headline_reason(
            self.areas.master_hvac_mode(), list(self.last_decisions.values())
        )

    @callback
    def area_action_reason(self, area_id: str) -> str:
        """Return the headline reason scoped to devices in ``area_id``."""
        area_devices = set(self.areas.area_device_ids(area_id))
        decisions = [d for eid, d in self.last_decisions.items() if eid in area_devices]
        reason = self._headline_reason(self.areas.master_hvac_mode(), decisions)
        # An offline device is not why a muted room is idle.
        if reason == "unavailable" and any(d.reason == "room_off" for d in decisions):
            return "room_off"
        return reason

    @callback
    def device_reasons(self) -> dict[str, str]:
        """Per-device decision reasons, for the reason sensor's attributes."""
        return {key: d.reason for key, d in self.last_decisions.items()}

    # --- Per-device diagnostics / counters ----------------------------------

    @callback
    def _record_runtime(self, decisions: dict[str, DeviceDecision]) -> None:
        """Append a (monotonic, running?) sample per device, pruned to the window."""
        now = time.monotonic()
        cutoff = now - RUNTIME_WINDOW_SECONDS
        for entity_id, decision in decisions.items():
            running = decision.demand in (Demand.HEAT, Demand.COOL)
            samples = self.device_runtime(entity_id).run_samples
            samples.append(RuntimeSample(at=now, running=running))
            # Keep one sample before the cutoff so the integral spans the edge.
            while len(samples) > 1 and samples[1].at < cutoff:
                samples.popleft()

    @callback
    def device_action(self, entity_id: str) -> str:
        """Per-device action label (idle/heating/cooling/drying/off/unavailable)."""
        decision = self.last_decisions.get(entity_id)
        if decision is None:
            return "idle"
        if decision.reason == "unavailable":
            return "unavailable"
        if decision.reason in ("master_off", "room_off"):
            return "off"
        if decision.demand is Demand.HEAT:
            return "heating"
        if decision.demand is Demand.COOL:
            return "cooling"
        if decision.dry_mode:
            return "drying"
        return "idle"

    @callback
    def device_command_attrs(
        self, entity_id: str
    ) -> dict[str, str | float | bool | None]:
        """Return the last command sent to a device (mode + setpoint)."""
        runtime = self._devices.get(entity_id)
        command = runtime.command if runtime else None
        if command is None or runtime is None:
            return {}
        attrs: dict[str, str | float | bool | None] = {
            "commanded_mode": command.hvac_mode.value,
            "commanded_setpoint": command.target_temp,
        }
        if (until := runtime.override_until) is not None:
            attrs["manual_override"] = True
            attrs["manual_override_remaining_min"] = round(
                max(until - time.monotonic(), 0.0) / 60.0, 1
            )
        return attrs

    @callback
    def valve_position(self, entity_id: str) -> float | None:
        """Last commanded valve opening (%) for a TRV in MPC mode, else None."""
        runtime = self._devices.get(entity_id)
        valve = runtime.valve if runtime else None
        return None if valve is None else round(valve * 100.0, 1)

    @callback
    def device_runtime_fraction(self, entity_id: str) -> float | None:
        """Fraction of the trailing window the device was running (0..1)."""
        runtime = self._devices.get(entity_id)
        if runtime is None:
            return None
        return runtime_fraction(
            list(runtime.run_samples), time.monotonic(), RUNTIME_WINDOW_SECONDS
        )

    @callback
    def device_cycles_per_hour(self, entity_id: str) -> float | None:
        """Off->on starts per hour over the trailing window."""
        runtime = self._devices.get(entity_id)
        if runtime is None:
            return None
        return cycles_per_hour(
            list(runtime.run_samples), time.monotonic(), RUNTIME_WINDOW_SECONDS
        )

    @callback
    def frost_active(self) -> bool:
        """Whether any device is currently in forced frost-protection heating."""
        return any(d.reason == "frost_protection" for d in self.last_decisions.values())

    @callback
    def dew_point_active(self) -> bool:
        """Whether any AC is currently running dry mode for the dew-point guard."""
        return any(d.dry_mode for d in self.last_decisions.values())

    @callback
    def _ac_bias(
        self,
        entity_id: str,
        kind: DeviceKind,
        decision: DeviceDecision,
        reading: DeviceReading,
        ctx: CycleContext,
    ) -> float:
        """Effective AC setpoint bias, adapted by integral feedback if enabled.

        Heaters always use the plain base bias (it's ignored for them anyway).
        For an AC, the bias used *this* cycle reflects the accumulated integral;
        the accumulator is then advanced for next cycle from the current error.
        """
        settings = ctx.settings
        base = settings.ac_setpoint_bias
        if kind is not DeviceKind.COOLER or not settings.self_tuning_ac_bias:
            return base

        runtime = self.device_runtime(entity_id)
        integral = runtime.ac_bias_integral
        max_add = max(0.0, settings.ac_setpoint_bias_max - base)
        bias = effective_bias(base, integral, settings.ac_setpoint_bias_max)

        room = reading.area_temperature
        if room is None:
            # Fall back to *this* cycle's home average (ctx.data), not the
            # previously published self.data — the integral error should be
            # computed against the readings the rest of the cycle acts on.
            room = ctx.data.home_avg_temperature
        if room is not None:
            runtime.ac_bias_integral = update_bias_integral(
                integral,
                error=room - ctx.band.cool_target(settings.tolerance),
                dt_min=ctx.dt_min,
                ki=ADAPTIVE_BIAS_KI,
                max_add=max_add,
                cooling=decision.demand is Demand.COOL,
                decay=ADAPTIVE_BIAS_DECAY,
            )
        return bias

    @callback
    def _throttle_ac_setpoint(
        self, entity_id: str, command: DeviceCommand
    ) -> DeviceCommand:
        """Hold an AC's cooling setpoint between cycles to avoid write spam.

        Non-cooling commands pass through and reset the throttle (so the next
        cooling run writes fresh). A cooling command may have its setpoint
        replaced with the previously written value per ``throttle_setpoint``.
        """
        runtime = self.device_runtime(entity_id)
        if command.hvac_mode is not Mode.COOL or command.target_temp is None:
            runtime.ac_setpoint = None
            return command
        prev = runtime.ac_setpoint
        value, ts = throttle_setpoint(
            prev.value if prev else None,
            prev.written_at if prev else None,
            command.target_temp,
            time.monotonic(),
            min_change=AC_SETPOINT_MIN_CHANGE,
            min_interval_s=AC_SETPOINT_MIN_INTERVAL_SECONDS,
            keepalive_s=AC_SETPOINT_KEEPALIVE_SECONDS,
        )
        runtime.ac_setpoint = AcSetpoint(value=value, written_at=ts)
        if value != command.target_temp:
            return replace(command, target_temp=value)
        return command

    def _control_one(
        self,
        entity_id: str,
        kind: DeviceKind,
        reading: DeviceReading,
        global_input: GlobalInput,
        *,
        window_open: bool,
        other_window_open: bool,
        ctx: CycleContext,
    ) -> tuple[DeviceDecision, list[tuple[str, Coroutine[Any, Any, None]]]]:
        """Decide one device and build its ``(entity_id, write)`` pairs.

        Updates the device's runtime latch/last-command as a side effect.
        Returning the writes *paired* with the entity id (instead of appending
        to two parallel lists) keeps the failure-logging zip structurally
        impossible to desynchronize when calibration adds extra writes.
        """
        runtime = self.device_runtime(entity_id)
        area_id = reading.area_id
        offset = area_band_offset(self.hass, self.entry.entry_id, area_id)
        room_off = area_id is not None and not self.areas.is_area_enabled(area_id)
        if area_id is not None:
            ctx = replace(ctx, band=self.areas.area_band(area_id))
            global_input = replace(global_input, band=ctx.band)
            if self.areas.area_boost_direction(area_id) is not None:
                # One room cannot move the home average to its boosted target,
                # so with the home trigger on, the boost would not stop there.
                global_input = replace(global_input, home_trigger=False)
        decision = decide(
            DeviceInput(
                key=entity_id,
                kind=kind,
                available=reading.available,
                local_temp=reading.area_temperature,
                local_humidity=reading.area_humidity,
                window_open=window_open,
                other_window_open=other_window_open,
                previous=runtime.demand,
                offset=offset,
                room_off=room_off,
            ),
            global_input,
        )
        runtime.demand = decision.demand
        if not reading.available:
            # Excluded this cycle, but its latch is preserved.
            self._supervisor.handle_unavailable(
                entity_id, runtime, context=self._cycle_context
            )
            return decision, []
        if self._supervisor.override_active(
            entity_id, runtime, decision, context=self._cycle_context
        ):
            # A human adjusted this device: keep deciding (the hysteresis
            # latch stays current for the handback) but write nothing — no
            # command, no MPC observe/valve, no bias update, no watchdog.
            return (
                replace(
                    decision,
                    demand=Demand.IDLE,
                    dry_mode=False,
                    reason="manual_override",
                ),
                [],
            )
        # Same two cases where the engine ignores the offset: it judges the home
        # average unshifted, and a cold offset must not weaken frost heating.
        if (
            reading.area_temperature is not None
            and decision.reason != "frost_protection"
        ):
            ctx = replace(ctx, band=ctx.band.shifted(offset))
        adapter = ClimateAdapter(self.hass, entity_id)
        device_state = adapter.read()
        command = build_command(
            decision,
            kind,
            band=ctx.band,
            ac_setpoint_bias=self._ac_bias(entity_id, kind, decision, reading, ctx),
            caps=adapter.capabilities(),
            tolerance=ctx.settings.tolerance,
            device_current_temp=device_state.current_temp,
            room_temp=ctx.room_effective(reading),
        )
        command = self._throttle_ac_setpoint(entity_id, command)
        runtime.command = command
        if reconcile(
            device_state, command, step=adapter.capabilities().write_step
        ) != Writes(None, None):
            runtime.commanded_at = time.monotonic()
        self._supervisor.watch_compliance(
            entity_id,
            runtime,
            device_state.hvac_mode,
            command.hvac_mode.value,
            context=self._cycle_context,
        )
        writes: list[tuple[str, Coroutine[Any, Any, None]]] = [
            (entity_id, adapter.apply(command, context=self._cycle_context))
        ]
        if kind is DeviceKind.HEATER:
            writes += [
                (entity_id, coro)
                for coro in self.calibration.writes(
                    entity_id, decision, reading, ctx, adapter
                )
            ]
            if ctx.settings.calibration_mode != CALIBRATION_MPC:
                # Not driving the model this cycle — its poor-fit assessment no
                # longer applies, so drop any streak/repair (it's re-evaluated
                # afresh whenever MPC mode resumes).
                self.calibration.clear_poor_fit(entity_id)
        return decision, writes

    @callback
    def _raise_capability_issues(
        self, settings: RuntimeSettings, data: SmartClimateData
    ) -> None:
        """Flag AC-dependent settings that can't act on the configured hardware.

        Capabilities come from each AC's reported ``hvac_modes``, so only
        *available* ACs are inspected (an offline one's modes are unknown).
        """
        ac_ids = self.ac_ids
        available = [
            eid
            for eid in ac_ids
            if (reading := data.readings.get(eid)) is not None and reading.available
        ]
        caps = [ClimateAdapter(self.hass, eid).capabilities() for eid in available]
        capability_issues(
            self.hass,
            settings,
            acs_configured=bool(ac_ids),
            any_available_ac=bool(available),
            any_ac_can_heat=any(c.can_heat for c in caps),
            any_ac_can_dry=any(c.can_dry for c in caps),
            settled=not data.initializing,
        )

    async def _async_control(self, data: SmartClimateData) -> None:
        """Decide per device, apply commands, and run TRV calibration."""
        if self.control_paused:
            return
        settings = self._cycle_settings = resolve_settings(
            self.hass, self.entry.entry_id
        )
        await self.calibration.async_adopt_legacy_numbers(data)
        if not self.maintenance.running:
            await self.calibration.async_restore_unused_numbers(
                context=self._cycle_context
            )
        await self._adaptation.refresh_forecast(settings, self.weather_entity)
        dt_min = self._cycle_minutes()
        master = self.areas.master()
        hvac_mode, base_band = master.hvac_mode, master.base_band
        outdoor = self._outdoor_temp()
        self._adaptation.update(base_band, outdoor, settings, dt_min)
        band = self.areas.master_display_band()
        environment_issues(
            self.hass,
            settings,
            data,
            base_band,
            outdoor_sensor=self.outdoor_sensor,
            weather_entity=self.weather_entity,
            forecast_failing=self._adaptation.is_forecast_failing(
                threshold=FORECAST_FAILURE_SECONDS
            ),
            drain_sensor_unavailable=self._drain_sensor_unavailable(settings),
            has_devices=bool(self.device_ids),
        )
        self._raise_capability_issues(settings, data)
        global_input = _build_global_input(
            settings,
            band,
            data,
            outdoor,
            master_off=hvac_mode == HVACMode.OFF,
            drain_blocking=self._drain_blocking(settings),
        )
        ctx = CycleContext(
            settings=settings,
            band=band,
            outdoor=outdoor,
            dt_min=dt_min,
            data=data,
        )
        trvs = set(self.trv_ids)
        # Debounced window-open per device, plus the set of areas with a window
        # open — so a cooler exempted via `ac_ignore_window` can ignore its own
        # area's window yet still be suppressed by a window open in another room.
        delay_s = settings.window_open_delay * 60.0
        window_state = {
            eid: self._windows.suppresses(reading, delay_s, context=self._cycle_context)
            for eid in self.device_ids
            if (reading := data.readings.get(eid)) is not None
        }
        # Area-less devices can't open a window for "another room": filter the
        # None area explicitly (today window_open is only ever set per-area,
        # but that invariant lives three files away — make it local).
        open_areas = {
            area_id
            for eid, opened in window_state.items()
            if opened and (area_id := data.readings[eid].area_id) is not None
        }
        decisions: dict[str, DeviceDecision] = {}
        writes: list[tuple[str, Coroutine[Any, Any, None]]] = []
        for entity_id in self.device_ids:
            reading = data.readings.get(entity_id)
            if reading is None:
                continue
            decision, device_writes = self._control_one(
                entity_id,
                DeviceKind.HEATER if entity_id in trvs else DeviceKind.COOLER,
                reading,
                global_input,
                window_open=window_state.get(entity_id, False),
                other_window_open=any(a != reading.area_id for a in open_areas),
                ctx=ctx,
            )
            decisions[entity_id] = decision
            writes.extend(device_writes)

        self.last_decisions = decisions
        self._record_runtime(decisions)
        await self._apply_writes(writes)
        self._events.dispatch_cycle(
            data, window_state, settings, decisions, context=self._cycle_context
        )
        self._stores.maybe_persist()
        self.maintenance.maybe_start(settings, decisions)

    async def _apply_writes(
        self, writes: list[tuple[str, Coroutine[Any, Any, None]]]
    ) -> None:
        """Run the cycle's writes in parallel, latching per-device failures.

        Every write is isolated (``return_exceptions=True``), so one device
        erroring can never abort the others. Failures log once per outage,
        not once per cycle — a device that stays down would otherwise emit a
        warning every ``UPDATE_INTERVAL``.
        """
        if not writes:
            return
        results = await asyncio.gather(
            *(coro for _, coro in writes), return_exceptions=True
        )
        failures: dict[str, Exception] = {}
        for (entity_id, _), result in zip(writes, results, strict=True):
            if isinstance(result, Exception):
                failures.setdefault(entity_id, result)
        for entity_id in {eid for eid, _ in writes}:
            runtime = self.device_runtime(entity_id)
            if (error := failures.get(entity_id)) is not None:
                if not runtime.command_failing:
                    runtime.command_failing = True
                    _LOGGER.warning(
                        "climate_orchestrator: failed to command %s: %s "
                        "(suppressing repeats until it recovers)",
                        entity_id,
                        error,
                    )
            elif runtime.command_failing:
                runtime.command_failing = False
                _LOGGER.info(
                    "climate_orchestrator: %s is accepting commands again",
                    entity_id,
                )

    @callback
    def _ensure_subscription(self, tracked: frozenset[str]) -> None:
        """(Re)subscribe to state changes when the tracked set changes."""
        if tracked == self._tracked and self._unsub_state is not None:
            return
        if self._unsub_state is not None:
            self._unsub_state()
            self._unsub_state = None
        self._tracked = tracked
        if tracked:
            self._unsub_state = async_track_state_change_event(
                self.hass, list(tracked), self._handle_state_event
            )

    @callback
    def _handle_state_event(self, event: Event[EventStateChangedData]) -> None:
        """Trigger a (debounced) refresh when a tracked entity changes."""
        self._supervisor.detect_override(event, self._devices, self.device_ids)
        self._request_refresh_with_context(event.context, "state-change refresh")

    @callback
    def clear_manual_overrides(
        self, reason: str, *, context: Context | None = None
    ) -> None:
        """End every active override (the user reasserted whole-home intent)."""
        self._supervisor.clear_overrides(self._devices, reason, context=context)

    @callback
    def clear_area_overrides(
        self, area_id: str, reason: str, *, context: Context | None = None
    ) -> None:
        """End active overrides on devices belonging to ``area_id`` only."""
        self._supervisor.clear_overrides(
            self._devices,
            reason,
            entity_ids=set(self.areas.area_device_ids(area_id)),
            context=context,
        )

    # --- Services ---------------------------------------------

    async def async_reset_mpc(
        self,
        trv_ids: list[str] | None = None,
        *,
        context: Context | None = None,
    ) -> None:
        """Forget learned MPC state for some/all TRVs and re-run control."""
        # Not ``or``: an empty list is a room without a TRV, not the whole home.
        targets = self.trv_ids if trv_ids is None else trv_ids
        for trv_id in targets:
            if (runtime := self._devices.get(trv_id)) is not None:
                runtime.mpc = None
                runtime.valve = None
        await self._stores.save_mpc_now()
        await self.async_request_refresh_with_context(context)

    async def async_shutdown(self) -> None:
        """Cancel listeners, flush MPC state, and shut the coordinator down."""
        if self._unsub_state is not None:
            self._unsub_state()
            self._unsub_state = None
        self._windows.shutdown()
        self._drain.shutdown()
        # Repairs are keyed by DOMAIN, not the entry, so they'd outlive an
        # unload/removal as orphaned notices — clear them all (per-device and
        # whole-entry) on the way out.
        clear_all_issues(self.hass, self.device_ids)
        if any(rt.mpc is not None for rt in self._devices.values()):
            await self._stores.save_mpc_now()
        # The rate limiter may be holding back slow-moving state — flush it
        # now that we're going away for real.
        await self._stores.save_state_now()
        await super().async_shutdown()

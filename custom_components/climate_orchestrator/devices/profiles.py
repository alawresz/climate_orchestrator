"""Per-device behaviour profiles: the seam for hardware quirks.

A ``DeviceProfile`` captures everything that varies between climate devices —
which attributes carry the room temperature and setpoint, how to read
capabilities, and which ``number`` entities back valve/calibration control — as
a plain value object rather than conditionals scattered through the adapter and
coordinator. The default ``GENERIC`` profile reproduces the integration's
historical behaviour exactly; concrete profiles override only what differs and
are matched by ``(integration, manufacturer, model)`` from the device registry.

See ``docs/decisions/0001-device-profiles.md`` for the rationale, and
``docs/project/adding-hardware.md`` for how to add a profile.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from homeassistant.const import (
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfTemperature,
)
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from ..const import MAX_TEMP, MIN_TEMP, TARGET_TEMP_STEP
from ..util import as_float, to_celsius
from .model import AdapterCapabilities, DeviceState
from .trv import LOCAL_CALIBRATION_HINTS, VALVE_OPENING_HINTS

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from homeassistant.core import HomeAssistant

# Home Assistant shows setpoints as whole degrees Fahrenheit, so 20.5 °C reads back
# up to 0.5 °F (0.28 K) off. A lower limit writes the setpoint again every cycle; a
# higher one misses a change of 1 °F (0.56 K).
_FAHRENHEIT_WRITE_STEP = 0.3


def _celsius(value: object, unit: str) -> float | None:
    number = as_float(value)
    return None if number is None else to_celsius(number, unit)


@dataclass(frozen=True, slots=True)
class DeviceProfile:
    """How to read and discover one class of climate device or room sensor.

    All fields default to the standard Home Assistant climate contract, so the
    bare ``DeviceProfile()`` *is* the generic profile. A concrete profile sets
    only the fields that differ for its hardware.
    """

    name: str = "generic"
    # Attribute names carrying the room temperature and the active setpoint.
    current_temp_attr: str = "current_temperature"
    target_temp_attr: str = "temperature"
    # Per-model valve / local-calibration number-name hints. ``None`` defers to
    # the user-configured (or global default) hints; a tuple overrides them.
    valve_hints: tuple[str, ...] | None = None
    calibration_hints: tuple[str, ...] | None = None
    # A sensor that at times repeats its reading without the decimals.
    cuts_off_decimals: bool = False

    def read(
        self,
        state: str | None,
        attrs: Mapping[str, Any],
        unit: str = UnitOfTemperature.CELSIUS,
    ) -> DeviceState:
        """Snapshot the device; ``unit`` is the unit of its temperatures."""
        if state is None or state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return DeviceState(
                available=False, hvac_mode=None, current_temp=None, target_temp=None
            )
        return DeviceState(
            available=True,
            hvac_mode=state,
            current_temp=_celsius(attrs.get(self.current_temp_attr), unit),
            target_temp=_celsius(attrs.get(self.target_temp_attr), unit),
        )

    def capabilities(
        self, attrs: Mapping[str, Any], unit: str = UnitOfTemperature.CELSIUS
    ) -> AdapterCapabilities:
        """Detect what the device supports from its reported attributes."""
        modes = attrs.get("hvac_modes") or []
        min_temp = _celsius(attrs.get("min_temp"), unit)
        max_temp = _celsius(attrs.get("max_temp"), unit)
        # Home Assistant does not convert the step, so its unit is not known.
        # Read as Celsius, each setpoint is one that a Celsius device can hold.
        step = as_float(attrs.get("target_temp_step")) or TARGET_TEMP_STEP
        return AdapterCapabilities(
            can_heat="heat" in modes,
            can_cool="cool" in modes,
            can_dry="dry" in modes,
            min_temp=MIN_TEMP if min_temp is None else min_temp,
            max_temp=MAX_TEMP if max_temp is None else max_temp,
            target_step=step,
            write_step=(
                step
                if unit == UnitOfTemperature.CELSIUS
                else min(step, _FAHRENHEIT_WRITE_STEP)
            ),
        )

    def resolve_valve_hints(self, configured: tuple[str, ...]) -> tuple[str, ...]:
        """Valve-number hints for this device (profile override, else config)."""
        return self.valve_hints if self.valve_hints is not None else configured

    def resolve_calibration_hints(self, configured: tuple[str, ...]) -> tuple[str, ...]:
        """Calibration-number hints for this device (profile override, else config)."""
        return (
            self.calibration_hints if self.calibration_hints is not None else configured
        )


# The default: the standard climate contract, i.e. today's behaviour.
GENERIC = DeviceProfile()

# SONOFF TRVZB — the radiator valve this integration was built against. It
# speaks the standard climate contract, so only its discovery hints differ from
# generic (the canonical Zigbee2MQTT number names). Reusing the shared hint
# tuples keeps behaviour identical to the pre-profile defaults.
SONOFF_TRVZB = DeviceProfile(
    name="sonoff_trvzb",
    valve_hints=VALVE_OPENING_HINTS,
    calibration_hints=LOCAL_CALIBRATION_HINTS,
)

AQARA_FP300 = DeviceProfile(name="aqara_fp300", cuts_off_decimals=True)


def _is_sonoff_trvzb(
    _integration: str | None, _manufacturer: str | None, model: str | None
) -> bool:
    """Match the SONOFF TRVZB by model, however the integration reports make."""
    return model is not None and "trvzb" in model


def _is_aqara_fp300(
    _integration: str | None, _manufacturer: str | None, model: str | None
) -> bool:
    """Match the display name (Zigbee2MQTT) or the raw Zigbee model (ZHA)."""
    return model is not None and (
        "fp300" in model or model == "lumi.sensor_occupy.agl8"
    )


# A matcher takes the lower-cased (integration, manufacturer, model) and says
# whether its profile applies. Tried in order; first match wins, GENERIC is the
# implicit fallback. Concrete entries are added as hardware support lands.
_PROFILES: tuple[tuple[Callable[..., bool], DeviceProfile], ...] = (
    (_is_sonoff_trvzb, SONOFF_TRVZB),
    (_is_aqara_fp300, AQARA_FP300),
)


def resolve_profile(
    *,
    integration: str | None,
    manufacturer: str | None,
    model: str | None,
) -> DeviceProfile:
    """Pick the profile for a device's identity, or ``GENERIC`` if none match."""
    ints = integration.lower() if integration else None
    manu = manufacturer.lower() if manufacturer else None
    mod = model.lower() if model else None
    for matches, profile in _PROFILES:
        if matches(ints, manu, mod):
            return profile
    return GENERIC


def profile_for_entity(hass: HomeAssistant, entity_id: str) -> DeviceProfile:
    """Resolve the profile for an entity via the device registry."""
    ent_reg = er.async_get(hass)
    entry = ent_reg.async_get(entity_id)
    if entry is None:
        return GENERIC
    manufacturer: str | None = None
    model: str | None = None
    if entry.device_id is not None:
        device = dr.async_get(hass).async_get(entry.device_id)
        # HA 2026.10+ can return a child device, which has no manufacturer or model.
        if isinstance(device, dr.DeviceEntry):
            manufacturer = device.manufacturer
            model = device.model
    return resolve_profile(
        integration=entry.platform, manufacturer=manufacturer, model=model
    )

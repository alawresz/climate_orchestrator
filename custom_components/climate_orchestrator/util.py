"""Small shared helpers for reading Home Assistant state defensively."""

from __future__ import annotations

import math

from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, State, callback
from homeassistant.util.unit_conversion import TemperatureConverter


def as_float(value: object) -> float | None:
    """Coerce a value to a *finite* ``float``, or ``None`` if it isn't one.

    ``float("nan")``/``float("inf")`` parse without raising, so a sensor
    reporting ``nan`` would otherwise slip through and silently poison every
    mean and comparison downstream. Non-finite values are rejected here, once,
    for every numeric read in the integration.
    """
    try:
        result = float(value)  # type: ignore[arg-type]
    except TypeError, ValueError:
        return None
    return result if math.isfinite(result) else None


@callback
def float_state(hass: HomeAssistant, entity_id: str | None) -> float | None:
    """Read an entity's state as a float; ``None`` if absent/unknown/non-numeric.

    The one idiom for every numeric state read, so missing, unavailable,
    unknown, and garbage states all degrade the same way everywhere.
    """
    if entity_id is None:
        return None
    state = hass.states.get(entity_id)
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return None
    return as_float(state.state)


def finite_floats(value: object) -> dict[str, float]:
    """Keep the usable numbers of a persisted mapping, which may be corrupt."""
    if not isinstance(value, dict):
        return {}
    return {
        k: float(v)
        for k, v in value.items()
        if isinstance(v, int | float) and math.isfinite(v)
    }


def to_celsius(value: float, unit: str | None) -> float:
    """Convert a temperature to Celsius, the unit of all control code.

    An unknown unit leaves the value as it is.
    """
    if (
        unit == UnitOfTemperature.CELSIUS
        or unit not in TemperatureConverter.VALID_UNITS
    ):
        return value
    # Rounding removes float noise: 69.8 °F must give 21.0, not 20.999999999999996.
    return round(
        TemperatureConverter.convert(value, unit, UnitOfTemperature.CELSIUS), 2
    )


def band_edge(state: State, attribute: str, unit: str) -> float | None:
    """Read a band edge of the master climate state in Celsius.

    Only the standard attribute is converted by Home Assistant; our own
    ``base_`` one always carries Celsius.
    """
    if (base := as_float(state.attributes.get(f"base_{attribute}"))) is not None:
        return base
    value = as_float(state.attributes.get(attribute))
    return None if value is None else to_celsius(value, unit)


def from_celsius(value: float, unit: str) -> float:
    """Convert a Celsius temperature to ``unit``."""
    if unit == UnitOfTemperature.CELSIUS:
        return value
    return round(
        TemperatureConverter.convert(value, UnitOfTemperature.CELSIUS, unit), 2
    )


@callback
def sensor_celsius(hass: HomeAssistant, entity_id: str, value: float) -> float:
    """Convert a sensor's value from its own unit, else from the system unit."""
    state = hass.states.get(entity_id)
    unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT) if state else None
    return to_celsius(value, unit or hass.config.units.temperature_unit)

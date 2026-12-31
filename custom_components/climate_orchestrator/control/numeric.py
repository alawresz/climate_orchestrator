"""Tiny numeric helpers shared by the pure control and device modules."""

from __future__ import annotations

_HANDLE_EPSILON = 1e-6


def clamp(value: float, lo: float, hi: float) -> float:
    """Clamp ``value`` to the closed interval ``[lo, hi]``.

    Callers guarantee ``lo <= hi``; if they ever cross, the lower bound wins —
    matching the ``max(lo, min(hi, value))`` idiom this replaces.
    """
    return max(lo, min(hi, value))


def snap_and_clamp(value: float, *, step: float, lo: float, hi: float) -> float:
    """Snap ``value`` to multiples of ``step`` and clamp into ``[lo, hi]``."""
    snapped = round(value / step) * step if step > 0 else value
    return clamp(snapped, lo, hi)


def push_band_edge(
    heat: float,
    cool: float,
    *,
    direction: str,
    offset: float,
    min_temp: float,
    max_temp: float,
) -> tuple[float, float]:
    """Push the demanded edge of a ``(heat, cool)`` band by ``offset``.

    Heat boost raises ``heat`` (dragging ``cool`` up if they would cross);
    cool boost lowers ``cool`` symmetrically.
    """
    if direction == "cool":
        cool = max(cool - offset, min_temp)
        return min(heat, cool), cool
    heat = min(heat + offset, max_temp)
    return heat, max(cool, heat)


def compute_area_offset(
    current_offset: float,
    *,
    reference_low: float,
    reference_high: float,
    displayed_low: float,
    displayed_high: float,
    new_low: float | None = None,
    new_high: float | None = None,
    new_single: float | None = None,
    cool_only: bool = False,
    limit: float,
    step: float,
) -> float:
    """Turn a room setpoint edit into an updated persistent ``band_offset``.

    Deltas are anchored against the unshifted master display edges
    (``reference_low`` / ``reference_high``), so adaptive cooling relaxation
    never leaks into the persisted offset. In dual-band rooms, moving one
    handle shifts the entire band by that handle's delta to keep the master's
    neutral deadband intact; moving both applies the mean shift.
    """
    if new_single is not None:
        reference = reference_high if cool_only else reference_low
        raw = new_single - reference
    elif new_low is not None and new_high is not None:
        low_moved = abs(new_low - displayed_low) > _HANDLE_EPSILON
        high_moved = abs(new_high - displayed_high) > _HANDLE_EPSILON
        if low_moved and not high_moved:
            raw = new_low - reference_low
        elif high_moved and not low_moved:
            raw = new_high - reference_high
        elif low_moved and high_moved:
            raw = ((new_low - reference_low) + (new_high - reference_high)) / 2.0
        else:
            raw = current_offset
    else:
        raw = current_offset
    return snap_and_clamp(raw, step=step, lo=-limit, hi=limit)

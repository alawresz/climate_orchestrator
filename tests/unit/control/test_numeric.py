"""Pure unit tests for the shared numeric helpers."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st
import pytest

from custom_components.climate_orchestrator.control.numeric import (
    clamp,
    compute_area_offset,
    push_band_edge,
    snap_and_clamp,
)


@pytest.mark.parametrize(
    ("value", "lo", "hi", "expected"),
    [
        (5.0, 0.0, 10.0, 5.0),  # inside: passes through untouched
        (-1.5, 0.0, 10.0, 0.0),  # below: floored at lo
        (11.0, 0.0, 10.0, 10.0),  # above: ceiled at hi
        (0.0, 0.0, 10.0, 0.0),  # bounds are inclusive
        (10.0, 0.0, 10.0, 10.0),
        (3.0, 2.0, 2.0, 2.0),  # degenerate interval collapses to it
        (-4.0, -10.0, -2.0, -4.0),  # negative intervals work the same
    ],
)
def test_clamp(value: float, lo: float, hi: float, expected: float) -> None:
    assert clamp(value, lo, hi) == expected


@given(
    value=st.floats(allow_nan=False, allow_infinity=False),
    lo=st.floats(allow_nan=False, allow_infinity=False, max_value=1e9),
    width=st.floats(min_value=0.0, max_value=1e9, allow_nan=False),
)
def test_clamp_always_lands_in_interval(value: float, lo: float, width: float) -> None:
    hi = lo + width
    assert lo <= clamp(value, lo, hi) <= hi


def test_snap_and_clamp() -> None:
    assert snap_and_clamp(1.24, step=0.5, lo=-5.0, hi=5.0) == 1.0
    assert snap_and_clamp(1.26, step=0.5, lo=-5.0, hi=5.0) == 1.5
    assert snap_and_clamp(8.0, step=0.5, lo=-5.0, hi=5.0) == 5.0
    assert snap_and_clamp(-7.2, step=0.5, lo=-5.0, hi=5.0) == -5.0
    assert snap_and_clamp(1.23, step=0.0, lo=-5.0, hi=5.0) == 1.23


def test_push_band_edge() -> None:
    assert push_band_edge(
        20.5, 24.5, direction="heat", offset=2.0, min_temp=7.0, max_temp=35.0
    ) == (22.5, 24.5)
    # Pushing heat past cool drags cool up so edges never invert.
    assert push_band_edge(
        20.5, 21.5, direction="heat", offset=2.0, min_temp=7.0, max_temp=35.0
    ) == (22.5, 22.5)
    assert push_band_edge(
        20.5, 24.5, direction="cool", offset=2.0, min_temp=7.0, max_temp=35.0
    ) == (20.5, 22.5)
    # Pushing cool below heat drags heat down symmetrically.
    assert push_band_edge(
        23.5, 24.5, direction="cool", offset=2.0, min_temp=7.0, max_temp=35.0
    ) == (22.5, 22.5)
    # Clamps to hardware limits.
    assert push_band_edge(
        34.0, 35.0, direction="heat", offset=3.0, min_temp=7.0, max_temp=35.0
    ) == (35.0, 35.0)
    assert push_band_edge(
        7.0, 8.0, direction="cool", offset=3.0, min_temp=7.0, max_temp=35.0
    ) == (7.0, 7.0)


def test_compute_area_offset_single_setpoint() -> None:
    # Heat-only: anchored on reference_low.
    assert (
        compute_area_offset(
            0.0,
            reference_low=20.5,
            reference_high=24.5,
            displayed_low=20.5,
            displayed_high=24.5,
            new_single=22.0,
            cool_only=False,
            limit=5.0,
            step=0.5,
        )
        == 1.5
    )
    # Cool-only: anchored on reference_high (adaptive shift stays isolated).
    assert (
        compute_area_offset(
            -1.0,
            reference_low=20.5,
            reference_high=26.0,
            displayed_low=19.5,
            displayed_high=25.0,
            new_single=24.0,
            cool_only=True,
            limit=5.0,
            step=0.5,
        )
        == -2.0
    )


def test_compute_area_offset_dual_handles() -> None:
    # Dragging only the low handle shifts the entire band by low's delta.
    assert (
        compute_area_offset(
            0.0,
            reference_low=20.5,
            reference_high=24.5,
            displayed_low=20.5,
            displayed_high=24.5,
            new_low=21.5,
            new_high=24.5,
            limit=5.0,
            step=0.5,
        )
        == 1.0
    )
    # Dragging only the high handle shifts the entire band by high's delta.
    assert (
        compute_area_offset(
            0.0,
            reference_low=20.5,
            reference_high=24.5,
            displayed_low=20.5,
            displayed_high=24.5,
            new_low=20.5,
            new_high=23.0,
            limit=5.0,
            step=0.5,
        )
        == -1.5
    )
    # Moving both handles takes the mean shift.
    assert (
        compute_area_offset(
            0.0,
            reference_low=20.5,
            reference_high=24.5,
            displayed_low=20.5,
            displayed_high=24.5,
            new_low=22.0,
            new_high=26.0,
            limit=5.0,
            step=0.5,
        )
        == 1.5
    )
    # Neither handle moved -> unchanged.
    assert (
        compute_area_offset(
            1.0,
            reference_low=20.5,
            reference_high=24.5,
            displayed_low=21.5,
            displayed_high=25.5,
            new_low=21.5,
            new_high=25.5,
            limit=5.0,
            step=0.5,
        )
        == 1.0
    )
    # No target provided -> unchanged, clamped.
    assert (
        compute_area_offset(
            1.0,
            reference_low=20.5,
            reference_high=24.5,
            displayed_low=21.5,
            displayed_high=25.5,
            limit=5.0,
            step=0.5,
        )
        == 1.0
    )


@given(
    current=st.floats(min_value=-5.0, max_value=5.0, allow_nan=False),
    target=st.floats(min_value=7.0, max_value=35.0, allow_nan=False),
)
def test_compute_area_offset_always_within_limit(current: float, target: float) -> None:
    result = compute_area_offset(
        current,
        reference_low=20.5,
        reference_high=24.5,
        displayed_low=20.5 + current,
        displayed_high=24.5 + current,
        new_single=target,
        limit=5.0,
        step=0.5,
    )
    assert -5.0 <= result <= 5.0

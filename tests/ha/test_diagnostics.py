"""Tests for the diagnostics platform."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.climate_orchestrator.control.mpc.controller import MpcController
from custom_components.climate_orchestrator.control.mpc.model import MIN_SAMPLES, Sample
from custom_components.climate_orchestrator.coordinator import SmartClimateCoordinator
from custom_components.climate_orchestrator.diagnostics import (
    async_get_config_entry_diagnostics,
)
from tests.conftest import TRV_ENTITY
from tests.ha.helpers import runtime


async def test_diagnostics_has_expected_sections(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The diagnostics dump exposes config, settings, snapshot and decisions."""
    diag = await async_get_config_entry_diagnostics(hass, init_integration)

    assert set(diag) >= {
        "config",
        "settings",
        "snapshot",
        "decisions",
        "adaptive_comfort",
        "mpc",
        "hvac_action_reason",
    }
    # Resolved settings are a flat dict of the tuning values.
    assert diag["settings"]["frost_protection"] is True
    # Snapshot carries per-device readings for the managed devices.
    assert TRV_ENTITY in diag["snapshot"]["readings"]
    # Each device has a recorded decision with a reason.
    assert "reason" in diag["decisions"][TRV_ENTITY]


async def test_diagnostics_mpc_includes_fit_errors(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The MPC diagnostics entry includes both absolute and relative fit error."""
    coordinator: SmartClimateCoordinator = init_integration.runtime_data
    controller = MpcController()
    for _ in range(MIN_SAMPLES):
        controller.history.append(
            Sample(dt=1.0, temp=20.0, next_temp=20.1, valve=0.5, outdoor=5.0)
        )
    runtime(coordinator, TRV_ENTITY).mpc = controller

    diag = await async_get_config_entry_diagnostics(hass, init_integration)
    mpc = diag["mpc"][TRV_ENTITY]

    assert mpc["gain"] == controller.params.gain
    assert mpc["loss"] == controller.params.loss
    assert mpc["model_error"] == controller.fit_rmse()
    assert mpc["relative_fit_error"] == controller.relative_fit_error()
    assert mpc["relative_fit_error"] is not None
    assert mpc["samples"] == MIN_SAMPLES

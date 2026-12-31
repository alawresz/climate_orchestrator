"""The Climate Orchestrator integration.

Entry setup wires a coordinator that resolves each managed device's area
sensors and the home-wide averages and runs the control cycle, then forwards
to the platforms: the whole-home climate entity, the tuning number/switch/
select entities, and the diagnostic sensors.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import (
    CONF_ACS,
    CONF_EXPOSE_AREA_CLIMATES,
    CONF_TRVS,
    CONFIG_ENTRY_VERSION,
    DEFAULT_PRESETS,
    DEFAULT_TITLE,
    DOMAIN,
    MANUFACTURER,
    MODEL,
    PLATFORMS,
    PRESET_BOOST,
)
from .coordinator import SmartClimateConfigEntry, SmartClimateCoordinator
from .devices.original_numbers import OriginalNumbers
from .entity import area_device_identifier
from .persistence import async_remove_stores
from .sensing.registry import resolve_area_id
from .settings import area_offset_key, enabled_presets, preset_number_key

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

# unique_id suffixes of entities retired by later versions; their registry
# entries are pruned at setup so upgrades don't leave orphans behind.
# - _mpc_heating_gain/_mpc_heat_loss/_mpc_model_error: folded into the
#   per-TRV MPC learning-status sensor's attributes.
_RETIRED_UNIQUE_ID_SUFFIXES = (
    "_mpc_heating_gain",
    "_mpc_heat_loss",
    "_mpc_model_error",
)

# Suffixes of the per-managed-device diagnostic entities (unique_id is
# ``{entry_id}_{device_entity_id}_{suffix}``). Used to drop the orphans left
# behind when a device is removed from the selection — see sensor.py.
_PER_DEVICE_SUFFIXES = (
    "device_action",
    "device_runtime",
    "device_cycles_per_hour",
    "valve_position",
    "mpc_learning_status",
)


def _expected_area_ids(hass: HomeAssistant, config: dict[str, object]) -> set[str]:
    """Distinct HA areas currently containing at least one managed device."""
    trvs = config.get(CONF_TRVS)
    acs = config.get(CONF_ACS)
    managed: list[object] = [
        *(trvs if isinstance(trvs, list) else []),
        *(acs if isinstance(acs, list) else []),
    ]
    return {
        area_id
        for entity_id in managed
        if (area_id := resolve_area_id(hass, str(entity_id))) is not None
    }


def _expose_area_climates(config: dict[str, object]) -> bool:
    value = config.get(CONF_EXPOSE_AREA_CLIMATES)
    return value if isinstance(value, bool) else True


def _async_remove_retired_entities(
    hass: HomeAssistant, entry: SmartClimateConfigEntry
) -> None:
    """Drop registry entries for entities this configuration no longer creates.

    Covers entities retired by upgrades (fixed suffixes above), the setpoint
    numbers of presets deselected in the options flow, per-device diagnostic
    sensors of removed devices, and per-area climate/offset entities whose area
    is no longer managed (or when per-area climate entities are turned off).
    """
    config: dict[str, object] = {**entry.data, **entry.options}
    selected = set(enabled_presets(config))
    deselected_ids = {
        f"{entry.entry_id}_{preset_number_key(preset, edge)}"
        for preset in DEFAULT_PRESETS
        if preset not in selected
        for edge in ("heat", "cool")
    }
    if PRESET_BOOST not in selected:
        deselected_ids.update(
            (f"{entry.entry_id}_boost_offset", f"{entry.entry_id}_boost_duration")
        )
    # Per-device diagnostic entities the *current* device selection should have.
    trvs = config.get(CONF_TRVS)
    acs = config.get(CONF_ACS)
    managed = [
        *(trvs if isinstance(trvs, list) else []),
        *(acs if isinstance(acs, list) else []),
    ]
    expected_device_ids = {
        f"{entry.entry_id}_{device}_{suffix}"
        for device in managed
        for suffix in _PER_DEVICE_SUFFIXES
    }
    expected_areas = _expected_area_ids(hass, config)
    expected_area_climates = (
        {f"{entry.entry_id}_area_climate_{aid}" for aid in expected_areas}
        if _expose_area_climates(config)
        else set()
    )
    expected_area_offsets = {
        f"{entry.entry_id}_{area_offset_key(aid)}" for aid in expected_areas
    }
    prefix = f"{entry.entry_id}_"
    area_climate_prefix = f"{entry.entry_id}_area_climate_"
    area_offset_prefix = f"{entry.entry_id}_area_offset_"
    registry = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        uid = entity.unique_id
        # A per-device-shaped unique_id whose device is no longer managed.
        orphan_device = (
            uid.startswith(prefix)
            and any(uid.endswith(f"_{suffix}") for suffix in _PER_DEVICE_SUFFIXES)
            and uid not in expected_device_ids
        )
        orphan_area_climate = (
            uid.startswith(area_climate_prefix) and uid not in expected_area_climates
        )
        orphan_area_offset = (
            uid.startswith(area_offset_prefix) and uid not in expected_area_offsets
        )
        if (
            uid.endswith(_RETIRED_UNIQUE_ID_SUFFIXES)
            or uid in deselected_ids
            or orphan_device
            or orphan_area_climate
            or orphan_area_offset
        ):
            registry.async_remove(entity.entity_id)


def _async_remove_orphan_area_devices(
    hass: HomeAssistant, entry: SmartClimateConfigEntry
) -> None:
    """Remove per-area child devices no longer needed after platform setup.

    Runs *after* platform setup so surviving entities (area offsets, per-device
    diagnostics) have already re-attached to the hub or their new area device.
    """
    config: dict[str, object] = {**entry.data, **entry.options}
    expected_areas = (
        _expected_area_ids(hass, config) if _expose_area_climates(config) else set()
    )
    expected_identifiers = {
        (DOMAIN, area_device_identifier(entry.entry_id, aid)) for aid in expected_areas
    }
    area_prefix = f"{entry.entry_id}_area_"
    device_reg = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(device_reg, entry.entry_id):
        if any(
            domain == DOMAIN
            and ident.startswith(area_prefix)
            and (domain, ident) not in expected_identifiers
            for domain, ident in device.identifiers
        ):
            device_reg.async_remove_device(device.id)


async def async_remove_entry(
    hass: HomeAssistant, entry: SmartClimateConfigEntry
) -> None:
    """Give the TRVs their own number values back and delete the stores."""
    numbers = OriginalNumbers(hass, entry.entry_id)
    await numbers.async_load()
    if remaining := await numbers.async_restore():
        _LOGGER.warning(
            "climate_orchestrator: could not restore %s; check these numbers by hand",
            ", ".join(remaining),
        )
    await numbers.async_remove()
    await async_remove_stores(hass, entry.entry_id)


async def async_migrate_entry(
    _hass: HomeAssistant, entry: SmartClimateConfigEntry
) -> bool:
    """Migrate a config entry created by an older (or newer) version.

    The schema is still v1 — every option added so far has been optional with
    a compatible default, which needs no migration. This scaffold exists so
    the first breaking schema change only adds a step here instead of
    wiring. Returning ``False`` for a *newer* major version blocks downgrades
    cleanly instead of mis-reading an unknown schema.
    """
    return not entry.version > CONFIG_ENTRY_VERSION


async def async_setup_entry(
    hass: HomeAssistant, entry: SmartClimateConfigEntry
) -> bool:
    """Set up Climate Orchestrator from a config entry."""
    _async_remove_retired_entities(hass, entry)
    coordinator = SmartClimateCoordinator(hass, entry)
    coordinator.control_paused = True
    hub_device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.entry_id)},
        name=DEFAULT_TITLE,
        manufacturer=MANUFACTURER,
        model=MODEL,
    )
    coordinator.hub_device_id = hub_device.id
    await coordinator.async_load_mpc()
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _async_remove_orphan_area_devices(hass, entry)
    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))
    coordinator.control_paused = False
    await coordinator.async_refresh()
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: SmartClimateConfigEntry
) -> bool:
    """Unload a Climate Orchestrator config entry."""
    entry.runtime_data.control_paused = True
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await entry.runtime_data.async_shutdown()
    else:
        entry.runtime_data.control_paused = False
    return unload_ok


async def _async_reload_entry(
    hass: HomeAssistant, entry: SmartClimateConfigEntry
) -> None:
    """Reload the entry when its options change."""
    await hass.config_entries.async_reload(entry.entry_id)

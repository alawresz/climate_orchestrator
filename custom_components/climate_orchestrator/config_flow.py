"""Config and options flow for the Climate Orchestrator integration.

A single whole-home instance. The user selects the TRVs and ACs to orchestrate
plus an optional outdoor sensor and weather entity. Runtime tunables live on
entities, not here. Selections are editable later via the options flow.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector
import voluptuous as vol

from .const import (
    CONF_AC_DRAIN_SENSOR,
    CONF_ACS,
    CONF_CALIBRATION_HINTS,
    CONF_EXPOSE_AREA_CLIMATES,
    CONF_HOME_HUMIDITY_SENSOR,
    CONF_HOME_TEMP_SENSOR,
    CONF_OUTDOOR_SENSOR,
    CONF_PRESETS,
    CONF_TRVS,
    CONF_VALVE_HINTS,
    CONF_WEATHER_ENTITY,
    CONFIG_ENTRY_VERSION,
    DEFAULT_TITLE,
    DOMAIN,
    SELECTABLE_PRESETS,
)
from .devices.trv import LOCAL_CALIBRATION_HINTS, VALVE_OPENING_HINTS

if TYPE_CHECKING:
    from .coordinator import SmartClimateConfigEntry

_TEMP_SENSOR_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(domain="sensor", device_class="temperature")
)
_HUMIDITY_SENSOR_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(domain="sensor", device_class="humidity")
)
_WEATHER_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(domain="weather")
)
_DRAIN_SENSOR_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(domain="binary_sensor")
)
_TEXT_SELECTOR = selector.TextSelector()
_BOOL_SELECTOR = selector.BooleanSelector()
_PRESET_SELECTOR = selector.SelectSelector(
    selector.SelectSelectorConfig(
        options=list(SELECTABLE_PRESETS),
        multiple=True,
        mode=selector.SelectSelectorMode.LIST,
        translation_key="presets",
    )
)

_DEFAULT_VALVE_HINTS = ", ".join(VALVE_OPENING_HINTS)
_DEFAULT_CALIBRATION_HINTS = ", ".join(LOCAL_CALIBRATION_HINTS)


def _optional(key: str, suggested: Any | None) -> vol.Optional:
    """Build an optional key, pre-filled with a suggested value when present."""
    if suggested in (None, ""):
        return vol.Optional(key)
    return vol.Optional(key, description={"suggested_value": suggested})


def _build_schema(defaults: dict[str, Any], own_climates: list[str]) -> vol.Schema:
    """Build the device/sensor selection schema, pre-filled with defaults."""
    # A cycle that commands one of our own thermostats waits for itself forever.
    climates = selector.EntitySelector(
        selector.EntitySelectorConfig(
            domain="climate", multiple=True, exclude_entities=own_climates
        )
    )

    def selected(key: str) -> list[str]:
        return [eid for eid in defaults.get(key, []) if eid not in own_climates]

    return vol.Schema(
        {
            vol.Optional(CONF_TRVS, default=selected(CONF_TRVS)): climates,
            vol.Optional(CONF_ACS, default=selected(CONF_ACS)): climates,
            _optional(
                CONF_OUTDOOR_SENSOR, defaults.get(CONF_OUTDOOR_SENSOR)
            ): _TEMP_SENSOR_SELECTOR,
            _optional(
                CONF_WEATHER_ENTITY, defaults.get(CONF_WEATHER_ENTITY)
            ): _WEATHER_SELECTOR,
            _optional(
                CONF_HOME_TEMP_SENSOR, defaults.get(CONF_HOME_TEMP_SENSOR)
            ): _TEMP_SENSOR_SELECTOR,
            _optional(
                CONF_HOME_HUMIDITY_SENSOR, defaults.get(CONF_HOME_HUMIDITY_SENSOR)
            ): _HUMIDITY_SENSOR_SELECTOR,
            _optional(
                CONF_AC_DRAIN_SENSOR, defaults.get(CONF_AC_DRAIN_SENSOR)
            ): _DRAIN_SENSOR_SELECTOR,
            vol.Optional(
                CONF_PRESETS,
                default=list(defaults.get(CONF_PRESETS, SELECTABLE_PRESETS)),
            ): _PRESET_SELECTOR,
            vol.Optional(
                CONF_EXPOSE_AREA_CLIMATES,
                default=(
                    defaults[CONF_EXPOSE_AREA_CLIMATES]
                    if isinstance(defaults.get(CONF_EXPOSE_AREA_CLIMATES), bool)
                    else True
                ),
            ): _BOOL_SELECTOR,
            _optional(
                CONF_VALVE_HINTS,
                defaults.get(CONF_VALVE_HINTS, _DEFAULT_VALVE_HINTS),
            ): _TEXT_SELECTOR,
            _optional(
                CONF_CALIBRATION_HINTS,
                defaults.get(CONF_CALIBRATION_HINTS, _DEFAULT_CALIBRATION_HINTS),
            ): _TEXT_SELECTOR,
        }
    )


def _has_device(user_input: dict[str, Any]) -> bool:
    """At least one TRV or AC must be selected."""
    return bool(user_input.get(CONF_TRVS) or user_input.get(CONF_ACS))


class SmartClimateConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the Climate Orchestrator config flow."""

    VERSION = CONFIG_ENTRY_VERSION

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial setup step."""
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")

        errors: dict[str, str] = {}
        if user_input is not None:
            if not _has_device(user_input):
                errors["base"] = "no_devices"
            else:
                return self.async_create_entry(title=DEFAULT_TITLE, data=user_input)

        # HA 2026.10+ types this as probatio, which older supported HA does not ship.
        return self.async_show_form(
            step_id="user",
            data_schema=_build_schema(user_input or {}, []),  # type: ignore[arg-type]
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        _config_entry: SmartClimateConfigEntry,
    ) -> SmartClimateOptionsFlow:
        """Return the options flow handler."""
        return SmartClimateOptionsFlow()


class SmartClimateOptionsFlow(OptionsFlow):
    """Edit the selected devices and sources after setup."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if not _has_device(user_input):
                errors["base"] = "no_devices"
            else:
                return self.async_create_entry(title="", data=user_input)

        current = {**self.config_entry.data, **self.config_entry.options}
        own_climates = [
            entity.entity_id
            for entity in er.async_entries_for_config_entry(
                er.async_get(self.hass), self.config_entry.entry_id
            )
            if entity.domain == "climate"
        ]
        return self.async_show_form(
            step_id="init",
            data_schema=_build_schema(  # type: ignore[arg-type]
                user_input or current, own_climates
            ),
            errors=errors,
        )

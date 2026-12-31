"""Managed areas and the comfort bands that apply to them.

``AreaControl`` owns the per-area mute/boost state and the live links to the
whole-home climate entity and the area offset numbers, and derives each room's
band from them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.components.climate import HVACMode
from homeassistant.core import callback
from homeassistant.helpers import area_registry as ar

from .const import (
    AREA_BAND_OFFSET_LIMIT,
    DEFAULT_PRESET,
    DEFAULT_PRESETS,
    MAX_TEMP,
    MIN_TEMP,
)
from .control.adaptive_comfort import adaptive_band
from .control.numeric import clamp, push_band_edge
from .models import Band, MasterState
from .runtime import AreaControlState
from .sensing.registry import resolve_area_id
from .settings import clamped_number_value

if TYPE_CHECKING:
    from collections.abc import Callable

    from homeassistant.core import CALLBACK_TYPE, Context, HomeAssistant

    from .coordinator import SmartClimateCoordinator


class AreaControl:
    """Per-area state, membership and bands for one config entry."""

    def __init__(
        self, hass: HomeAssistant, coordinator: SmartClimateCoordinator
    ) -> None:
        """Bind to the coordinator."""
        self._hass = hass
        self._coordinator = coordinator
        self._areas: dict[str, AreaControlState] = {}
        # Live entity hooks: room climate <-> area offset number sync without
        # double refreshes, and the live master band.
        self._area_offset_writers: dict[
            str, Callable[[float, Context | None], None]
        ] = {}
        self._master_reader: Callable[[], MasterState] | None = None

    @callback
    def managed_area_ids(self) -> list[str]:
        """Distinct areas (in device order) that contain a managed device."""
        seen: set[str] = set()
        ordered: list[str] = []
        for entity_id in self._coordinator.device_ids:
            area_id = resolve_area_id(self._hass, entity_id)
            if area_id is not None and area_id not in seen:
                seen.add(area_id)
                ordered.append(area_id)
        return ordered

    @callback
    def area_name(self, area_id: str) -> str:
        """Human-readable name for a Home Assistant area id."""
        area = ar.async_get(self._hass).async_get_area(area_id)
        return area.name if area is not None else area_id

    @callback
    def area_trv_ids(self, area_id: str) -> list[str]:
        """Return managed TRVs belonging to ``area_id``."""
        return [
            eid
            for eid in self._coordinator.trv_ids
            if resolve_area_id(self._hass, eid) == area_id
        ]

    @callback
    def area_ac_ids(self, area_id: str) -> list[str]:
        """Return managed ACs belonging to ``area_id``."""
        return [
            eid
            for eid in self._coordinator.ac_ids
            if resolve_area_id(self._hass, eid) == area_id
        ]

    @callback
    def area_device_ids(self, area_id: str) -> list[str]:
        """All managed climate entities belonging to ``area_id``."""
        return [*self.area_trv_ids(area_id), *self.area_ac_ids(area_id)]

    @callback
    def _area_state(self, area_id: str) -> AreaControlState:
        if (state := self._areas.get(area_id)) is None:
            state = self._areas[area_id] = AreaControlState()
        return state

    @callback
    def is_area_enabled(self, area_id: str) -> bool:
        """Whether ``area_id`` is active (``False`` = muted via room climate)."""
        state = self._areas.get(area_id)
        return True if state is None else state.enabled

    @callback
    def muted_area_ids(self) -> set[str]:
        """Areas that the user turned off through their room climate."""
        return {a for a, state in self._areas.items() if not state.enabled}

    @callback
    def set_area_enabled(self, area_id: str, *, enabled: bool) -> None:
        """Record whether ``area_id`` is muted or following the master."""
        state = self._area_state(area_id)
        if state.enabled != enabled:
            # The home average gets or loses a room, and that step is not a slope.
            self._coordinator.restart_temperature_slope()
        state.enabled = enabled

    @callback
    def area_boost_direction(self, area_id: str) -> str | None:
        """Active room-local boost direction (``heat`` / ``cool``) or ``None``."""
        state = self._areas.get(area_id)
        return None if state is None else state.boost_direction

    @callback
    def set_area_boost(self, area_id: str, direction: str | None) -> None:
        """Set or clear the room-local boost direction for ``area_id``."""
        self._area_state(area_id).boost_direction = direction

    @callback
    def has_left_home_boost(self, area_id: str) -> bool:
        """Whether ``area_id`` keeps its own target during the home boost."""
        state = self._areas.get(area_id)
        return state is not None and state.left_home_boost

    @callback
    def set_left_home_boost(self, area_id: str, *, left: bool) -> None:
        """Take ``area_id`` out of the running home boost, or put it back."""
        self._area_state(area_id).left_home_boost = left

    @callback
    def rejoin_home_boost(self) -> None:
        """Make a new home boost apply to all rooms."""
        for state in self._areas.values():
            state.left_home_boost = False

    @callback
    def register_master_reader(
        self, reader: Callable[[], MasterState]
    ) -> CALLBACK_TYPE:
        """Register the live state reader of the whole-home climate entity."""
        self._master_reader = reader

        @callback
        def _unregister() -> None:
            if self._master_reader is reader:
                self._master_reader = None

        return _unregister

    @callback
    def register_area_offset_writer(
        self, area_id: str, writer: Callable[[float, Context | None], None]
    ) -> CALLBACK_TYPE:
        """Register the live writer of ``area_id``'s band-offset number."""
        self._area_offset_writers[area_id] = writer

        @callback
        def _unregister() -> None:
            if self._area_offset_writers.get(area_id) is writer:
                del self._area_offset_writers[area_id]

        return _unregister

    @callback
    def set_area_offset(
        self, area_id: str, value: float, *, context: Context | None = None
    ) -> bool:
        """Update ``area_id``'s persisted band offset without triggering a refresh.

        Returns ``False`` when the number that stores it is not loaded, for
        example because the user disabled it.
        """
        if (writer := self._area_offset_writers.get(area_id)) is None:
            return False
        writer(clamp(value, -AREA_BAND_OFFSET_LIMIT, AREA_BAND_OFFSET_LIMIT), context)
        return True

    @callback
    def master(self) -> MasterState:
        """Live desired mode, preset, and bands of the whole-home master."""
        if self._master_reader is not None:
            return self._master_reader()
        low, high = DEFAULT_PRESETS[DEFAULT_PRESET]
        band = Band(heat_edge=low, cool_edge=high)
        return MasterState(
            hvac_mode=HVACMode.OFF,
            base_band=band,
            unboosted_band=band,
            preset=DEFAULT_PRESET,
        )

    @callback
    def master_hvac_mode(self) -> str:
        """Return the current HVAC mode of the whole-home master climate entity."""
        return self.master().hvac_mode

    @callback
    def master_base_band(self) -> Band:
        """Return the master's user-set base band (before adaptation)."""
        return self.master().base_band

    @callback
    def _unboosted_base_band(self) -> Band:
        return self.master().unboosted_band

    @callback
    def relaxed(self, band: Band) -> Band:
        """Shift the cool edge for hot weather, if that setting is on."""
        settings = self._coordinator.current_settings()
        if not settings.adaptive_cooling_comfort:
            return band
        heat, cool = adaptive_band(
            band.heat_edge,
            band.cool_edge,
            self._coordinator.running_mean_outdoor,
            settings.adaptive_cooling_comfort_max_shift,
            bias=settings.adaptive_cooling_comfort_onset_bias,
            response=settings.adaptive_cooling_comfort_response,
        )
        return Band(heat_edge=heat, cool_edge=cool)

    @callback
    def area_reference_band(self) -> Band:
        """Band that a room offset is relative to: the home without its boost."""
        return self.relaxed(self._unboosted_base_band())

    @callback
    def area_band(self, area_id: str) -> Band:
        """Band of a room before its offset, for its card and its devices.

        A room boost starts from the band without a home boost, so that the two
        do not add up.
        """
        direction = self.area_boost_direction(area_id)
        if direction is None:
            if self.has_left_home_boost(area_id):
                return self.area_reference_band()
            return self.master_display_band()
        source = self._unboosted_base_band()
        if direction != "cool":  # The shift would weaken a cool boost.
            source = self.relaxed(source)
        heat, cool = push_band_edge(
            source.heat_edge,
            source.cool_edge,
            direction=direction,
            offset=clamped_number_value(
                self._hass, self._coordinator.entry.entry_id, "boost_offset"
            ),
            min_temp=MIN_TEMP,
            max_temp=MAX_TEMP,
        )
        return Band(heat_edge=heat, cool_edge=cool)

    @callback
    def master_preset(self) -> str:
        """Return the current preset mode of the whole-home master climate entity."""
        return self.master().preset

    @callback
    def master_display_band(self) -> Band:
        """Master band as displayed (adaptive cooling shift folded in when active)."""
        master = self.master()
        if master.boost_direction == "cool":
            return master.base_band
        return self.relaxed(master.base_band)

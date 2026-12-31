"""The user's own TRV number values, kept so control can hand them back."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store

from ..const import DOMAIN
from ..util import finite_floats, float_state

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping

    from homeassistant.core import Context

_LOGGER = logging.getLogger(__name__)

_STORE_VERSION = 1


class OriginalNumbers:
    """Save a number's value before the first write and restore it later.

    Not part of ``LearnedStateStores``: that state may be discarded because it
    can be learned again, and its saves are delayed. A lost value here is gone.
    """

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        """Bind to the entry's store; call ``async_load`` before use."""
        self._hass = hass
        self._store: Store[dict[str, Any]] = Store(
            hass, _STORE_VERSION, f"{DOMAIN}.{entry_id}.trv_numbers"
        )
        # By registry id, so a rename does not lose the value.
        self._values: dict[str, float] = {}
        self._legacy: set[str] = set()

    @property
    def legacy(self) -> frozenset[str]:
        """TRVs a release without this store may have written to already."""
        return frozenset(self._legacy)

    async def async_load(self, legacy_trvs: Iterable[str] = ()) -> None:
        """Restore the saved values.

        ``legacy_trvs`` counts only while the store does not exist yet.
        """
        data = await self._store.async_load()
        if data is None:
            self._legacy = set(legacy_trvs)
            # Without a file, the next start takes a new install for an old one.
            await self._async_save()
            return
        self._values = finite_floats(data.get("values"))
        legacy = data.get("legacy")
        self._legacy = set(legacy) if isinstance(legacy, list) else set()

    async def async_adopt(self, trv_id: str, values: Mapping[str, float]) -> None:
        """Set what a legacy TRV gets back; its own values are overwritten."""
        for number, value in values.items():
            if (key := self._key(number)) is not None:
                self._values.setdefault(key, value)
        self._legacy.discard(trv_id)
        await self._async_save()

    async def async_take_over(self, trv_id: str, number: str) -> bool:
        """Save the number's value; ``False`` means it must not be written."""
        key = self._key(number)
        if key is None or trv_id in self._legacy:
            return False
        if key in self._values:
            return True
        value = float_state(self._hass, number)
        if value is None:
            return False
        self._values[key] = value
        await self._async_save()
        return True

    async def async_restore(
        self,
        keep: Collection[str] = (),
        *,
        context: Context | None = None,
    ) -> list[str]:
        """Give back every number except ``keep``; return the ones that remain.

        Home Assistant silently drops a write to an unavailable entity, so those
        stay saved for a later call.
        """
        registry = er.async_get(self._hass)
        kept = {self._key(number) for number in keep}
        remaining: list[str] = []
        before = len(self._values)
        for key, value in list(self._values.items()):
            if key in kept:
                continue
            number = er.async_resolve_entity_id(registry, key)
            if number is not None and not await self._async_write(
                number, value, context=context
            ):
                remaining.append(number)
                continue
            self._values.pop(key, None)
        if len(self._values) != before:
            await self._async_save()
        return remaining

    async def async_remove(self) -> None:
        """Delete the store."""
        await self._store.async_remove()

    async def _async_write(
        self, number: str, value: float, *, context: Context | None = None
    ) -> bool:
        # Do not skip an equal value: a sleepy TRV reports late, so its state can
        # still show the value from before our last write.
        if float_state(self._hass, number) is None:
            return False
        try:
            await self._hass.services.async_call(
                "number",
                "set_value",
                {"entity_id": number, "value": value},
                blocking=True,
                context=context,
            )
        except Exception:
            _LOGGER.debug(
                "climate_orchestrator: could not restore %s", number, exc_info=True
            )
            return False
        return True

    @callback
    def _key(self, number: str) -> str | None:
        entry = er.async_get(self._hass).async_get(number)
        return None if entry is None else entry.id

    async def _async_save(self) -> None:
        await self._store.async_save(
            {"values": dict(self._values), "legacy": sorted(self._legacy)}
        )

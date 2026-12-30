"""Gemeinsame Basis der Entitäten."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import slugify

from . import FirlusConfigEntry
from .const import DOMAIN, FAMILY, MANUFACTURER
from .hub import PlanHub
from .plan import Plan


class HubEntity(Entity):
    """Wird bei neuen Daten und zu jeder vollen Minute aktualisiert."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, hub: PlanHub) -> None:
        self.hub = hub

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self.hub.async_listen(self.async_write_ha_state))


class FamilyEntity(HubEntity):
    """Entität für alle Personen zusammen."""

    def __init__(self, hub: PlanHub, key: str) -> None:
        super().__init__(hub)
        self._attr_unique_id = f"{hub.entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, FAMILY)}, name="Familie", manufacturer=MANUFACTURER, entry_type=DeviceEntryType.SERVICE
        )


class PersonEntity(HubEntity):
    """Entität einer Person."""

    def __init__(self, hub: PlanHub, plan: Plan, platform: str, key: str) -> None:
        super().__init__(hub)
        self._plan_id = plan.id
        self._attr_unique_id = f"{plan.id}_{key}"
        self._attr_translation_key = key
        # Feste, sprachunabhängige Kennung wie sensor.thomas_schicht_heute
        self.entity_id = f"{platform}.{slugify(plan.name) or 'person'}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, plan.id)}, name=plan.name, manufacturer=MANUFACTURER, entry_type=DeviceEntryType.SERVICE
        )

    @property
    def plan(self) -> Plan | None:
        return self.hub.plans.get(self._plan_id)

    @property
    def available(self) -> bool:
        return self.plan is not None


@callback
def async_add_people(
    entry: FirlusConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    factory: Callable[[PlanHub, Plan], Iterable[Entity]],
) -> None:
    """Legt Entitäten an, sobald eine Person zum ersten Mal übertragen wird."""
    hub = entry.runtime_data
    known: set[str] = set()

    @callback
    def discover() -> None:
        new = [plan for plan_id, plan in hub.plans.items() if plan_id not in known]
        known.clear()
        known.update(hub.plans)
        if new:
            async_add_entities([entity for plan in new for entity in factory(hub, plan)])

    discover()
    entry.async_on_unload(hub.async_listen(discover))

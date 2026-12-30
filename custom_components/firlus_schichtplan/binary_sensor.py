"""Frei, Urlaub, Sonderurlaub, Dienstreise, Schulung, Bildungsurlaub und gemeinsam frei."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import FirlusConfigEntry
from .entity import FamilyEntity, PersonEntity, async_add_people
from .hub import PlanHub
from .plan import Plan


async def async_setup_entry(
    hass: HomeAssistant, entry: FirlusConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Legt die Binärsensoren an."""
    async_add_entities([CommonFree(entry.runtime_data)])
    async_add_people(
        entry,
        async_add_entities,
        lambda hub, plan: [
            FreeToday(hub, plan, "binary_sensor", "frei"),
            CategoryToday(hub, plan, "urlaub", "vacation"),
            CategoryToday(hub, plan, "sonderurlaub", "specialLeave"),
            CategoryToday(hub, plan, "dienstreise", "travel"),
            CategoryToday(hub, plan, "schulung", "training"),
            CategoryToday(hub, plan, "bildungsurlaub", "educationalLeave"),
        ],
    )


class FreeToday(PersonEntity, BinarySensorEntity):
    """Heute beginnt kein Dienst. Unbekannt, wenn der Plan nicht so weit reicht."""

    @property
    def is_on(self) -> bool | None:
        return self.plan.is_free(dt_util.now().date()) if self.plan else None


class CategoryToday(PersonEntity, BinarySensorEntity):
    """Heute liegt ein Termin dieser Art."""

    def __init__(self, hub: PlanHub, plan: Plan, key: str, category: str) -> None:
        super().__init__(hub, plan, "binary_sensor", key)
        self._category = category

    @property
    def is_on(self) -> bool | None:
        return self.plan.has(self._category, dt_util.now().date()) if self.plan else None


class CommonFree(FamilyEntity, BinarySensorEntity):
    """Heute haben alle frei. Berechnet in der App, auch wenn dort nur der eigene Plan gesendet wird."""

    def __init__(self, hub: PlanHub) -> None:
        super().__init__(hub, "gemeinsam_frei")
        self.entity_id = "binary_sensor.familie_gemeinsam_frei"

    @property
    def is_on(self) -> bool | None:
        days = self.hub.common_free
        return None if days is None else dt_util.now().date() in days

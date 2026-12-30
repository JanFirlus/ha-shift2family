"""Kalender je Person und gemeinsamer Familienkalender."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import FirlusConfigEntry
from .entity import FamilyEntity, PersonEntity, async_add_people
from .hub import PlanHub
from .plan import Item, Plan


async def async_setup_entry(
    hass: HomeAssistant, entry: FirlusConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Legt die Kalender an."""
    async_add_entities([FamilyCalendar(entry.runtime_data)])
    async_add_people(entry, async_add_entities, lambda hub, plan: [PersonCalendar(hub, plan, "calendar", "kalender")])


def _at(value: date | datetime) -> datetime:
    return value if isinstance(value, datetime) else dt_util.start_of_local_day(value)


def _event(item: Item, person: str | None) -> CalendarEvent:
    start, end = item.bounds(dt_util.get_default_time_zone())
    return CalendarEvent(
        start=start, end=end, summary=f"{person}: {item.title}" if person else item.title,
        description=item.note or None, location=item.location or None, uid=item.uid,
    )


class _ItemCalendar(CalendarEntity):
    """Nur lesbarer Kalender: Geändert wird in der App."""

    def _items(self) -> Iterable[tuple[Item, str | None]]:
        raise NotImplementedError

    @property
    def event(self) -> CalendarEvent | None:
        """Laufender oder nächster Eintrag; Termine mit Uhrzeit haben Vorrang vor ganztägigen."""
        now = dt_util.now()
        tz = dt_util.get_default_time_zone()
        upcoming = []
        for item, person in self._items():
            start, end = (_at(v) for v in item.bounds(tz))
            if end > now:
                upcoming.append(((max(start, now), item.all_day, start, item.uid), item, person))
        if not upcoming:
            return None
        _, item, person = min(upcoming, key=lambda u: u[0])
        return _event(item, person)

    async def async_get_events(self, hass: HomeAssistant, start_date: datetime, end_date: datetime) -> list[CalendarEvent]:
        tz = dt_util.get_default_time_zone()
        found = []
        for item, person in self._items():
            start, end = (_at(v) for v in item.bounds(tz))
            if start < end_date and end > start_date:
                found.append((start, _event(item, person)))
        return [event for _, event in sorted(found, key=lambda f: f[0])]


class PersonCalendar(PersonEntity, _ItemCalendar):
    """Schichten und Termine einer Person."""

    def _items(self) -> Iterable[tuple[Item, str | None]]:
        return ((i, None) for i in self.plan.items) if self.plan else ()


class FamilyCalendar(FamilyEntity, _ItemCalendar):
    """Alle Personen in einem Kalender."""

    def __init__(self, hub: PlanHub) -> None:
        super().__init__(hub, "familienplaner")
        self.entity_id = "calendar.familienplaner"

    def _items(self) -> Iterable[tuple[Item, str | None]]:
        plans: list[Plan] = list(self.hub.plans.values())
        return ((i, p.name if len(plans) > 1 else None) for p in plans for i in p.items)

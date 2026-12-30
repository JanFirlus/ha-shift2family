"""Schicht heute und morgen, nächster Dienst, Feierabend."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import FirlusConfigEntry
from .entity import FamilyEntity, PersonEntity, async_add_people
from .hub import PlanHub
from .plan import Item, Plan

NO_SHIFT = "Keine Schicht"


async def async_setup_entry(
    hass: HomeAssistant, entry: FirlusConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Legt die Sensoren an."""
    async_add_entities([LastTransfer(entry.runtime_data)])
    async_add_people(
        entry,
        async_add_entities,
        lambda hub, plan: [
            ShiftSensor(hub, plan, "schicht_heute", 0),
            ShiftSensor(hub, plan, "schicht_morgen", 1),
            NextShift(hub, plan, "sensor", "naechster_dienst"),
            ShiftEnd(hub, plan, "sensor", "feierabend"),
        ],
    )


class ShiftSensor(PersonEntity, SensorEntity):
    """Name der Schicht eines Tages, bei mehreren Einsätzen alle Namen."""

    def __init__(self, hub: PlanHub, plan: Plan, key: str, offset: int) -> None:
        super().__init__(hub, plan, "sensor", key)
        self._offset = offset

    @property
    def _shifts(self) -> list[Item]:
        return self.plan.shifts_on(dt_util.now().date() + timedelta(days=self._offset)) if self.plan else []

    @property
    def native_value(self) -> str:
        return ", ".join(i.title for i in self._shifts)[:255] or NO_SHIFT

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        tz = dt_util.get_default_time_zone()
        work = [(i.title, *i.bounds(tz)) for i in self._shifts if i.is_work]
        return {
            "beginn": work[0][1].isoformat() if work else None,
            "ende": work[-1][2].isoformat() if work else None,
            "einsaetze": [{"name": name, "beginn": start.isoformat(), "ende": end.isoformat()} for name, start, end in work],
        }


class NextShift(PersonEntity, SensorEntity):
    """Beginn des nächsten Dienstes, der noch nicht läuft."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self) -> datetime | None:
        now = dt_util.now()
        shifts = self.plan.shifts_from(now, dt_util.get_default_time_zone()) if self.plan else []
        return next((start for start, _ in shifts if start > now), None)


class ShiftEnd(PersonEntity, SensorEntity):
    """Ende des laufenden, sonst des nächsten Dienstes; bei mehreren Einsätzen das Ende des letzten."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self) -> datetime | None:
        return self.plan.end_of_work(dt_util.now(), dt_util.get_default_time_zone()) if self.plan else None


class LastTransfer(FamilyEntity, SensorEntity):
    """Zeitpunkt der letzten Übertragung aus der App."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, hub: PlanHub) -> None:
        super().__init__(hub, "letzte_uebertragung")
        self.entity_id = "sensor.familie_letzte_uebertragung"

    @property
    def native_value(self) -> datetime | None:
        return self.hub.last_received

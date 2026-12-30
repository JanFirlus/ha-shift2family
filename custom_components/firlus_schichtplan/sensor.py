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
    """Name der Schicht eines Tages."""

    def __init__(self, hub: PlanHub, plan: Plan, key: str, offset: int) -> None:
        super().__init__(hub, plan, "sensor", key)
        self._offset = offset

    @property
    def _shift(self) -> Item | None:
        return self.plan.shift_on(dt_util.now().date() + timedelta(days=self._offset)) if self.plan else None

    @property
    def native_value(self) -> str:
        return self._shift.title[:255] if self._shift else NO_SHIFT

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        shift = self._shift
        if shift is None or not shift.is_work:
            return {"beginn": None, "ende": None}
        start, end = shift.bounds(dt_util.get_default_time_zone())
        return {"beginn": start.isoformat(), "ende": end.isoformat()}


class NextShift(PersonEntity, SensorEntity):
    """Beginn des nächsten Dienstes, der noch nicht läuft."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self) -> datetime | None:
        now = dt_util.now()
        shifts = self.plan.shifts_from(now, dt_util.get_default_time_zone()) if self.plan else []
        return next((start for start, _ in shifts if start > now), None)


class ShiftEnd(PersonEntity, SensorEntity):
    """Ende des laufenden, sonst des nächsten Dienstes."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self) -> datetime | None:
        shifts = self.plan.shifts_from(dt_util.now(), dt_util.get_default_time_zone()) if self.plan else []
        return shifts[0][1] if shifts else None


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

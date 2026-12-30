"""Lesezugriff für die Shift2Family-Karte. Ändert nichts."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .hub import PlanHub
from .plan import Item, Plan

MAX_DAYS = 62


@callback
def async_register(hass: HomeAssistant) -> None:
    websocket_api.async_register_command(hass, handle_plan)


def _item(item: Item) -> dict[str, Any]:
    start, end = item.bounds(dt_util.get_default_time_zone())
    return {
        "uid": item.uid, "kind": item.kind, "category": item.category, "title": item.title, "all_day": item.all_day,
        "start": start.isoformat(), "end": end.isoformat(), "location": item.location, "note": item.note, "color": item.color,
    }


def _person(hass: HomeAssistant, plan: Plan, days: list[date]) -> dict[str, Any]:
    return {
        "id": plan.id,
        "name": plan.name,
        "entity_id": er.async_get(hass).async_get_entity_id(Platform.CALENDAR, DOMAIN, f"{plan.id}_kalender"),
        "items": [_item(i) for i in plan.items if any(i.covers(day) for day in days)],
        # Nur Tage, die der Plan wirklich abdeckt; alle übrigen sind unbekannt, nicht frei
        "free": [day.isoformat() for day in days if plan.is_free(day)],
    }


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/plan",
        vol.Required("start"): cv.date,
        vol.Required("end"): cv.date,
    }
)
@callback
def handle_plan(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Pläne aller Personen von `start` bis ausschließlich `end`."""
    entry = next((e for e in hass.config_entries.async_entries(DOMAIN) if e.state is ConfigEntryState.LOADED), None)
    if entry is None:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "Shift2Family ist nicht eingerichtet")
        return
    count = (msg["end"] - msg["start"]).days
    if not 0 < count <= MAX_DAYS:
        connection.send_error(msg["id"], websocket_api.ERR_INVALID_FORMAT, "Ungültiger Zeitraum")
        return
    hub: PlanHub = entry.runtime_data
    days = [msg["start"] + timedelta(days=n) for n in range(count)]
    connection.send_result(
        msg["id"],
        {
            "persons": [_person(hass, plan, days) for plan in hub.plans.values()],
            "common_free": None if hub.common_free is None else [d.isoformat() for d in days if d in hub.common_free],
            # Ändert sich bei jeder Übertragung; daran erkennt die Karte neue Daten
            "updated_entity": er.async_get(hass).async_get_entity_id(
                Platform.SENSOR, DOMAIN, f"{hub.entry_id}_letzte_uebertragung"
            ),
        },
    )

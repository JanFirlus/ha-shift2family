"""Aktion get_overview: Wochenübersicht für Wanddisplays, Skripte und Vorlagen. Ändert nichts."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime, timedelta
import json
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .plan import Item, Plan

VERSION = 1
SERVICE_OVERVIEW = "get_overview"
ATTR_DAYS = "days"

MAX_DAYS = 7
MAX_PERSONS = 6
MAX_BYTES = 8 * 1024
# Gut unterscheidbare Farben; die App kennt keine Farbe je Person
COLORS = ("#4E79A7", "#F28E2B", "#59A14F", "#B07AA1", "#E15759", "#76B7B2")
# Je Tag höchstens so viele Termine, Schichten je Person und Byte je Text; die erste Stufe, die passt, gilt
LIMITS = ((8, 4, 40), (6, 4, 40), (4, 3, 40), (3, 3, 32), (2, 2, 32), (1, 2, 24), (1, 1, 24), (0, 1, 20))


def _text(value: str, limit: int) -> str:
    """Eine druckbare Zeile mit höchstens `limit` Byte."""
    text = "".join(c for c in " ".join(value.split()) if c.isprintable())
    raw = text.encode()
    if len(raw) <= limit:
        return text
    return raw[: limit - 3].decode(errors="ignore").rstrip() + "…"


def _shorts(names: Iterable[str]) -> list[str]:
    """Zwei Zeichen je Person, möglichst ohne Dopplung: „Anna“ AN, „Andreas“ AD, „Anna Kurz“ AK."""
    found: list[str] = []
    for name in names:
        words = ["".join(c for c in word if c.isalnum()).upper() for word in name.split()]
        words = [w for w in words if w] or ["?"]
        first, rest = words[0][0], "".join(words)[1:]
        options = [first + w[0] for w in words[1:2]] + [first + c for c in rest] + [f"{first}{n}" for n in range(2, 10)]
        found.append(next((o for o in options if o not in found), options[0]))
    return found


def _clock(value: datetime) -> str:
    return value.strftime("%H:%M")


def _shift(item: Item, limit: int) -> dict[str, Any]:
    timed = isinstance(item.start, datetime) and isinstance(item.end, datetime)
    return {
        "title": _text(item.title, limit),
        "start": _clock(item.start) if timed else None,
        "end": _clock(item.end) if timed else None,
        "color": item.color,
    }


def _event(person: int, item: Item, day: date, limit: int) -> dict[str, Any]:
    """Uhrzeiten nur, soweit sie auf diesen Tag fallen."""
    start = end = None
    if isinstance(item.start, datetime) and isinstance(item.end, datetime):
        midnight = datetime(day.year, day.month, day.day)
        if item.start >= midnight:
            start = _clock(item.start)
        if item.end <= midnight + timedelta(days=1):
            end = _clock(item.end)
    return {"person": person, "title": _text(item.title, limit), "start": start, "end": end, "color": item.color}


def _person_day(plan: Plan, day: date, max_shifts: int, limit: int) -> dict[str, Any]:
    free = plan.is_free(day)
    # Im Urlaub bleibt die Schicht in der App eingeplant, gearbeitet wird aber nicht
    shifts = [i for i in plan.shifts_on(day) if not (free and i.is_work)]
    out: dict[str, Any] = {
        "status": {True: "free", False: "work", None: "unknown"}[free],
        "shifts": [_shift(i, limit) for i in shifts[:max_shifts]],
    }
    if len(shifts) > max_shifts:
        out["more_shifts"] = len(shifts) - max_shifts
    return out


def _day(plans: list[Plan], day: date, max_events: int, max_shifts: int, limit: int) -> dict[str, Any]:
    events = [
        _event(n, item, day, limit) for n, plan in enumerate(plans) for item in plan.items if item.kind == "event" and item.covers(day)
    ]
    # Ganztägiges und schon Laufendes zuerst
    events.sort(key=lambda e: (e["start"] or "", e["person"], e["title"]))
    out: dict[str, Any] = {
        "date": day.isoformat(),
        "weekday": day.isoweekday(),
        "persons": [_person_day(plan, day, max_shifts, limit) for plan in plans],
        "events": events[:max_events],
    }
    if len(events) > max_events:
        out["more_events"] = len(events) - max_events
    return out


def overview(title: str, plans: list[Plan], updated: datetime | None, now: datetime, count: int) -> dict[str, Any]:
    """Übersicht ab heute mit höchstens MAX_BYTES als JSON, damit sie auf kleine Geräte passt. Ohne Orte, Notizen und Kennungen."""
    shown = plans[:MAX_PERSONS]
    days = [now.date() + timedelta(days=n) for n in range(count)]
    data: dict[str, Any] = {}
    for max_events, max_shifts, limit in LIMITS:
        data = {
            "version": VERSION,
            "title": _text(title, 40),
            "now": now.isoformat(timespec="seconds"),
            "updated_at": updated.isoformat(timespec="seconds") if updated else None,
            "persons": [
                {"name": _text(plan.name, 24), "short": short, "color": color}
                for plan, short, color in zip(shown, _shorts(p.name for p in shown), COLORS, strict=False)
            ],
            "days": [_day(shown, day, max_events, max_shifts, limit) for day in days],
        }
        if len(plans) > len(shown):
            data["more_persons"] = len(plans) - len(shown)
        if len(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()) <= MAX_BYTES:
            break
    return data


@callback
def _handle_overview(call: ServiceCall) -> dict[str, Any]:
    entry = next((e for e in call.hass.config_entries.async_entries(DOMAIN) if e.state is ConfigEntryState.LOADED), None)
    if entry is None:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="not_ready")
    hub = entry.runtime_data
    updated = dt_util.as_local(hub.last_received) if hub.last_received else None
    return overview(entry.title, list(hub.plans.values()), updated, dt_util.now(), call.data[ATTR_DAYS])


@callback
def async_register_action(hass: HomeAssistant) -> None:
    hass.services.async_register(
        DOMAIN,
        SERVICE_OVERVIEW,
        _handle_overview,
        schema=vol.Schema({vol.Optional(ATTR_DAYS, default=MAX_DAYS): vol.All(vol.Coerce(int), vol.Range(min=1, max=MAX_DAYS))}),
        supports_response=SupportsResponse.ONLY,
    )

"""Wochenübersicht für ein Wanddisplay: nur lesen, mit eigenem Token je Gerät.

Ein Display meldet sich an und zeigt einen sechsstelligen Code. Erst wenn jemand mit Administratorrechten den Code
in Home Assistant eingibt, erhält es sein Token. Gespeichert ist nur dessen Hash, als Untereintrag der Integration;
wird der Untereintrag gelöscht, ist der Zugriff sofort beendet.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import hashlib
import hmac
from http import HTTPStatus
from ipaddress import ip_address
import json
import secrets
import time
from typing import Any

from aiohttp.web import Request, Response

from homeassistant.components.http import KEY_HASS, HomeAssistantView
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.network import is_cloud_connection
from homeassistant.util import dt as dt_util
from homeassistant.util.network import is_local

from .const import DOMAIN
from .plan import Item, Plan

VERSION = 1
SUBENTRY_DISPLAY = "display"
CONF_TOKEN_HASH = "token_hash"
URL = f"/api/{DOMAIN}/display"

EXPIRES_IN = 600
INTERVAL = 5
MAX_PAIRINGS = 10

MAX_DAYS = 7
MAX_PERSONS = 6
MAX_BYTES = 8 * 1024
# Gut unterscheidbare Farben; die App kennt keine Farbe je Person
COLORS = ("#4E79A7", "#F28E2B", "#59A14F", "#B07AA1", "#E15759", "#76B7B2")
# Je Tag höchstens so viele Termine, Schichten je Person und Byte je Text; die erste Stufe, die passt, gilt
LIMITS = ((8, 4, 40), (6, 4, 40), (4, 3, 40), (3, 3, 32), (2, 2, 32), (1, 2, 24), (1, 1, 24), (0, 1, 20))


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass(slots=True)
class _Pairing:
    user_code: str
    expires: float
    token: str | None = None


class Pairings:
    """Laufende Kopplungen. Nur im Arbeitsspeicher, ein Neustart verwirft sie."""

    def __init__(self) -> None:
        self._open: dict[str, _Pairing] = {}

    def _clean(self) -> None:
        now = time.monotonic()
        self._open = {k: p for k, p in self._open.items() if p.expires > now}

    def start(self) -> tuple[str, str] | None:
        """Geheime Kennung für das Display und Code für den Menschen; None, wenn zu viele Kopplungen offen sind."""
        self._clean()
        if len(self._open) >= MAX_PAIRINGS:
            return None
        used = {p.user_code for p in self._open.values()}
        while (user_code := f"{secrets.randbelow(10**6):06d}") in used:
            pass
        device_code = secrets.token_hex(32)
        self._open[device_code] = _Pairing(user_code, time.monotonic() + EXPIRES_IN)
        return device_code, user_code

    def approve(self, user_code: str) -> str | None:
        """Gibt ein wartendes Display frei und liefert den Hash seines Tokens."""
        self._clean()
        for pairing in self._open.values():
            if pairing.token is None and pairing.user_code == user_code:
                pairing.token = secrets.token_hex(32)
                return hash_token(pairing.token)
        return None

    def status(self, device_code: str) -> dict[str, str]:
        """Das Token bleibt bis zum Ablauf abrufbar, falls die Antwort unterwegs verloren geht."""
        self._clean()
        pairing = self._open.get(device_code)
        if pairing is None:
            return {"status": "expired"}
        if pairing.token is None:
            return {"status": "pending"}
        return {"status": "approved", "token": pairing.token}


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
    return {"person": person, "title": _text(item.title, limit), "start": start, "end": end}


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


def overview(title: str, plans: list[Plan], updated: datetime | None, now: datetime, count: int) -> bytes:
    """Übersicht ab heute als JSON mit höchstens MAX_BYTES. Ohne Orte, Notizen und Kennungen."""
    shown = plans[:MAX_PERSONS]
    days = [now.date() + timedelta(days=n) for n in range(count)]
    body = b""
    for max_events, max_shifts, limit in LIMITS:
        data: dict[str, Any] = {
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
        body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
        if len(body) <= MAX_BYTES:
            break
    return body


def _answer(data: dict[str, Any] | bytes, status: HTTPStatus = HTTPStatus.OK) -> Response:
    body = data if isinstance(data, bytes) else json.dumps(data, separators=(",", ":")).encode()
    return Response(body=body, status=status, content_type="application/json", charset="utf-8", headers={"Cache-Control": "no-store"})


def _error(code: str, status: HTTPStatus) -> Response:
    return _answer({"error": code}, status)


def _entry(hass: HomeAssistant) -> ConfigEntry | None:
    return next(iter(hass.config_entries.async_entries(DOMAIN)), None)


def _from_home(hass: HomeAssistant, request: Request) -> bool:
    """Koppeln geht nur aus dem Heimnetz, da der Aufruf ohne Anmeldung möglich ist."""
    if is_cloud_connection(hass) or request.remote is None:
        return False
    try:
        return is_local(ip_address(request.remote))
    except ValueError:
        return False


class DisplayView(HomeAssistantView):
    """GET: Übersicht für ein gekoppeltes Display."""

    url = URL
    name = f"api:{DOMAIN}:display"
    requires_auth = False  # eigenes Token statt Anmeldung

    async def get(self, request: Request) -> Response:
        hass = request.app[KEY_HASS]
        entry = _entry(hass)
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        proof = hash_token(token.strip())
        known = [s.data[CONF_TOKEN_HASH] for s in entry.subentries.values() if s.subentry_type == SUBENTRY_DISPLAY] if entry else []
        if scheme.lower() != "bearer" or not any([hmac.compare_digest(proof, k) for k in known]):
            return _error("unauthorized", HTTPStatus.UNAUTHORIZED)
        days = request.query.get("days", str(MAX_DAYS))
        if days not in {str(n) for n in range(1, MAX_DAYS + 1)}:
            return _error("invalid_days", HTTPStatus.BAD_REQUEST)
        if entry.state is not ConfigEntryState.LOADED:
            return _error("not_ready", HTTPStatus.SERVICE_UNAVAILABLE)
        hub = entry.runtime_data
        updated = dt_util.as_local(hub.last_received) if hub.last_received else None
        return _answer(overview(entry.title, list(hub.plans.values()), updated, dt_util.now(), int(days)))


class _PairView(HomeAssistantView):
    """Gemeinsame Prüfung der beiden Kopplungsschritte."""

    requires_auth = False

    async def post(self, request: Request) -> Response:
        hass = request.app[KEY_HASS]
        if not _from_home(hass, request):
            return _error("local_only", HTTPStatus.FORBIDDEN)
        entry = _entry(hass)
        if entry is None or entry.state is not ConfigEntryState.LOADED:
            return _error("not_ready", HTTPStatus.SERVICE_UNAVAILABLE)
        return await self._async_handle(request, entry.runtime_data.pairings)

    async def _async_handle(self, request: Request, pairings: Pairings) -> Response:
        raise NotImplementedError


class PairStartView(_PairView):
    """POST: beginnt eine Kopplung."""

    url = f"{URL}/pair/start"
    name = f"api:{DOMAIN}:display:pair:start"

    async def _async_handle(self, request: Request, pairings: Pairings) -> Response:
        if (started := pairings.start()) is None:
            return _error("too_many", HTTPStatus.TOO_MANY_REQUESTS)
        device_code, user_code = started
        return _answer({"device_code": device_code, "user_code": user_code, "expires_in": EXPIRES_IN, "interval": INTERVAL})


class PairTokenView(_PairView):
    """POST: fragt nach, ob die Kopplung freigegeben ist."""

    url = f"{URL}/pair/token"
    name = f"api:{DOMAIN}:display:pair:token"

    async def _async_handle(self, request: Request, pairings: Pairings) -> Response:
        if request.content_length is None or request.content_length > 1024:
            return _error("invalid", HTTPStatus.BAD_REQUEST)
        try:
            raw = await request.json()
        except (ValueError, RecursionError):
            raw = None
        device_code = raw.get("device_code") if isinstance(raw, dict) else None
        if not isinstance(device_code, str):
            return _error("invalid", HTTPStatus.BAD_REQUEST)
        return _answer(pairings.status(device_code))


@callback
def async_register_views(hass: HomeAssistant) -> None:
    for view in (DisplayView, PairStartView, PairTokenView):
        hass.http.register_view(view)

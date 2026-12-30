"""Datenmodell und Prüfung der App-Daten. Ohne Home-Assistant-Importe."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
import re
from typing import Any

FORMAT = "webservice-firlus-ha"
MAX_PLANS = 50
MAX_ITEMS = 50_000
COLOR = re.compile(r"#[0-9A-Fa-f]{6}")


class InvalidPayload(ValueError):
    """Die Nachricht stammt nicht von der App oder ist beschädigt."""


def _text(value: Any, limit: int, *, required: bool = False) -> str:
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise InvalidPayload("Ungültiger Text")
    return value


def _instant(value: Any) -> datetime:
    try:
        parsed = datetime.fromisoformat(_text(value, 40, required=True))
    except ValueError as err:
        raise InvalidPayload("Ungültiger Zeitstempel") from err
    if parsed.tzinfo is None:
        raise InvalidPayload("Zeitstempel ohne Zeitzone")
    return parsed


def _moment(value: Any, all_day: bool) -> date | datetime:
    text = _text(value, 19, required=True)
    try:
        if all_day:
            return date.fromisoformat(text)
        if len(text) != 19:
            raise ValueError
        parsed = datetime.fromisoformat(text)
    except ValueError as err:
        raise InvalidPayload("Ungültiges Datum") from err
    if parsed.tzinfo is not None:
        raise InvalidPayload("Ungültiges Datum")
    return parsed


@dataclass(frozen=True, slots=True)
class Item:
    """Schicht oder Termin. Uhrzeiten sind Ortszeit, ganztägige Enden exklusiv."""

    uid: str
    kind: str
    category: str
    title: str
    all_day: bool
    start: date | datetime
    end: date | datetime
    location: str
    note: str
    color: str | None = None

    @property
    def is_work(self) -> bool:
        return self.kind == "shift" and not self.all_day

    @property
    def first_day(self) -> date:
        return self.start.date() if isinstance(self.start, datetime) else self.start

    def bounds(self, tz: tzinfo) -> tuple[date | datetime, date | datetime]:
        """Beginn und Ende; Uhrzeiten mit Zeitzone."""
        if not isinstance(self.start, datetime) or not isinstance(self.end, datetime):
            return self.start, self.end
        start, end = self.start.replace(tzinfo=tz), self.end.replace(tzinfo=tz)
        # Kurze Termine in der übersprungenen Stunde der Zeitumstellung
        if end.timestamp() <= start.timestamp():
            end = start + timedelta(minutes=1)
        return start, end

    def covers(self, day: date) -> bool:
        if isinstance(self.start, datetime) and isinstance(self.end, datetime):
            midnight = datetime(day.year, day.month, day.day)
            return self.start < midnight + timedelta(days=1) and self.end > midnight
        return self.start <= day < self.end


@dataclass(frozen=True, slots=True)
class Plan:
    """Plan einer Person."""

    id: str
    name: str
    owner: bool
    updated_at: datetime
    items: tuple[Item, ...]

    def shifts_on(self, day: date) -> list[Item]:
        """Alle Schichten, die an diesem Tag beginnen; an einem Tag sind mehrere Einsätze möglich."""
        found = [i for i in self.items if i.kind == "shift" and i.first_day == day]
        return sorted(found, key=lambda i: i.start) if all(i.is_work for i in found) else found

    def end_of_work(self, now: datetime, tz: tzinfo) -> datetime | None:
        """Ende des letzten Einsatzes am Tag des laufenden, sonst des nächsten Dienstes."""
        current = min(
            (i for i in self.items if i.is_work and i.bounds(tz)[1] > now), key=lambda i: i.bounds(tz), default=None
        )
        if current is None:
            return None
        return max(i.bounds(tz)[1] for i in self.shifts_on(current.first_day) if i.is_work)

    def shifts_from(self, now: datetime, tz: tzinfo) -> list[tuple[datetime, datetime]]:
        """Laufende und künftige Dienste mit Uhrzeit, nach Beginn sortiert."""
        found = [i.bounds(tz) for i in self.items if i.is_work]
        return sorted((b for b in found if b[1] > now))

    def has(self, category: str, day: date) -> bool:
        return any(i.kind == "event" and i.category == category and i.covers(day) for i in self.items)

    def is_free(self, day: date) -> bool | None:
        """Wie in der App: kein Dienstbeginn, keine Dienstreise, Schulung oder Bildungsurlaub; Urlaub und Sonderurlaub sind immer frei.

        None, wenn der Schichtplan für diesen Tag nicht gepflegt ist.
        """
        if self.has("vacation", day) or self.has("specialLeave", day):
            return True
        if any(self.has(c, day) for c in ("travel", "training", "educationalLeave")):
            return False
        shifts = self.shifts_on(day)
        if shifts:
            return not any(i.is_work for i in shifts)
        days = [i.first_day for i in self.items if i.kind == "shift"]
        return True if days and min(days) <= day <= max(days) else None


@dataclass(frozen=True, slots=True)
class Payload:
    """Vollständige Nachricht eines Geräts."""

    source: str
    generated_at: datetime
    common_free: frozenset[date] | None
    plans: tuple[Plan, ...]


def _item(raw: Any) -> Item:
    if not isinstance(raw, dict) or not isinstance(raw.get("allDay"), bool):
        raise InvalidPayload("Ungültiger Eintrag")
    all_day = raw["allDay"]
    start, end = _moment(raw.get("start"), all_day), _moment(raw.get("end"), all_day)
    if end <= start:
        raise InvalidPayload("Ende vor Beginn")
    if raw.get("kind") not in ("shift", "event"):
        raise InvalidPayload("Unbekannte Art")
    # Nur Zierde: Fehlt die Farbe oder ist sie ungültig, wählt die Karte eine
    color = raw.get("color")
    if not isinstance(color, str) or not COLOR.fullmatch(color):
        color = None
    return Item(
        uid=_text(raw.get("uid"), 250, required=True),
        kind=raw["kind"],
        category=_text(raw.get("category"), 64),
        title=_text(raw.get("title"), 500, required=True),
        all_day=all_day,
        start=start,
        end=end,
        location=_text(raw.get("location"), 1000),
        note=_text(raw.get("note"), 10_000),
        color=color,
    )


def _plan(raw: Any) -> Plan:
    if not isinstance(raw, dict) or not isinstance(raw.get("items"), list) or not isinstance(raw.get("owner"), bool):
        raise InvalidPayload("Ungültiger Plan")
    if len(raw["items"]) > MAX_ITEMS:
        raise InvalidPayload("Zu viele Einträge")
    return Plan(
        id=_text(raw.get("id"), 64, required=True),
        name=_text(raw.get("name"), 200, required=True).strip(),
        owner=raw["owner"],
        updated_at=_instant(raw.get("updated_at")),
        items=tuple(_item(i) for i in raw["items"]),
    )


def parse_payload(raw: Any) -> Payload:
    """Prüft eine Nachricht vollständig, bevor etwas übernommen wird."""
    if not isinstance(raw, dict) or raw.get("format") != FORMAT:
        raise InvalidPayload("Keine Daten der App Shift2Family")
    if raw.get("version") != 1:
        raise InvalidPayload("Bitte die Integration aktualisieren")
    plans, free = raw.get("plans"), raw.get("common_free")
    if not isinstance(plans, list) or not 1 <= len(plans) <= MAX_PLANS:
        raise InvalidPayload("Keine Pläne enthalten")
    if free is not None and (not isinstance(free, list) or len(free) > 1000):
        raise InvalidPayload("Ungültige freie Tage")
    return Payload(
        source=_text(raw.get("source"), 64, required=True),
        generated_at=_instant(raw.get("generated_at")),
        common_free=None if free is None else frozenset(_moment(d, True) for d in free),
        plans=tuple(_plan(p) for p in plans),
    )


def merge_plans(payloads: list[Payload]) -> dict[str, Plan]:
    """Führt mehrere Geräte zusammen: Das Gerät der Person selbst hat Vorrang, sonst der neuere Stand."""
    merged: dict[str, Plan] = {}
    for payload in payloads:
        for plan in payload.plans:
            current = merged.get(plan.id)
            if current is None or (plan.owner, plan.updated_at) > (current.owner, current.updated_at):
                merged[plan.id] = plan
    return merged


def merge_common_free(payloads: list[Payload]) -> frozenset[date] | None:
    """Freie Tage aus der neuesten Nachricht, die welche kennt."""
    known = [p for p in payloads if p.common_free is not None]
    return max(known, key=lambda p: p.generated_at).common_free if known else None

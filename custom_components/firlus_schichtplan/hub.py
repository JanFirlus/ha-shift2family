"""Empfängt, speichert und verteilt die Pläne."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from http import HTTPStatus
import logging
from typing import Any

from aiohttp.web import Request, Response, json_response

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN, FAMILY
from .display import Pairings
from .family_sync import FamilySync
from .plan import FORMAT, InvalidPayload, Payload, Plan, merge_common_free, merge_plans, parse_payload

_LOGGER = logging.getLogger(__name__)
MAX_BYTES = 8 * 1024 * 1024


class PlanHub:
    """Aktueller Stand aller Geräte, die an diese Integration senden."""

    def __init__(self, hass: HomeAssistant, entry_id: str, sync_path: str | None = None) -> None:
        self.hass = hass
        self.entry_id = entry_id
        self._sync_path = sync_path
        self.family_sync = FamilySync(hass, entry_id)
        self.pairings = Pairings()
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.{entry_id}", private=True)
        self._raw: dict[str, dict[str, Any]] = {}
        self._payloads: dict[str, Payload] = {}
        self._listeners: list[CALLBACK_TYPE] = []
        self.plans: dict[str, Plan] = {}
        self.common_free: frozenset[date] | None = None
        self.last_received: datetime | None = None

    async def async_load(self) -> None:
        """Lädt den letzten Stand, damit nach einem Neustart nichts fehlt."""
        stored = await self._store.async_load() or {}
        for source, raw in stored.get("sources", {}).items():
            try:
                self._payloads[source] = parse_payload(raw)
                self._raw[source] = raw
            except InvalidPayload as err:
                _LOGGER.warning("Gespeicherter Plan wird übersprungen: %s", err)
        if received := stored.get("last_received"):
            self.last_received = dt_util.parse_datetime(received)
        self._merge()

    async def async_remove(self) -> None:
        await self._store.async_remove()

    def _merge(self) -> None:
        payloads = list(self._payloads.values())
        self.plans = merge_plans(payloads)
        self.common_free = merge_common_free(payloads)

    async def _async_save(self) -> None:
        await self._store.async_save(
            {"sources": self._raw, "last_received": self.last_received.isoformat() if self.last_received else None}
        )

    async def async_handle_webhook(self, hass: HomeAssistant, webhook_id: str, request: Request) -> Response:
        """Nimmt einen Plan entgegen. Die App erkennt die Integration an der Antwort."""
        try:
            if (request.content_length or 0) > MAX_BYTES:
                raise InvalidPayload("Nachricht zu groß")
            raw = await request.json()
            # Verbindungstest der App: enthält keinen Plan, ändert und speichert nichts
            if isinstance(raw, dict) and raw.get("format") == FORMAT and raw.get("test") is True:
                answer = {"ok": True, "integration": DOMAIN, "plans": 0}
                # Nur auf Nachfrage: So findet die verbundene App den Familienabgleich ohne zweites Kopieren
                if raw.get("sync") is True:
                    answer["sync_path"] = self._sync_path
                return json_response(answer)
            payload = parse_payload(raw)
        except (ValueError, RecursionError) as err:
            message = str(err) if isinstance(err, InvalidPayload) else "Kein gültiges JSON"
            _LOGGER.warning("Übertragung abgelehnt: %s", message)
            return json_response({"ok": False, "error": message}, status=HTTPStatus.BAD_REQUEST)
        self._raw[payload.source] = raw
        self._payloads[payload.source] = payload
        self.last_received = dt_util.utcnow()
        self._merge()
        self._sync_devices()
        self.async_notify()
        await self._async_save()
        return json_response({"ok": True, "integration": DOMAIN, "plans": len(payload.plans)})

    @callback
    def _sync_devices(self) -> None:
        """Übernimmt neue Namen und entfernt Personen, die kein Gerät mehr sendet."""
        registry = dr.async_get(self.hass)
        for device in dr.async_entries_for_config_entry(registry, self.entry_id):
            plan_id = next((i[1] for i in device.identifiers if i[0] == DOMAIN), None)
            if plan_id is None or plan_id == FAMILY:
                continue
            if (plan := self.plans.get(plan_id)) is None:
                registry.async_remove_device(device.id)
            elif device.name != plan.name:
                registry.async_update_device(device.id, name=plan.name)

    async def async_forget(self, plan_id: str) -> None:
        """Löscht eine Person, zum Beispiel nach einem Gerätewechsel."""
        for source, raw in list(self._raw.items()):
            plans = [p for p in raw["plans"] if p["id"] != plan_id]
            if len(plans) == len(raw["plans"]):
                continue
            if plans:
                self._raw[source] = {**raw, "plans": plans}
                self._payloads[source] = parse_payload(self._raw[source])
            else:
                del self._raw[source], self._payloads[source]
        self._merge()
        self.async_notify()
        await self._async_save()

    @callback
    def async_listen(self, listener: CALLBACK_TYPE) -> Callable[[], None]:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def async_notify(self, _now: datetime | None = None) -> None:
        for listener in list(self._listeners):
            listener()

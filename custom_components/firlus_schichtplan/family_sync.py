"""Ablage für den Familienabgleich: verschlüsselte Pakete der Handys, je Gerät eines.

Home Assistant kennt den Schlüssel nicht und kann die Pakete nicht lesen. Zusammengeführt wird nur in der App.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
from http import HTTPStatus
import logging
import re
from typing import Any

from aiohttp.web import Request, Response, json_response

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)
FORMAT = "shift2family-sync"
VERSION = 1
MAX_GROUPS = 5
MAX_DEVICES = 20
MAX_DATA = 2 * 1024 * 1024
MAX_TOTAL = 16 * 1024 * 1024
GROUP = re.compile(r"[0-9a-f]{16}")
TOKEN = re.compile(r"[0-9a-f]{64}")
DEVICE = re.compile(r"[A-Za-z0-9_-]{8,64}")
DATA = re.compile(r"[A-Za-z0-9+/]+={0,2}")


class Rejected(Exception):
    """Abgelehnte Nachricht mit einem festen Code, den die App übersetzt."""

    def __init__(self, code: str, status: HTTPStatus = HTTPStatus.BAD_REQUEST) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def _match(pattern: re.Pattern[str], value: Any) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise Rejected("invalid")
    return value


class FamilySync:
    """Nimmt Pakete an und gibt die der anderen Geräte derselben Gruppe zurück."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.{entry_id}.sync", private=True)
        self._groups: dict[str, dict[str, Any]] = {}
        self._lock = asyncio.Lock()
        self._removed = False

    async def async_load(self) -> None:
        self._groups = (await self._store.async_load() or {}).get("groups", {})

    async def async_remove(self) -> None:
        """Löscht alle Pakete."""
        async with self._lock:
            # Eine noch laufende Anfrage darf danach nichts mehr ablegen
            self._removed = True
            self._groups = {}
            await self._store.async_remove()

    async def async_handle_webhook(self, hass: HomeAssistant, webhook_id: str, request: Request) -> Response:
        """Ein Abgleich: optional das eigene Paket ablegen oder löschen, dann die neuen Pakete der anderen lesen."""
        try:
            if (request.content_length or 0) > MAX_DATA + 64 * 1024:
                raise Rejected("too_large", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            try:
                raw = await request.json()
            except (ValueError, RecursionError) as err:
                raise Rejected("invalid") from err
            if not isinstance(raw, dict) or raw.get("format") != FORMAT:
                raise Rejected("invalid")
            if raw.get("version") != VERSION:
                raise Rejected("version")
            async with self._lock:
                devices = await self._async_exchange(raw)
        except Rejected as err:
            _LOGGER.warning("Familienabgleich abgelehnt: %s", err.code)
            return json_response({"ok": False, "integration": DOMAIN, "error": err.code}, status=err.status)
        # Die Uhrzeit braucht die App, um eine falsch gehende Uhr zu erkennen
        return json_response(
            {"ok": True, "integration": DOMAIN, "now": int(dt_util.utcnow().timestamp() * 1000), "devices": devices}
        )

    async def _async_exchange(self, raw: dict[str, Any]) -> list[dict[str, Any]]:
        group_id, token, device = _match(GROUP, raw.get("group")), _match(TOKEN, raw.get("token")), _match(DEVICE, raw.get("device"))
        if self._removed:
            raise Rejected("removed", HTTPStatus.GONE)
        known = raw.get("known", {})
        if not isinstance(known, dict):
            raise Rejected("invalid")
        leave = raw.get("leave") is True
        data = None if leave or raw.get("data") is None else raw["data"]
        if data is not None:
            if isinstance(data, str) and len(data) > MAX_DATA:
                raise Rejected("too_large", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            _match(DATA, data)

        # Gespeichert ist nur der Hash: Wer eine Sicherung liest, kann damit nichts ablegen
        proof = hashlib.sha256(token.encode()).hexdigest()
        group = self._groups.get(group_id)
        if group is not None and not hmac.compare_digest(group["proof"], proof):
            raise Rejected("forbidden", HTTPStatus.FORBIDDEN)

        if data is not None:
            await self._async_put(group_id, proof, device, data)
        elif leave and group is not None and device in group["devices"]:
            devices = {k: v for k, v in group["devices"].items() if k != device}
            groups = {k: v for k, v in self._groups.items() if k != group_id}
            await self._async_save({**groups, group_id: {**group, "devices": devices}} if devices else groups)
        if leave:
            return []

        return [
            {"device": other, "rev": box["rev"], **({} if known.get(other) == box["rev"] else {"data": box["data"]})}
            for other, box in self._groups.get(group_id, {"devices": {}})["devices"].items()
            if other != device
        ]

    async def _async_put(self, group_id: str, proof: str, device: str, data: str) -> None:
        group = self._groups.get(group_id) or {"proof": proof, "devices": {}}
        if group_id not in self._groups and len(self._groups) >= MAX_GROUPS:
            raise Rejected("full", HTTPStatus.INSUFFICIENT_STORAGE)
        if device not in group["devices"] and len(group["devices"]) >= MAX_DEVICES:
            raise Rejected("full", HTTPStatus.INSUFFICIENT_STORAGE)
        # Der Hash als Stand bleibt auch dann eindeutig, wenn ein Gerät geht und wiederkommt
        rev = hashlib.sha256(data.encode()).hexdigest()[:16]
        if group["devices"].get(device, {}).get("rev") == rev:
            return
        box = {"rev": rev, "data": data, "updated_at": dt_util.utcnow().isoformat()}
        groups = {**self._groups, group_id: {**group, "devices": {**group["devices"], device: box}}}
        if sum(len(b["data"]) for g in groups.values() for b in g["devices"].values()) > MAX_TOTAL:
            raise Rejected("full", HTTPStatus.INSUFFICIENT_STORAGE)
        await self._async_save(groups)

    async def _async_save(self, groups: dict[str, dict[str, Any]]) -> None:
        # Erst speichern, dann übernehmen: Die App hält ein bestätigtes Paket für sicher abgelegt
        await self._store.async_save({"groups": groups})
        self._groups = groups

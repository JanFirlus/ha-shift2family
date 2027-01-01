"""Einrichtung über die Oberfläche."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components import webhook
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_CODE, CONF_NAME, CONF_WEBHOOK_ID
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.network import NoURLAvailableError, get_url

from .const import CONF_SYNC_WEBHOOK_ID, DOMAIN
from .display import CONF_TOKEN_HASH, SUBENTRY_DISPLAY
from .family_sync import FamilySync

CONF_RESET_SYNC = "reset_sync"


def _placeholders(hass: HomeAssistant, webhook_id: str) -> dict[str, str]:
    """Adressen für die App: von unterwegs und im Heimnetz."""
    path = webhook.async_generate_path(webhook_id)

    def url(**kwargs: bool) -> str:
        try:
            return f"{get_url(hass, **kwargs)}{path}"
        except NoURLAvailableError:
            return "–"

    return {
        "external": url(allow_internal=False, allow_ip=False),
        "internal": url(allow_external=False, allow_cloud=False),
    }


class FirlusConfigFlow(ConfigFlow, domain=DOMAIN):
    """Erzeugt die geheime Webhook-Adresse und zeigt sie an."""

    VERSION = 1

    def __init__(self) -> None:
        self._webhook_id = webhook.async_generate_id()

    @classmethod
    @callback
    def async_get_supported_subentry_types(cls, config_entry: ConfigEntry) -> dict[str, type[ConfigSubentryFlow]]:
        return {SUBENTRY_DISPLAY: DisplayFlow}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(title="Shift2Family", data={CONF_WEBHOOK_ID: self._webhook_id, CONF_SYNC_WEBHOOK_ID: webhook.async_generate_id()})
        return self.async_show_form(step_id="user", description_placeholders=_placeholders(self.hass, self._webhook_id))

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Zeigt die Adressen erneut an und erneuert auf Wunsch die für den Familienabgleich."""
        entry = self._get_reconfigure_entry()
        if user_input is not None:
            if not user_input.get(CONF_RESET_SYNC):
                return self.async_abort(reason="shown")
            # Erst entladen, damit unter der alten Adresse nichts mehr ankommt
            loaded = entry.state is ConfigEntryState.LOADED
            sync = entry.runtime_data.family_sync if loaded else FamilySync(self.hass, entry.entry_id)
            await self.hass.config_entries.async_unload(entry.entry_id)
            await sync.async_remove()
            self.hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_SYNC_WEBHOOK_ID: webhook.async_generate_id()}
            )
            await self.hass.config_entries.async_setup(entry.entry_id)
            return self.async_abort(reason="sync_reset")
        sync = _placeholders(self.hass, entry.data[CONF_SYNC_WEBHOOK_ID]) if CONF_SYNC_WEBHOOK_ID in entry.data else {}
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema({vol.Optional(CONF_RESET_SYNC, default=False): bool}),
            description_placeholders={
                **_placeholders(self.hass, entry.data[CONF_WEBHOOK_ID]),
                "sync_external": sync.get("external", "–"),
                "sync_internal": sync.get("internal", "–"),
            },
        )


class DisplayFlow(ConfigSubentryFlow):
    """Gibt ein Wanddisplay frei, das gerade seinen Code zeigt."""

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        entry = self.hass.config_entries.async_get_known_entry(self.handler[0])
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_ready")
        errors = {}
        if user_input is not None:
            code = "".join(c for c in user_input[CONF_CODE] if c not in " -")
            if token_hash := entry.runtime_data.pairings.approve(code):
                return self.async_create_entry(
                    title=user_input[CONF_NAME].strip() or "Display", data={CONF_TOKEN_HASH: token_hash}
                )
            errors[CONF_CODE] = "invalid_code"
        schema = vol.Schema({vol.Required(CONF_CODE): str, vol.Required(CONF_NAME, default="Display"): str})
        return self.async_show_form(
            step_id="user", data_schema=self.add_suggested_values_to_schema(schema, user_input), errors=errors
        )

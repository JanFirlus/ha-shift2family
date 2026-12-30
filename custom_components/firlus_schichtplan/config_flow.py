"""Einrichtung über die Oberfläche."""

from __future__ import annotations

from typing import Any

from homeassistant.components import webhook
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_WEBHOOK_ID
from homeassistant.core import HomeAssistant
from homeassistant.helpers.network import NoURLAvailableError, get_url

from .const import DOMAIN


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

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(title="Shift2Family", data={CONF_WEBHOOK_ID: self._webhook_id})
        return self.async_show_form(step_id="user", description_placeholders=_placeholders(self.hass, self._webhook_id))

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Zeigt die Adresse erneut an, etwa für das Gerät des Partners."""
        if user_input is not None:
            return self.async_abort(reason="shown")
        webhook_id = self._get_reconfigure_entry().data[CONF_WEBHOOK_ID]
        return self.async_show_form(step_id="reconfigure", description_placeholders=_placeholders(self.hass, webhook_id))

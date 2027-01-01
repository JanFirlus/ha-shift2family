"""Shift2Family: empfängt Pläne aus der App Shift2Family von Webservice Firlus."""

from __future__ import annotations

from homeassistant.components import webhook
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_WEBHOOK_ID
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.typing import ConfigType

from .const import CONF_SYNC_WEBHOOK_ID, DOMAIN, FAMILY, PLATFORMS
from .display import async_register_views
from .family_sync import FamilySync
from .hub import PlanHub
from .websocket import async_register

type FirlusConfigEntry = ConfigEntry[PlanHub]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Registriert die Adressen für Wanddisplays, einmal je Start von Home Assistant."""
    async_register_views(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: FirlusConfigEntry) -> bool:
    """Richtet die Integration ein."""
    if CONF_SYNC_WEBHOOK_ID not in entry.data:
        # Vor Version 1.4.0 eingerichtet
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_SYNC_WEBHOOK_ID: webhook.async_generate_id()}
        )
    sync_id = entry.data[CONF_SYNC_WEBHOOK_ID]
    hub = PlanHub(hass, entry.entry_id, webhook.async_generate_path(sync_id))
    await hub.async_load()
    hub.family_sync = sync = FamilySync(hass, entry.entry_id)
    await sync.async_load()
    entry.runtime_data = hub
    async_register(hass)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    webhook_id = entry.data[CONF_WEBHOOK_ID]
    webhook.async_register(hass, DOMAIN, entry.title, webhook_id, hub.async_handle_webhook, allowed_methods=["POST"])
    entry.async_on_unload(lambda: webhook.async_unregister(hass, webhook_id))
    webhook.async_register(hass, DOMAIN, f"{entry.title} Sync", sync_id, sync.async_handle_webhook, allowed_methods=["POST"])
    entry.async_on_unload(lambda: webhook.async_unregister(hass, sync_id))
    # Tageswechsel, Dienstbeginn und Feierabend
    entry.async_on_unload(async_track_time_change(hass, hub.async_notify, second=0))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: FirlusConfigEntry) -> bool:
    """Entlädt die Integration."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: FirlusConfigEntry) -> None:
    """Löscht die gespeicherten Pläne und Pakete."""
    await PlanHub(hass, entry.entry_id).async_remove()
    await FamilySync(hass, entry.entry_id).async_remove()


async def async_remove_config_entry_device(hass: HomeAssistant, entry: FirlusConfigEntry, device: DeviceEntry) -> bool:
    """Erlaubt das Löschen einzelner Personen."""
    plan_id = next((i[1] for i in device.identifiers if i[0] == DOMAIN), None)
    if plan_id is None or plan_id == FAMILY:
        return False
    await entry.runtime_data.async_forget(plan_id)
    return True

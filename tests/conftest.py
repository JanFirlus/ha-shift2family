"""Gemeinsame Fixtures. `hass` liefert pytest-homeassistant-custom-component."""

import pytest


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Macht custom_components/ in jedem Test auffindbar."""


@pytest.fixture(autouse=True)
async def hass_config(hass):
    """Deutschland, mit Adressen fürs Heimnetz und für unterwegs."""
    await hass.config.async_set_time_zone("Europe/Berlin")
    hass.config.internal_url = "http://192.168.1.2:8123"
    hass.config.external_url = "https://ha.example.org"
    hass.config.language = "de"

"""Konstanten der Integration Shift2Family."""

from homeassistant.const import Platform

DOMAIN = "firlus_schichtplan"
FAMILY = "familie"
# Zweite geheime Adresse, nur für den Familienabgleich
CONF_SYNC_WEBHOOK_ID = "sync_webhook_id"
PLATFORMS = [Platform.BINARY_SENSOR, Platform.CALENDAR, Platform.SENSOR]
MANUFACTURER = "Webservice Firlus"

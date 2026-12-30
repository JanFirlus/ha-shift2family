"""Prüft den Familienabgleich über den echten Webhook."""

import json

import pytest
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.firlus_schichtplan import family_sync
from custom_components.firlus_schichtplan.const import DOMAIN

GROUP, TOKEN = "0123456789abcdef", "a" * 64
THOMAS, ANNA = "handy-thomas", "handy-anna"


@pytest.fixture
async def entry(hass):
    """Wie vor Version 1.4.0 eingerichtet: ohne Adresse für den Abgleich."""
    entry = MockConfigEntry(domain=DOMAIN, title="Shift2Family", data={"webhook_id": "h" * 32})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.fixture
def post(hass, hass_client_no_auth):
    async def send(hook: str, body: object) -> tuple[int, dict | None]:
        client = await hass_client_no_auth()
        res = await client.post(f"/api/webhook/{hook}", data=body if isinstance(body, str) else json.dumps(body))
        text = await res.text()
        return res.status, json.loads(text) if text else None

    return send


@pytest.fixture
def sync(entry, post):
    async def send(device: str, **more: object) -> tuple[int, dict]:
        body = {"format": "shift2family-sync", "version": 1, "group": GROUP, "token": TOKEN, "device": device, **more}
        return await post(entry.data["sync_webhook_id"], body)

    return send


def packages(answer):
    return {d["device"]: d.get("data") for d in answer[1]["devices"]}


async def test_austausch_zwischen_geraeten(sync):
    status, answer = await sync(THOMAS, data="VGhvbWFz")
    assert (status, answer["ok"], answer["integration"], answer["devices"]) == (200, True, DOMAIN, [])
    assert answer["now"] > 1_700_000_000_000
    first = await sync(ANNA, data="QW5uYQ==")
    assert packages(first) == {THOMAS: "VGhvbWFz"}, "Das eigene Paket kommt nicht zurück"
    known = {d["device"]: d["rev"] for d in first[1]["devices"]}
    assert packages(await sync(ANNA, known=known)) == {THOMAS: None}, "Bekanntes wird nicht erneut übertragen"
    await sync(THOMAS, data="TmV1")
    assert packages(await sync(ANNA, known=known)) == {THOMAS: "TmV1"}
    # Nur lesen verändert nichts
    assert packages(await sync(THOMAS)) == {ANNA: "QW5uYQ=="}


async def test_gruppen_und_nachweis_sind_getrennt(sync, hass_storage, entry):
    await sync(THOMAS, data="VGhvbWFz")
    for more in ({}, {"data": "Ym9lc2U="}, {"leave": True}):
        assert await sync(THOMAS, token="b" * 64, **more) == (403, {"ok": False, "integration": DOMAIN, "error": "forbidden"})
    assert packages(await sync(ANNA, group="f" * 16, token="c" * 64, data="QW5kZXJl")) == {}
    assert packages(await sync(ANNA)) == {THOMAS: "VGhvbWFz"}
    assert TOKEN not in json.dumps(hass_storage[f"{DOMAIN}.{entry.entry_id}.sync"]), "Der Nachweis steht nicht im Speicher"


async def test_verlassen_loescht_nur_das_eigene_paket(sync, hass_storage, entry):
    await sync(THOMAS, data="VGhvbWFz")
    await sync(ANNA, data="QW5uYQ==")
    assert (await sync(ANNA, leave=True, data="QW5uYQ=="))[1]["devices"] == []
    assert packages(await sync("handy-oma")) == {THOMAS: "VGhvbWFz"}
    await sync(THOMAS, leave=True)
    assert hass_storage[f"{DOMAIN}.{entry.entry_id}.sync"]["data"] == {"groups": {}}


async def test_ungueltiges_aendert_nichts(sync, post, entry):
    await sync(THOMAS, data="VGhvbWFz")
    hook = entry.data["sync_webhook_id"]
    for bad in ("", "[]", "{", '{"format":"x"}'):
        assert (await post(hook, bad))[1]["error"] == "invalid"
    for more in (
        {"group": "../../etc"}, {"token": None}, {"device": "x"}, {"device": 5}, {"data": "kein base64!"}, {"data": ""}, {"data": 5}, {"known": []},
    ):
        assert (await sync(**{"device": THOMAS, **more}))[:1] == (400,), more
    assert (await sync(THOMAS, version=2))[1]["error"] == "version"
    assert packages(await sync(ANNA)) == {THOMAS: "VGhvbWFz"}


async def test_grenzen(sync, monkeypatch):
    monkeypatch.setattr(family_sync, "MAX_DEVICES", 2)
    monkeypatch.setattr(family_sync, "MAX_GROUPS", 1)
    monkeypatch.setattr(family_sync, "MAX_DATA", 40)
    monkeypatch.setattr(family_sync, "MAX_TOTAL", 60)
    assert (await sync(THOMAS, data="A" * 41))[1]["error"] == "too_large"
    assert (await sync(THOMAS, data="A" * 32))[0] == 200
    assert (await sync(ANNA, data="A" * 32))[1]["error"] == "full"
    assert (await sync(ANNA, data="A" * 8))[0] == 200
    assert (await sync("handy-oma", data="A" * 8))[1]["error"] == "full"
    assert (await sync("handy-oma", group="f" * 16, data="A" * 8))[1]["error"] == "full"
    assert (await sync(THOMAS, data="B" * 32))[0] == 200, "Vorhandene Geräte können weiter ablegen"


async def test_neustart_und_entfernen(hass, sync, entry, hass_storage):
    await sync(THOMAS, data="VGhvbWFz")
    hook = entry.data["sync_webhook_id"]
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.data["sync_webhook_id"] == hook, "Die Adresse bleibt gleich"
    assert packages(await sync(ANNA)) == {THOMAS: "VGhvbWFz"}
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert not [k for k in hass_storage if k.startswith(DOMAIN)]


async def test_app_findet_die_adresse(post, entry):
    probe = {"format": "webservice-firlus-ha", "version": 1, "test": True}
    hook = entry.data["webhook_id"]
    assert "sync_path" not in (await post(hook, probe))[1]
    assert (await post(hook, {**probe, "sync": True}))[1]["sync_path"] == f"/api/webhook/{entry.data['sync_webhook_id']}"
    assert entry.data["sync_webhook_id"] != hook


async def test_adresse_erneuern(hass, sync, post, entry):
    await sync(THOMAS, data="VGhvbWFz")
    old, sensors = entry.data["sync_webhook_id"], entry.data["webhook_id"]
    running = entry.runtime_data.family_sync
    flow = hass.config_entries.flow
    form = await flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_RECONFIGURE, "entry_id": entry.entry_id})
    assert form["description_placeholders"]["sync_external"] == f"https://ha.example.org/api/webhook/{old}"
    done = await flow.async_configure(form["flow_id"], {"reset_sync": True})
    await hass.async_block_till_done()
    assert (done["type"], done["reason"], entry.state) == ("abort", "sync_reset", ConfigEntryState.LOADED)
    assert entry.data["sync_webhook_id"] != old
    assert entry.data["webhook_id"] == sensors
    # Home Assistant antwortet auf unbekannte Adressen mit 200 ohne Inhalt
    assert await post(old, {}) == (200, None)
    assert packages(await sync(ANNA)) == {}
    with pytest.raises(family_sync.Rejected):
        await running._async_exchange({"group": GROUP, "token": TOKEN, "device": THOMAS, "data": "VGhvbWFz"})

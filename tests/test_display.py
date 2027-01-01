"""Prüft Kopplung und Übersicht für Wanddisplays über die echten Adressen."""

from datetime import date, datetime, timedelta
import json
from unittest.mock import patch
from zoneinfo import ZoneInfo

from homeassistant.config_entries import SOURCE_USER
from homeassistant.setup import async_setup_component
import pytest

from custom_components.firlus_schichtplan import display
from custom_components.firlus_schichtplan.const import DOMAIN
from custom_components.firlus_schichtplan.plan import parse_payload

TZ = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 3, 2, 12, 0, tzinfo=TZ)
URL = f"/api/{DOMAIN}/display"


def item(kind, title, start, end, category="", **extra):
    return {
        "uid": f"{kind}-{title}-{start}", "kind": kind, "category": category, "title": title, "allDay": "T" not in start,
        "start": start, "end": end, "location": "Geheimer Ort", "note": "Geheime Notiz", **extra,
    }


def payload(*people):
    return {
        "format": "webservice-firlus-ha", "version": 1, "source": "handy", "generated_at": "2026-03-01T12:00:00Z", "common_free": None,
        "plans": [
            {"id": f"id-{n}", "name": name, "owner": n == 0, "updated_at": "2026-03-01T12:00:00Z", "items": items}
            for n, (name, items) in enumerate(people)
        ],
    }


THOMAS = ("Thomas", [
    item("shift", "Nachtschicht", "2026-03-02T22:00:00", "2026-03-03T06:00:00", color="#4B5D9B"),
    item("shift", "Frei", "2026-03-03", "2026-03-04"),
    item("shift", "Home Office", "2026-03-04T07:00:00", "2026-03-04T09:00:00"),
    item("shift", "Vor Ort", "2026-03-04T10:00:00", "2026-03-04T14:00:00"),
    item("shift", "Frühschicht", "2026-03-05T06:00:00", "2026-03-05T14:00:00"),
    item("event", "Urlaub", "2026-03-05", "2026-03-06", "vacation"),
])
ANNA = ("Anna", [item("event", "Messe", "2026-03-02T18:00:00", "2026-03-04T00:00:00", "private")])


@pytest.fixture
async def setup(hass, hass_client_no_auth, freezer):
    freezer.move_to(NOW)
    assert await async_setup_component(hass, "api", {})
    flow = hass.config_entries.flow
    form = await flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    entry = (await flow.async_configure(form["flow_id"], {}))["result"]
    await hass.async_block_till_done()
    return entry, await hass_client_no_auth()


async def call(client, method, path="", **kwargs):
    res = await client.request(method, URL + path, **kwargs)
    return res.status, await res.json()


async def approve(hass, entry, code, name="Küche"):
    flow = hass.config_entries.subentries
    form = await flow.async_init((entry.entry_id, "display"), context={"source": SOURCE_USER})
    return await flow.async_configure(form["flow_id"], {"code": code, "name": name})


async def pair(hass, entry, client, name="Küche"):
    _, started = await call(client, "POST", "/pair/start")
    assert (await approve(hass, entry, started["user_code"], name))["type"] == "create_entry"
    _, answer = await call(client, "POST", "/pair/token", json={"device_code": started["device_code"]})
    return answer["token"]


def bearer(token):
    return {"headers": {"Authorization": f"Bearer {token}"}}


async def test_kopplung(hass, setup, hass_storage):
    entry, client = setup
    status, started = await call(client, "POST", "/pair/start")
    assert (status, started["expires_in"], len(started["user_code"])) == (200, 600, 6)
    ask = {"json": {"device_code": started["device_code"]}}
    assert await call(client, "POST", "/pair/token", **ask) == (200, {"status": "pending"})

    wrong = f"{(int(started['user_code']) + 1) % 10**6:06d}"
    form = await approve(hass, entry, wrong)
    assert (form["type"], form["errors"]) == ("form", {"code": "invalid_code"})
    # Mit Leerzeichen wie auf dem Display
    code = f"{started['user_code'][:3]} {started['user_code'][3:]}"
    done = await hass.config_entries.subentries.async_configure(form["flow_id"], {"code": code, "name": "Küche"})
    assert done["type"] == "create_entry"

    status, answer = await call(client, "POST", "/pair/token", **ask)
    assert (status, answer["status"]) == (200, "approved")
    token = answer["token"]
    assert (await call(client, "POST", "/pair/token", **ask))[1] == answer, "Erneut abrufbar, falls die Antwort verloren ging"
    assert (await approve(hass, entry, started["user_code"]))["type"] == "form", "Ein Code gilt nur einmal"
    (subentry,) = entry.subentries.values()
    assert subentry.title == "Küche"
    assert token not in str(subentry.data), "Gespeichert ist nur der Hash"
    assert (await call(client, "GET", **bearer(token)))[0] == 200


async def test_widerruf_je_display(hass, setup):
    entry, client = setup
    kitchen, hall = await pair(hass, entry, client), await pair(hass, entry, client, "Flur")
    gone = next(s for s in entry.subentries.values() if s.title == "Küche")
    hass.config_entries.async_remove_subentry(entry, gone.subentry_id)
    assert await call(client, "GET", **bearer(kitchen)) == (401, {"error": "unauthorized"})
    assert (await call(client, "GET", **bearer(hall)))[0] == 200
    # Neustart der Integration: Token gilt weiter, vorher „nicht bereit“
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert await call(client, "GET", **bearer(hall)) == (503, {"error": "not_ready"})
    assert await call(client, "GET", **bearer(kitchen)) == (401, {"error": "unauthorized"})
    assert await call(client, "POST", "/pair/start") == (503, {"error": "not_ready"})
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert (await call(client, "GET", **bearer(hall)))[0] == 200
    assert await hass.config_entries.async_remove(entry.entry_id)
    assert (await call(client, "GET", **bearer(hall)))[0] == 401


async def test_ablauf_und_grenzen(hass, setup, freezer):
    entry, client = setup
    first = (await call(client, "POST", "/pair/start"))[1]
    for _ in range(display.MAX_PAIRINGS - 1):
        assert (await call(client, "POST", "/pair/start"))[0] == 200
    assert await call(client, "POST", "/pair/start") == (429, {"error": "too_many"})
    freezer.tick(timedelta(seconds=601))
    assert await call(client, "POST", "/pair/token", json={"device_code": first["device_code"]}) == (200, {"status": "expired"})
    assert (await approve(hass, entry, first["user_code"]))["type"] == "form"
    assert (await call(client, "POST", "/pair/start"))[0] == 200
    for body in ("", "{", "[]", '{"device_code":1}', " " * 2000):
        assert await call(client, "POST", "/pair/token", data=body) == (400, {"error": "invalid"})


async def test_kopplung_nur_im_heimnetz(hass, setup):
    entry, client = setup
    token = await pair(hass, entry, client)
    for blocked in (
        patch.object(display, "is_cloud_connection", return_value=True),
        patch.object(display, "is_local", return_value=False),
    ):
        with blocked:
            for path in ("/pair/start", "/pair/token"):
                assert await call(client, "POST", path, json={}) == (403, {"error": "local_only"})
            assert (await call(client, "GET", **bearer(token)))[0] == 200


async def test_zugriff_nur_mit_token(hass, setup, hass_access_token):
    entry, client = setup
    token = await pair(hass, entry, client)
    for headers in ({}, {"Authorization": token}, {"Authorization": "Bearer "}, {"Authorization": "Bearer falsch"}, {"Authorization": f"Basic {token}"}, {"Authorization": f"Bearer {hass_access_token}"}):
        assert await call(client, "GET", headers=headers) == (401, {"error": "unauthorized"}), headers
    # Das Display-Token öffnet sonst nichts in Home Assistant
    assert (await client.get("/api/states", **bearer(token))).status == 401
    for days in ("0", "8", "x", "-1", ""):
        assert await call(client, "GET", f"?days={days}", **bearer(token)) == (400, {"error": "invalid_days"})


async def test_uebersicht(hass, setup):
    entry, client = setup
    token = await pair(hass, entry, client)
    status, empty = await call(client, "GET", **bearer(token))
    assert (status, empty["persons"], empty["updated_at"], len(empty["days"])) == (200, [], None, 7)

    res = await client.post(f"/api/webhook/{entry.data['webhook_id']}", json=payload(THOMAS, ANNA))
    assert res.status == 200
    status, data = await call(client, "GET", "?days=5", **bearer(token))
    assert status == 200
    assert {k: v for k, v in data.items() if k != "days"} == {
        "version": 1, "title": "Shift2Family", "now": "2026-03-02T12:00:00+01:00", "updated_at": "2026-03-02T12:00:00+01:00",
        "persons": [{"name": "Thomas", "short": "TH", "color": "#4E79A7"}, {"name": "Anna", "short": "AN", "color": "#F28E2B"}],
    }
    days = data["days"]
    assert [(d["date"], d["weekday"]) for d in days][::4] == [("2026-03-02", 1), ("2026-03-06", 5)]
    shift = lambda title, start, end, color=None: {"title": title, "start": start, "end": end, "color": color}
    assert [d["persons"][0] for d in days] == [
        {"status": "work", "shifts": [shift("Nachtschicht", "22:00", "06:00", "#4B5D9B")]},
        {"status": "free", "shifts": [shift("Frei", None, None)]},
        {"status": "work", "shifts": [shift("Home Office", "07:00", "09:00"), shift("Vor Ort", "10:00", "14:00")]},
        # Urlaub: die geplante Frühschicht erscheint nicht
        {"status": "free", "shifts": []},
        {"status": "unknown", "shifts": []},
    ]
    assert {d["persons"][1]["status"] for d in days} == {"unknown"}, "Nicht gepflegt gilt nicht als frei"
    event = lambda person, title, start, end: {"person": person, "title": title, "start": start, "end": end}
    assert [d["events"] for d in days] == [
        [event(1, "Messe", "18:00", None)], [event(1, "Messe", None, "00:00")], [], [event(0, "Urlaub", None, None)], [],
    ]
    assert "Geheim" not in json.dumps(data)


@pytest.mark.parametrize("char", ["a", '"', "ü", "😀", "\x01", "\ud83d"])
def test_hoechstens_8_kb(char):
    """Auch ein übervoller Plan bleibt unter der Grenze und nennt, was fehlt."""
    day = lambda n: date(2026, 3, 2) + timedelta(days=n)
    items = [
        item(kind, char * 80 + "x", f"{day(n)}T{h:02d}:00:00", f"{day(n)}T{h:02d}:30:00", color="#123456")
        for n in range(7) for h in range(20) for kind in ("shift", "event")
    ]
    plans = list(parse_payload(payload(*[(char * 50 + "x", items)] * 8)).plans)
    body = display.overview(char * 99, plans, NOW, NOW, 7)
    assert len(body) <= display.MAX_BYTES
    data = json.loads(body)
    assert (len(data["persons"]), data["more_persons"]) == (6, 2)
    for d in data["days"]:
        assert len(d["events"]) + d["more_events"] == 120
        assert all(len(p["shifts"]) + p["more_shifts"] == 20 for p in d["persons"])


def test_kuerzel():
    assert display._shorts(["Anna", "Andreas", "Anna Kurz", "Jo", "X", "X", "😀", "Çelik"]) == ["AN", "AD", "AK", "JO", "X2", "X3", "?2", "ÇE"]

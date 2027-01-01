"""Prüft die Integration mit der Originalnachricht der App über den echten Webhook."""

from datetime import datetime
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from homeassistant import config_entries
from homeassistant.components.calendar import CalendarEntityFeature
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import SupportsResponse
from homeassistant.helpers import device_registry as dr, entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.firlus_schichtplan.const import DOMAIN

HERE = Path(__file__).parent
SOURCE = HERE.parent / "custom_components" / DOMAIN
PAYLOAD = json.loads((HERE / "payload.json").read_text(encoding="utf-8"))
TZ = ZoneInfo("Europe/Berlin")


@pytest.fixture
def post(hass, hass_client_no_auth):
    """Sendet wie die App: ohne Anmeldung, nur an die geheime Adresse."""

    async def send(hook: str, body: object) -> tuple[int, dict | None]:
        client = await hass_client_no_auth()
        text = body if isinstance(body, str) else json.dumps(body)
        res = await client.post(f"/api/webhook/{hook}", data=text, headers={"Content-Type": "application/json"})
        await hass.async_block_till_done()
        answer = await res.text()
        return res.status, json.loads(answer) if answer else None

    return send


async def add(hass):
    flow = hass.config_entries.flow
    form = await flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert form["type"] == "form"
    urls = form["description_placeholders"]
    done = await flow.async_configure(form["flow_id"], {})
    await hass.async_block_till_done()
    entry = done["result"]
    hook = entry.data["webhook_id"]
    assert urls == {"external": f"https://ha.example.org/api/webhook/{hook}", "internal": f"http://192.168.1.2:8123/api/webhook/{hook}"}
    assert entry.state is ConfigEntryState.LOADED
    return entry, hook


async def test_adresse_erneut_anzeigen(hass):
    entry, hook = await add(hass)
    form = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    )
    assert form["description_placeholders"]["external"].endswith(hook)
    done = await hass.config_entries.flow.async_configure(form["flow_id"], {})
    assert (done["type"], done["reason"]) == ("abort", "shown")
    assert entry.data["webhook_id"] == hook


async def test_app_daten_werden_zu_entitaeten(hass, post, freezer):
    freezer.move_to(datetime(2026, 3, 2, 12, 0, tzinfo=TZ))
    _, hook = await add(hass)
    assert await post(hook, PAYLOAD) == (200, {"ok": True, "integration": DOMAIN, "plans": 2})
    state = lambda e: hass.states.get(e).state
    assert state("sensor.thomas_schicht_heute") == "Nachtschicht"
    assert state("sensor.thomas_schicht_morgen") == "Frei"
    assert state("sensor.thomas_naechster_dienst") == "2026-03-02T21:00:00+00:00"
    assert state("sensor.thomas_feierabend") == "2026-03-03T05:00:00+00:00"
    assert state("binary_sensor.thomas_frei") == "off"
    assert state("binary_sensor.thomas_urlaub") == "off"
    assert state("binary_sensor.familie_gemeinsam_frei") == "off"
    assert hass.states.get("sensor.anna_schicht_heute") is not None
    assert hass.states.get("sensor.thomas_schicht_heute").name == "Thomas Schicht heute"
    # Zeitlauf ohne neue Übertragung: nur der Minutentakt
    for when, expected in [
        ((2026, 3, 3, 3, 0), {"sensor.thomas_feierabend": "2026-03-03T05:00:00+00:00", "sensor.thomas_schicht_heute": "Frei", "binary_sensor.thomas_frei": "on", "binary_sensor.familie_gemeinsam_frei": "on"}),
        ((2026, 3, 3, 8, 0), {"sensor.thomas_feierabend": "unknown", "sensor.thomas_naechster_dienst": "unknown"}),
        ((2026, 3, 5, 8, 0), {"binary_sensor.thomas_urlaub": "on", "binary_sensor.thomas_frei": "on"}),
        ((2026, 3, 9, 8, 0), {"binary_sensor.thomas_urlaub": "off", "binary_sensor.thomas_frei": "unknown", "sensor.thomas_schicht_heute": "Keine Schicht"}),
    ]:
        freezer.move_to(datetime(*when, tzinfo=TZ))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert {k: hass.states.get(k).state for k in expected} == expected, when
    cal = hass.data["calendar"].get_entity("calendar.familienplaner")
    events = await cal.async_get_events(hass, datetime(2026, 3, 1, tzinfo=TZ), datetime(2026, 3, 8, tzinfo=TZ))
    assert [e.summary for e in events] == ["Thomas: Nachtschicht", "Thomas: Frei", "Anna: Frei", "Thomas: Urlaub"]
    assert (str(events[-1].start), str(events[-1].end)) == ("2026-03-04", "2026-03-07")


async def test_sonderfaelle(hass, post, freezer):
    """Sonderurlaub ist frei, Schulung und Bildungsurlaub nicht, auch wenn im Plan „Frei“ steht; für Krankheit gibt es keine Entität."""
    freezer.move_to(datetime(2026, 3, 3, 8, 0, tzinfo=TZ))
    _, hook = await add(hass)
    for category, key in (("training", "schulung"), ("educationalLeave", "bildungsurlaub"), ("specialLeave", "sonderurlaub"), ("sick", None)):
        payload = json.loads(json.dumps(PAYLOAD))
        payload["plans"][0]["items"].append({
            "uid": "sonderfall", "kind": "event", "category": category, "title": "Test", "allDay": True,
            "start": "2026-03-03", "end": "2026-03-04", "location": "", "note": "",
        })
        assert (await post(hook, payload))[0] == 200
        await hass.async_block_till_done()
        on = {k for k in ("frei", "schulung", "bildungsurlaub", "sonderurlaub") if hass.states.get(f"binary_sensor.thomas_{k}").state == "on"}
        assert on == {"schulung": {"schulung"}, "bildungsurlaub": {"bildungsurlaub"}, "sonderurlaub": {"sonderurlaub", "frei"}, None: {"frei"}}[key], category
    assert not [s for s in hass.states.async_entity_ids() if "krank" in s]


async def test_karte_liest_plan(hass, post, hass_ws_client):
    """Was die Shift2Family-Karte abfragt: Einträge mit Farbe, freie und unbekannte Tage."""
    entry, hook = await add(hass)
    ws = await hass_ws_client(hass)

    async def ask(start, end):
        await ws.send_json_auto_id({"type": f"{DOMAIN}/plan", "start": start, "end": end})
        answer = await ws.receive_json()
        return answer["result"] if answer["success"] else answer["error"]["code"]

    assert (await ask("2026-03-02", "2026-03-09"))["persons"] == []
    colored = json.loads(json.dumps(PAYLOAD))
    colored["plans"][0]["items"][0]["color"] = "#4B5D9B"
    await post(hook, colored)
    plan = await ask("2026-03-02", "2026-03-09")
    thomas, anna = plan["persons"]
    assert (thomas["name"], thomas["entity_id"]) == ("Thomas", "calendar.thomas_kalender")
    assert [(i["title"], i["start"], i["color"]) for i in thomas["items"]] == [
        ("Nachtschicht", "2026-03-02T22:00:00+01:00", "#4B5D9B"), ("Frei", "2026-03-03", None), ("Urlaub", "2026-03-04", None),
    ]
    assert thomas["free"] == ["2026-03-03", "2026-03-04", "2026-03-05", "2026-03-06"]
    assert anna["free"] == ["2026-03-03"], "Nicht gepflegte Tage gelten nicht als frei"
    assert plan["common_free"] == ["2026-03-03"]
    assert hass.states.get(plan["updated_entity"]).state != "unknown"
    # Nachtschicht vom Vortag gehört noch zum 3. März
    assert [i["title"] for i in (await ask("2026-03-03", "2026-03-04"))["persons"][0]["items"]] == ["Nachtschicht", "Frei"]
    await post(hook, {**PAYLOAD, "common_free": None})
    assert (await ask("2026-03-02", "2026-03-09"))["common_free"] is None
    assert await ask("2026-03-02", "2026-03-02") == "invalid_format"
    assert await ask("2026-03-02", "2027-03-02") == "invalid_format"
    colored["plans"][0]["items"][0]["color"] = "red;}"
    assert (await post(hook, colored))[0] == 200
    assert (await ask("2026-03-02", "2026-03-09"))["persons"][0]["items"][0]["color"] is None
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert await ask("2026-03-02", "2026-03-09") == "not_found"


async def test_nur_lesend(hass, post):
    """Die Integration bietet keine Schreibfunktion und ändert empfangene Daten nicht."""
    entry, hook = await add(hass)
    before = json.dumps(PAYLOAD, sort_keys=True)
    _, answer = await post(hook, PAYLOAD)
    assert set(answer) == {"ok", "integration", "plans"}, "Es fließen keine Plandaten zurück"
    assert set(hass.services.async_services()[DOMAIN]) == {"get_overview"}
    assert hass.services.supports_response(DOMAIN, "get_overview") is SupportsResponse.ONLY
    for name in ("calendar.familienplaner", "calendar.thomas_kalender"):
        features = hass.states.get(name).attributes.get("supported_features", 0)
        assert not features & (CalendarEntityFeature.CREATE_EVENT | CalendarEntityFeature.UPDATE_EVENT | CalendarEntityFeature.DELETE_EVENT)
    assert {e.domain for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)} == {"sensor", "binary_sensor", "calendar"}
    assert json.dumps(entry.runtime_data._raw[PAYLOAD["source"]], sort_keys=True) == before
    text = "".join(p.read_text(encoding="utf-8") for p in SOURCE.glob("*.py"))
    for forbidden in ("ClientSession", "async_get_clientsession", "requests", "httpx", "async_create_event", "async_update_event", "async_delete_event"):
        assert forbidden not in text


async def test_verbindungstest_aendert_nichts(hass, post, hass_storage):
    probe = {"format": "webservice-firlus-ha", "version": 1, "test": True}
    entry, hook = await add(hass)
    assert await post(hook, probe) == (200, {"ok": True, "integration": DOMAIN, "plans": 0})
    assert (entry.runtime_data.plans, entry.runtime_data.last_received) == ({}, None)
    assert f"{DOMAIN}.{entry.entry_id}" not in hass_storage
    await post(hook, PAYLOAD)
    received = entry.runtime_data.last_received
    await post(hook, probe)
    assert (len(entry.runtime_data.plans), entry.runtime_data.last_received) == (2, received)
    # Auf diese Meldung verlässt sich die App bei Integrationen, die den Test noch nicht kennen
    assert await post(hook, {**probe, "test": False}) == (400, {"ok": False, "error": "Keine Pläne enthalten"})


async def test_ablehnen_umbenennen_entfernen_neustart(hass, post, hass_storage):
    entry, hook = await add(hass)
    await post(hook, PAYLOAD)
    for bad in ["", "[]", "{", '{"format":"x"}', {**PAYLOAD, "version": 9}, {**PAYLOAD, "plans": []}, {**PAYLOAD, "common_free": ["2026-13-01"]}]:
        status, answer = await post(hook, bad)
        assert (status, answer["ok"]) == (400, False)
    assert len(entry.runtime_data.plans) == 2, "Ungültiges darf nichts verändern"
    # Unbekannte Adresse: HA antwortet mit 200 ohne Inhalt, darauf verlässt sich die App
    assert await post("falsch", PAYLOAD) == (200, None)

    one = json.loads(json.dumps(PAYLOAD))
    one["plans"] = one["plans"][:1]
    one["plans"][0]["name"] = "Tom"
    await post(hook, one)
    devices = {d.name for d in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)}
    assert devices == {"Tom", "Familie"}
    assert hass.states.get("sensor.anna_schicht_heute") is None
    assert hass.states.get("sensor.thomas_schicht_heute") is not None, "Kennung bleibt trotz neuem Namen"
    # Person kommt wieder
    await post(hook, PAYLOAD)
    assert hass.states.get("sensor.anna_schicht_heute") is not None

    # Partnergerät: eigener Plan hat Vorrang vor der Kopie
    anna = json.loads(json.dumps(PAYLOAD))
    anna["source"] = "handy-anna"
    anna["plans"] = [{**PAYLOAD["plans"][1], "owner": True, "name": "Anna K.", "updated_at": "2020-01-01T00:00:00Z"}]
    await post(hook, anna)
    assert entry.runtime_data.plans[PAYLOAD["plans"][1]["id"]].name == "Anna K."

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert len(entry.runtime_data.plans) == 2, "Stand übersteht den Neustart"
    assert hass.states.get("sensor.thomas_schicht_heute").state != "unavailable"
    assert (await post(hook, PAYLOAD))[0] == 200
    key = f"{DOMAIN}.{entry.entry_id}"
    assert key in hass_storage
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert key not in hass_storage


def texts(language: str) -> dict[str, str]:
    def flat(node: dict, prefix: str = "") -> dict[str, str]:
        out = {}
        for key, value in node.items():
            out |= flat(value, f"{prefix}{key}.") if isinstance(value, dict) else {prefix + key: value}
        return out

    return flat(json.loads((SOURCE / "translations" / f"{language}.json").read_text(encoding="utf-8")))


@pytest.mark.parametrize("language", ["en", "fr", "es", "it"])
def test_uebersetzung_vollstaendig(language):
    """Gleiche Schlüssel und Platzhalter wie im Deutschen, echte Zeilenumbrüche."""
    source, target = texts("de"), texts(language)
    assert target.keys() == source.keys()
    for key, text in target.items():
        assert text.strip(), key
        assert "\\" not in text, f"{key}: maskierter Zeilenumbruch"
        assert sorted(re.findall(r"{\w+}", text)) == sorted(re.findall(r"{\w+}", source[key])), key


@pytest.mark.parametrize(("language", "name"), [("fr", "Thomas Poste du jour"), ("es", "Thomas Turno de hoy"), ("it", "Thomas Turno di oggi")])
async def test_sprache_aendert_nur_die_namen(hass, post, language, name):
    hass.config.language = language
    _, hook = await add(hass)
    await post(hook, PAYLOAD)
    assert hass.states.get("sensor.thomas_schicht_heute").name == name
    for fixed in ("binary_sensor.familie_gemeinsam_frei", "calendar.familienplaner", "calendar.thomas_kalender"):
        assert hass.states.get(fixed) is not None, fixed


async def test_mehrere_einsaetze_am_tag(hass, post, freezer):
    freezer.move_to(datetime(2026, 3, 10, 8, 0, tzinfo=TZ))
    _, hook = await add(hass)
    body = json.loads(json.dumps(PAYLOAD))
    shift = lambda n, title, start, end: {
        "uid": f"id-45-shift-2026-03-10{n}", "kind": "shift", "category": title, "title": title, "allDay": False,
        "start": f"2026-03-10T{start}:00", "end": f"2026-03-10T{end}:00", "location": "", "note": "",
    }
    body["plans"][0]["items"] = [
        shift("", "Home Office", "07:00", "09:00"), shift("-2", "Vor Ort", "10:00", "14:00"), shift("-3", "Home Office", "15:00", "17:00"),
    ]
    assert (await post(hook, body))[0] == 200
    today = hass.states.get("sensor.thomas_schicht_heute")
    assert today.state == "Home Office, Vor Ort, Home Office"
    assert (today.attributes["beginn"], today.attributes["ende"]) == ("2026-03-10T07:00:00+01:00", "2026-03-10T17:00:00+01:00")
    assert [e["name"] for e in today.attributes["einsaetze"]] == ["Home Office", "Vor Ort", "Home Office"]
    assert hass.states.get("binary_sensor.thomas_frei").state == "off"
    # Im ersten Einsatz, in der Pause und im letzten: Feierabend ist immer das Ende des letzten
    for hour, following in [(8, "2026-03-10T09:00:00+00:00"), (9, "2026-03-10T09:00:00+00:00"), (16, "unknown")]:
        freezer.move_to(datetime(2026, 3, 10, hour, 30, tzinfo=TZ))
        async_fire_time_changed(hass, datetime(2026, 3, 10, hour, 30, tzinfo=TZ))
        await hass.async_block_till_done()
        assert hass.states.get("sensor.thomas_feierabend").state == "2026-03-10T16:00:00+00:00", hour
        assert hass.states.get("sensor.thomas_naechster_dienst").state == following, hour

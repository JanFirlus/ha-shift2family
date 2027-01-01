"""Prüft die Aktion get_overview mit Daten über den echten Webhook."""

from datetime import date, datetime, timedelta
import json
from zoneinfo import ZoneInfo

from homeassistant.config_entries import SOURCE_USER
from homeassistant.exceptions import ServiceValidationError
import pytest
import voluptuous as vol

from custom_components.firlus_schichtplan import overview
from custom_components.firlus_schichtplan.const import DOMAIN
from custom_components.firlus_schichtplan.plan import parse_payload

TZ = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 3, 2, 12, 0, tzinfo=TZ)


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
    item("event", "Urlaub", "2026-03-05", "2026-03-06", "vacation", color="#2E8B57"),
])
ANNA = ("Anna", [item("event", "Messe", "2026-03-02T18:00:00", "2026-03-04T00:00:00", "private")])


@pytest.fixture
async def setup(hass, hass_client_no_auth, freezer):
    freezer.move_to(NOW)
    flow = hass.config_entries.flow
    form = await flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    entry = (await flow.async_configure(form["flow_id"], {}))["result"]
    await hass.async_block_till_done()
    return entry, await hass_client_no_auth()


async def ask(hass, **data):
    return await hass.services.async_call(DOMAIN, "get_overview", data, blocking=True, return_response=True)


async def test_ungueltig_oder_nicht_bereit(hass, setup):
    entry, _ = setup
    for days in (0, 8, "x"):
        with pytest.raises(vol.Invalid):
            await ask(hass, days=days)
    assert len((await ask(hass, days=1))["days"]) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(ServiceValidationError) as err:
        await ask(hass)
    assert err.value.translation_key == "not_ready"


async def test_uebersicht(hass, setup):
    entry, client = setup
    empty = await ask(hass)
    assert (empty["persons"], empty["updated_at"], len(empty["days"])) == ([], None, 7)

    res = await client.post(f"/api/webhook/{entry.data['webhook_id']}", json=payload(THOMAS, ANNA))
    assert res.status == 200
    data = await ask(hass, days=5)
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
    event = lambda person, title, start, end, color=None: {"person": person, "title": title, "start": start, "end": end, "color": color}
    assert [d["events"] for d in days] == [
        [event(1, "Messe", "18:00", None)], [event(1, "Messe", None, "00:00")], [], [event(0, "Urlaub", None, None, "#2E8B57")], [],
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
    data = overview.overview(char * 99, plans, NOW, NOW, 7)
    assert len(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()) <= overview.MAX_BYTES
    assert (len(data["persons"]), data["more_persons"]) == (6, 2)
    for d in data["days"]:
        assert len(d["events"]) + d["more_events"] == 120
        assert all(len(p["shifts"]) + p["more_shifts"] == 20 for p in d["persons"])


def test_kuerzel():
    assert overview._shorts(["Anna", "Andreas", "Anna Kurz", "Jo", "X", "X", "😀", "Çelik"]) == ["AN", "AD", "AK", "JO", "X2", "X3", "?2", "ÇE"]

# Shift2Family for Home Assistant

Brings the shift plans of the Shift2Family app into Home Assistant: calendars,
sensors for automations and the data for the
[Shift2Family card](https://github.com/JanFirlus/ha-schichtplan-card).

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://github.com/hacs/integration)

> The Shift2Family app for iPhone is **currently in testing** and not yet in the
> App Store. Sending to Home Assistant needs **Plus** or **Family** in the app.
>
> Without the app, import plans from a calendar link, an `.ics` file or text with
> [Shift2Family ICS](https://github.com/JanFirlus/ha_schichtplan). Both
> integrations can run side by side.

## Installation

Needs Home Assistant 2025.3 or later.

### Home Assistant 2026.11 or later: Marketplace

HACS is built into Home Assistant as the **Marketplace** since 2026.11.

[![Open in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=JanFirlus&repository=ha-shift2family&category=integration)

Or open **Settings › Marketplace › Add from link** and enter
`https://github.com/JanFirlus/ha-shift2family`. Home Assistant asks for a
GitHub connection the first time. Then install **Shift2Family** and restart Home Assistant
if it asks for it.

### Home Assistant 2026.10 or earlier: HACS

HACS → ⋮ → Custom repositories → add `https://github.com/JanFirlus/ha-shift2family`
as type **Integration**, then install **Shift2Family** and restart Home Assistant
if it asks for it.

### Manual

Copy `custom_components/firlus_schichtplan` to `config/custom_components/` and
restart Home Assistant.

If you copied the folder by hand before, install it from the Marketplace or HACS
over the existing one and restart Home Assistant. Do not delete the integration under **Devices & services**: address,
entities and plans stay as they are.

## Connect the app

1. In Home Assistant, open **Settings › Devices & services › Add integration**
   and choose **Shift2Family**.
2. Copy one of the two addresses. The first works at home and away and needs an
   external `https://` address for Home Assistant; the second works only in your
   home network. "–" means that Home Assistant has no such address, see
   **Settings › System › Network**.
3. Confirm with **OK**. The address works only after that.
4. In the app, open **Settings › Home Assistant**, paste the address and tap
   **Connect and test**. The app sends a test message without any plan data, then
   shows the recipient and what will be transferred.
5. Confirm. The app sends the plan and reports **Connected**.

To see the address again, for example for your partner's iPhone, open the
integration and choose **⋮ › Reconfigure**. Every device can use the same address.

## Family sync

From version 1.4.0 the integration can also pass changes between the phones of a
family group. The app needs a version that supports it. One Home Assistant per
family is enough; the other members need only the app and an invitation.

- Each phone stores one package, encrypted in the app with the key of the family
  group. Home Assistant does not have the key and cannot read or merge packages.
- The sync has its own secret address, separate from the one for sensors. The app
  finds it when it is connected as described above.
- When someone leaves the group: create a new code in the app, then choose
  **⋮ › Reconfigure › New address for family sync**. This deletes all packages;
  invite the remaining members again.
- Limits: 5 groups, 20 devices per group, 2 MB per package.

The app sends about 5 seconds after a change and every 30 minutes while it is
open. When it is closed, iOS decides when it runs. Each transfer covers 31 days
back and 400 days ahead, so Home Assistant keeps working with the right plan in
between.

## Wall display

From version 1.5.0 a wall display can read an overview of the next seven days:
names, shifts and events, without locations and notes. The display needs firmware
that supports it; the interface is described under [Display API](#display-api).

1. Start the pairing on the display. It shows a six-digit code.
2. In Home Assistant, open the integration and choose **Pair display**. Enter the code
   and a name within ten minutes. This needs an administrator.

Each display gets its own read-only access. To revoke it, delete the display under the
integration. Pairing works only in your home network.

## Entities

Example for a person called Thomas. Entity IDs are the same in every language and
stay when the person is renamed.

| Entity | Content |
|---|---|
| `sensor.thomas_schicht_heute`, `sensor.thomas_schicht_morgen` | Name of the shift today and tomorrow, start and end as attributes `beginn` and `ende`. With several work periods on one day the state lists all names, `beginn` and `ende` span the day and `einsaetze` holds each period |
| `sensor.thomas_naechster_dienst` | Start of the next shift (timestamp) |
| `sensor.thomas_feierabend` | End of the current, otherwise of the next shift; with several work periods the end of the last one that day (timestamp) |
| `binary_sensor.thomas_frei`, `_urlaub`, `_sonderurlaub`, `_dienstreise`, `_schulung`, `_bildungsurlaub` | Day off, vacation, special leave, business trip, training, educational leave today |
| `calendar.thomas_kalender` | Shifts and events of the person |
| `calendar.familienplaner` | All transferred persons |
| `binary_sensor.familie_gemeinsam_frei` | Everyone is off today (needs Family) |
| `sensor.familie_letzte_uebertragung` | Last transfer (timestamp) |

Example: turn on the heating 45 minutes before the next shift.

```yaml
triggers:
  - trigger: time
    at:
      entity_id: sensor.thomas_naechster_dienst
      offset: "-00:45:00"
actions:
  - action: climate.turn_on
    target:
      entity_id: climate.bathroom
```

## Privacy

- The integration only answers requests from the app, the card and paired displays. It has no services, no
  editable calendars and never contacts anyone itself.
- Both addresses are secrets like a password. Whoever knows the one for sensors can
  send plans, but not read them.
- Family sync: Home Assistant sees the identifiers of group and device, time and size
  of a package, but no names, shifts or events. Storing and fetching needs a proof
  derived from the group code, of which only a hash is stored.
- Wall displays: each one has its own token, of which only a hash is stored. It opens the
  overview and nothing else in Home Assistant. Everyone in front of the display sees it.
- The last received plan is stored in Home Assistant's own storage and is part of
  its backups. Deleting the integration deletes it.
- Private events stay in the app. Sick days (own or child) are private by default, so
  Home Assistant keeps showing the planned shift. There is no entity for them.

## Troubleshooting

| Message in the app | What to do |
|---|---|
| Home Assistant is unreachable. | Check that the iPhone can open Home Assistant at this address |
| No Shift2Family integration found. Check the webhook URL. | Confirm the dialog in Home Assistant with OK, or copy the address again |
| Outside your home network, use https://. | Use the external `https://` address |
| This address redirects. Enter the final webhook URL. | Enter the final address, usually `https://` instead of `http://` |

## Display API

All answers are JSON. Errors have the form `{"error": "<code>"}`.

**Pairing**, only from the home network and without login:

| Request | Answer |
|---|---|
| `POST /api/firlus_schichtplan/display/pair/start` | `{"device_code": "…", "user_code": "042137", "expires_in": 600, "interval": 5}` |
| `POST /api/firlus_schichtplan/display/pair/token` with `{"device_code": "…"}` | `{"status": "pending"}`, `{"status": "approved", "token": "…"}` or `{"status": "expired"}` |

Show `user_code`, keep `device_code` secret and ask every `interval` seconds. The token
has no expiry date. Restarting Home Assistant discards open pairings (`expired`).

**Overview:** `GET /api/firlus_schichtplan/display?days=7` with
`Authorization: Bearer <token>`; `days` is 1 to 7, starting today. At most 8 KB.

```json
{
  "version": 1,
  "title": "Shift2Family",
  "now": "2026-03-02T12:00:00+01:00",
  "updated_at": "2026-03-02T11:42:10+01:00",
  "persons": [
    {"name": "Thomas", "short": "TH", "color": "#4E79A7"},
    {"name": "Anna", "short": "AN", "color": "#F28E2B"}
  ],
  "days": [
    {
      "date": "2026-03-02",
      "weekday": 1,
      "persons": [
        {"status": "work", "shifts": [{"title": "Nachtschicht", "start": "22:00", "end": "06:00", "color": "#4B5D9B"}]},
        {"status": "unknown", "shifts": []}
      ],
      "events": [{"person": 1, "title": "Messe", "start": "18:00", "end": null}]
    }
  ]
}
```

- `days[].persons` has the same order as `persons`; `events[].person` is an index into it.
- `status`: `work` (also business trip, training, educational leave), `free` or `unknown`.
  `unknown` means that the plan has no entry for this day; do not show it as free.
- Shifts are listed on the day they start. An `end` not after `start` is on the next day.
  `start` and `end` are `null` for a shift without times. `color` can be `null`.
- Events are listed on every day they touch. `start` is `null` if the event began earlier,
  `end` is `null` if it continues on the next day; both `null` means all day.
- `weekday` is 1 (Monday) to 7. Times are local times of Home Assistant.
- `updated_at` is the last transfer from the app, `null` before the first one.
- To stay within 8 KB, long texts end with `…`, and `more_persons`, `more_events` (per day) and
  `more_shifts` (per person and day) count what was left out. They are missing if nothing was.

| Status | Code | What the display should do |
|---|---|---|
| 400 | `invalid`, `invalid_days` | Fix the request |
| 401 | `unauthorized` | Access was revoked: pair again |
| 403 | `local_only` | Pair in the home network |
| 404 | (no JSON) | Home Assistant is still starting, or the integration is older than 1.5.0: try again later, keep the token |
| 429 | `too_many` | Ten pairings are open: try again later |
| 503 | `not_ready` | Try again later, keep the token |

## Development

```bash
pip install pytest-homeassistant-custom-component   # needs Python 3.14
pip install habluetooth -c "$(python -c 'import pathlib, homeassistant; print(pathlib.Path(homeassistant.__file__).parent / "package_constraints.txt")')"
pytest
```

`tests/payload.json` is an original message of the app with made-up people. The
app identifies the integration by its domain `firlus_schichtplan` and by the
answers of the webhook, so both must stay as they are.

To release, raise `version` in `manifest.json` in a pull request, merge it and run
**Actions → Release → Run workflow** on `main`.

## License

MIT, see [`LICENSE`](LICENSE).

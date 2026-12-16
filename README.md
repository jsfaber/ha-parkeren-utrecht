# Parkeren Utrecht for Home Assistant

Balance, remaining time and parking sessions of your account in the [Utrecht parking app](https://parkeerapp.utrecht.nl), and starting and stopping a session for a saved licence plate.

This is a fork of [gerritjandebruin/ha-parkeren-utrecht](https://github.com/gerritjandebruin/ha-parkeren-utrecht).

> **Starting a session spends real balance** (money or permit time), just like the app does. Only licence plates saved as favourites in your account can be started, and a session lasts at most 12 hours. To see what a session would cost without starting it, call the `parkeeractie.start_session` action with `dry_run: true`.

## What you get

One device per account, with:

- **Balance**: the money balance of the account in euros.
- **Time remaining**: the time balance of the permit, in hours. The attribute `raw` shows it as `HH:MM:00`.
- **Parking problem**: on when there is no balance or no time left. The attribute `reason` says which (`geen_geld`, `geen_tijd` or `geen`).
- **Parking sessions**: the number of running and planned sessions. The attribute `sessions` lists them with plate, name, start, end and whether they are running.
- **Favourite**: choose one of the licence plates saved in the account.
- **Parking duration**: minutes, 15 to 720.
- **Start parking**: starts a session for the chosen favourite, from now for the chosen duration.
- **Stop parking**: stops the sessions of the chosen favourite.

The favourite and duration are not remembered across restarts; after a restart they are the first favourite and 60 minutes.

The integration logs in once and checks the account every 6 minutes. The website ends a login after 7 minutes unless it is extended in its last 2 minutes, so each check also keeps the login alive. When the password is rejected, Home Assistant stops trying and asks you for the new password (**Settings → Devices & services**).

## Actions

`parkeeractie.start_session` starts a session for a favourite.

| Field | |
| --- | --- |
| `favorite` | Name or licence plate of a saved favourite (required). Spaces, dashes and case in the plate do not matter. |
| `duration` | Minutes from now, 1 to 720. Default 60. |
| `dry_run` | `true` only asks the site what it would cost; nothing is started. Default `false`. |
| `config_entry_id` | Only needed with more than one account. |

With a response variable it returns `plate`, `name`, `start`, `end`, `duration_minutes`, `cost`, `saldo`, `message` (a remark of the site, such as an adjusted end time) and `started`.

```yaml
action: parkeeractie.start_session
data:
  favorite: Oma
  duration: 120
  dry_run: true
response_variable: quote
```

`parkeeractie.stop_session` stops the sessions of `favorite`, or every session when `favorite` is left out. It returns `stopped`, the list of stopped plates.

When the site refuses (not enough balance, outside paid hours, an overlapping session, ...), the action fails with the site's own message.

## Voice (Assist)

The integration handles two intents: `ParkeeractieStartSession` and `ParkeeractieStopSession`. Home Assistant only reads the sentences for them from your own config directory, so copy them once:

1. Copy `custom_sentences/nl/parkeeractie.yaml` from this repository to `<config>/custom_sentences/nl/parkeeractie.yaml` (and/or the `en` file to `<config>/custom_sentences/en/`).
2. Restart Home Assistant.

Then you can say, for example, "meld Oma aan", "meld Oma aan voor 2 uur", "meld Oma aan voor 90 minuten", "meld Oma af" or "stop parkeren". Without a duration a session lasts 60 minutes. Assist answers with the favourite, the end time and the cost. Edit the files to add your own sentences.

## Installation

In Home Assistant: **HACS → Custom repositories**, add `https://github.com/jsfaber/ha-parkeren-utrecht` as an integration and install. Restart, then add the integration under **Settings → Devices & services → Add integration → Parkeren Utrecht** and log in with the email address and password of the parking app.

Manually: copy `custom_components/parkeeractie` into your `config/custom_components/` and restart.

## Notes

- The app has no public API; the integration uses the website the way a browser does. A change on the website can break it.
- When the website asks for a reCAPTCHA, logging in fails until it stops asking.
- This integration is not affiliated with the municipality of Utrecht.

## License

MIT

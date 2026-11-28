# Domoticz F1 Race Info Plugin

A [Domoticz](https://www.domoticz.com/) plugin that displays the upcoming Formula 1 race weekend schedule as a text device.

## Description

This plugin fetches the F1 calendar from the [motorsportcalendars.com](https://files-f1.motorsportcalendars.com) ICS feed (English or Dutch) and shows the sessions of the next race weekend in a Domoticz Text device, plus the next session in a second Text device. The weekend device is renamed automatically to the Grand Prix of the upcoming race weekend, so a name you give it yourself is overwritten.

Sessions are shown with their local date and time (in the time zone of your Domoticz location, including summer time), for example:

```
Thu 22 May 17:30 : Practice 1
Fri 23 May 17:00 : Practice 2
Sat 24 May 17:00 : Practice 3
Sat 24 May 20:00 : Qualifying
Sun 25 May 15:00 : Grand Prix
```

## Installation

1. Copy or clone this repository into the Domoticz plugins folder:
   ```
   cd domoticz/plugins
   git clone https://github.com/MadPatrick/domoticz_F1
   ```
2. Restart Domoticz.
3. Go to **Setup → Hardware** and add a new hardware item of type **F1 Race Info**.
4. Configure the settings (see below) and click **Add**.

## Settings

| Parameter | Description | Default |
|-----------|-------------|---------|
| **Language** | Language of the session names, day and month names (`English` or `Nederlands`). | English |
| **Fixed UTC offset in hours** | Fixed UTC offset (e.g. `1` for CET, `5.5` for India). Used when *Time zone* is set to a fixed offset, and as fallback while the time zone of the Domoticz location is not known. It does not follow summer time. | `1` |
| **Time zone** | *Domoticz location*: the time zone is looked up (Open-Meteo) from the latitude/longitude in Domoticz Setup → Settings and follows summer time. *Fixed UTC offset*: use the offset above. | Domoticz location |
| **Poll interval minutes** | How often (in minutes) the plugin fetches the calendar to check for updates. | `60` |
| **Show sessions** | Filter which sessions are displayed in the device. See options below. | Training / Sprint / Race |
| **Next-event visibility (days)** | The *Next Event* device only shows a session that starts within this many days. | `3` |
| **No-event text** | Text shown when there is no (visible) session. Empty = an empty value. | empty |
| **Debug** | Enable or disable debug logging in the Domoticz log. | False |

### Show sessions options

| Option | Description |
|--------|-------------|
| **Training / Sprint / Race** | Show all sessions: practice, qualifying, sprint, and race. |
| **Sprint / Race** | Show only qualifying, sprint, and race sessions (hides practice: `FP1-3` / `Vrije Training 1-3`). |
| **Race** | Show only the Grand Prix race session. |

## Device

The plugin creates two Domoticz devices:

| Unit | Device name | Type | Description |
|------|-------------|------|-------------|
| 1 | *Grand Prix* (e.g. `Monaco Grand Prix`, initially `F1 Weekend`) | Text | Lists the sessions of the upcoming race weekend with their local date and time, one per line. The device name follows the Grand Prix. |
| 2 | `Next Event` | Text | The Grand Prix and the next session that has not ended yet, e.g. `Qatar Grand Prix<br>Sun 29 Nov 17:00 : Grand Prix`. |

If fetching the calendar fails, the plugin tries again after 5 minutes.

## Requirements

- Domoticz with Python plugin support enabled.
- Internet access to reach `files-f1.motorsportcalendars.com` (and `api.open-meteo.com` for the time zone lookup).
- Python 3.9 or newer (uses `zoneinfo`).

## Author

[MadPatrick](https://github.com/MadPatrick)

## Tests

The tests run without Domoticz (they use a small fake Domoticz module and a sample calendar):

```
python3 -m unittest discover tests
```

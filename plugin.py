# -*- coding: utf-8 -*-
"""
<plugin key="F1Info" name="F1 Race Info" author="MadPatrick" version="0.3.3"
        wikilink="https://github.com/MadPatrick/domoticz_F1#readme"
        externallink="https://github.com/MadPatrick/Domoticz_F1">
    <description>
        <h2>F1 Race Info</h2>
        <p><strong>Version:</strong> 0.3.3</p>
        <p>Retrieves upcoming Formula 1 race weekends from the Motorsport Calendars ICS feed.</p>
        <h3>Features</h3>
        <ul>
            <li>Displays the complete next race weekend schedule.</li>
            <li>Provides a separate next-event device with a configurable visibility window.</li>
            <li>Filters practice, sprint and race sessions.</li>
            <li>Automatically includes the Grand Prix location in the device name.</li>
        </ul>
        <h3>Configuration</h3>
        <p>Select the display language, time zone, session filter and polling interval. The default time zone is the one of the Domoticz location, which follows summer time; the UTC offset is then only the fallback.</p>
    </description>
    <params>
        <param field="Language" label="Language" width="150px">
            <options>
                <option label="English" value="en" default="true"/>
                <option label="Nederlands" value="nl"/>
            </options>
        </param>
        <param field="Mode1" label="Fixed UTC offset in hours" width="75px" required="false" default="1"/>
        <param field="Mode2" label="Poll interval minutes" width="50px" required="true" default="60"/>
        <param field="Mode3" label="Show sessions" width="200px">
            <options>
                <option label="Training / Sprint / Race" value="all" default="true"/>
                <option label="Sprint / Race" value="sprint_race"/>
                <option label="Race" value="race"/>
            </options>
        </param>
        <param field="Mode4" label="Next-event visibility (days)" width="75px" required="true" default="3"/>
        <param field="Mode5" label="No-event text (blank = empty value)" width="200px" required="false" default=""/>
        <param field="Mode6" label="Time zone" width="250px">
            <options>
                <option label="Domoticz location (follows summer time)" value="domoticz" default="true"/>
                <option label="Fixed UTC offset (no summer time)" value="offset"/>
            </options>
        </param>
        <param field="EnableDebug" type="boolean" label="Debug" default="false"/>
    </params>
</plugin>
"""

import Domoticz
import datetime
import re
import time
import json
import urllib.request
import threading
import queue
from zoneinfo import ZoneInfo

ICS_URL_EN = "https://files-f1.motorsportcalendars.com/f1-calendar_p1_p2_p3_qualifying_sprint_gp.ics"
ICS_URL_NL = "https://files-f1.motorsportcalendars.com/nl/f1-calendar_p1_p2_p3_qualifying_sprint_gp.ics"
UNIT_WEEKEND = 1
UNIT_NEXT_EVENT = 2
SESSION_SEP = " - "
WINDOW_HOURS = 4
WEEKEND_DAYS = 4
FETCH_TIMEOUT = 5
FETCH_RETRY_HEARTBEATS = 5   # retry a failed calendar fetch after 5 minutes
TZ_LOOKUP_RETRY_HEARTBEATS = 10
TZ_LOOKUP_RETRY_MAX_HEARTBEATS = 360
SESSION_FILTERS = ("all", "sprint_race", "race")
# Practice sessions: "Vrije Training 1" in the NL feed, "FP1" in the EN feed.
TRAINING_RE = re.compile(r"training|practice|\bfp\d\b")

DAYS_EN = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MONTHS_EN = [
    "", "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"
]

DAYS_NL = ["Ma", "Di", "Wo", "Do", "Vr", "Za", "Zo"]
MONTHS_NL = [
    "", "Jan", "Feb", "Mar", "Apr", "Mei", "Jun",
    "Jul", "Aug", "Sep", "Okt", "Nov", "Dec"
]


class BasePlugin:
    def __init__(self):
        self.ics_url = ICS_URL_EN
        self.language = "en"
        self.offset = 1
        self.tzMode = "domoticz"
        self.tz = None
        self.tzLookupInProgress = False
        self.tzRetryHeartbeats = TZ_LOOKUP_RETRY_HEARTBEATS
        self.tzNextRetry = TZ_LOOKUP_RETRY_HEARTBEATS
        self.tzErrorLogged = False
        self.days = DAYS_EN
        self.months = MONTHS_EN
        self.pollInterval = 60
        self.sessionFilter = "all"
        self.nextEventDays = 3
        self.noEventText = ""
        self.heartbeatCount = 0
        self.lastText = None
        self.lastLocation = None
        self.lastNextEvent = None
        self.cachedEvents = []
        self.parsedEvents = []
        self.nextFetchHeartbeat = 0
        self.imageID = 0

        # ICS fetches run on a background thread so a slow/unreachable feed
        # never blocks Domoticz's single callback thread (onStart/onHeartbeat).
        # The worker thread only does the network I/O and hands the raw text
        # (or an error) back through this queue; parsing and all Devices[...]
        # updates happen in onHeartbeat, on the main thread, where that's safe.
        self._fetch_lock = threading.Lock()
        self._fetch_in_progress = False
        self._result_queue = queue.Queue()

        # Signals background workers to stop, and tracks the active fetch
        # thread so onStop() can join it instead of leaving it running past
        # plugin shutdown.
        self._stop_event = threading.Event()
        self._fetch_thread = None
        self._tz_thread = None

    def _load_device_icon(self):
        # icon_name must start with this plugin's key ("F1Info") - Domoticz
        # only loads a plugin's pre-existing custom icons into Images at
        # startup when the icon's Base (in icons.txt) satisfies
        # Base LIKE '<PluginKey>%'. The short "f1logo" Base used before
        # didn't satisfy that, so Images never contained it on restart and
        # it was silently recreated (and re-logged as "created") every
        # single time instead of found.
        icon_name = "F1Info"
        existing_image = next(
            (image for name, image in Images.items()
             if str(name).casefold() == icon_name.casefold()),
            None,
        )
        if existing_image is not None:
            self.imageID = existing_image.ID
            Domoticz.Log(f"Icons found in database (ImageID={self.imageID}).")
            return

        try:
            Domoticz.Image("f1logo.zip").Create()
        except Exception as e:
            Domoticz.Error(f"Unable to load icon pack 'f1logo.zip': {e}")
            return
        created_image = next(
            (image for name, image in Images.items()
             if str(name).casefold() == icon_name.casefold()),
            None,
        )
        if created_image is not None:
            self.imageID = created_image.ID
            Domoticz.Log("Icons created and loaded.")
        else:
            Domoticz.Error("Unable to load icon pack 'f1logo.zip'")

    def _apply_device_icon(self):
        if not self.imageID:
            return
        for unit in (UNIT_WEEKEND, UNIT_NEXT_EVENT):
            if unit in Devices and Devices[unit].Image != self.imageID:
                device = Devices[unit]
                device.Update(nValue=device.nValue, sValue=device.sValue, Image=self.imageID)

    def _read_int_parameter(self, field, default, minimum=None, maximum=None):
        raw = Parameters.get(field, "")
        if raw is None or str(raw).strip() == "":
            return default
        try:
            value = int(raw)
            if minimum is not None and value < minimum:
                raise ValueError
            if maximum is not None and value > maximum:
                raise ValueError
            return value
        except (TypeError, ValueError):
            Domoticz.Error(
                f"Invalid {field} value '{raw}'. Using default {default}."
            )
            return default

    def _read_offset_parameter(self, field, default):
        """UTC offset in hours; half hours such as 5.5 or 5,5 are allowed."""
        raw = Parameters.get(field, "")
        if raw is None or str(raw).strip() == "":
            return default
        try:
            value = float(str(raw).strip().replace(",", "."))
            if not -14 <= value <= 14:
                raise ValueError
            return int(value) if value.is_integer() else value
        except ValueError:
            Domoticz.Error(f"Invalid {field} value '{raw}'. Using default {default}.")
            return default

    def onStart(self):
        self._stop_event.clear()

        if str(Parameters.get("EnableDebug", "false")).strip().lower() == "true":
            Domoticz.Debugging(1)

        language = str(Parameters.get("Language", "en") or "en").strip().lower()
        if language not in ("en", "nl"):
            Domoticz.Error(
                f"Invalid Language value '{language}'. Using English."
            )
            language = "en"
        self.language = language
        self.ics_url = ICS_URL_NL if language == "nl" else ICS_URL_EN
        self.days = DAYS_NL if language == "nl" else DAYS_EN
        self.months = MONTHS_NL if language == "nl" else MONTHS_EN

        self.offset = self._read_offset_parameter("Mode1", 1)
        # An empty Mode6 (hardware added before this option existed) means
        # the Domoticz location, so those installs start following summer time.
        tz_mode = str(Parameters.get("Mode6", "") or "").strip().lower()
        self.tzMode = "offset" if tz_mode == "offset" else "domoticz"
        self.tz = None
        self.tzRetryHeartbeats = TZ_LOOKUP_RETRY_HEARTBEATS
        self.tzNextRetry = self.heartbeatCount + TZ_LOOKUP_RETRY_HEARTBEATS
        self.tzErrorLogged = False
        self.pollInterval = self._read_int_parameter("Mode2", 60, 1)
        session_filter = str(Parameters.get("Mode3", "all") or "all").strip()
        if session_filter not in SESSION_FILTERS:
            Domoticz.Error(
                f"Invalid Mode3 value '{session_filter}'. Showing all sessions."
            )
            session_filter = "all"
        self.sessionFilter = session_filter
        self.nextEventDays = self._read_int_parameter("Mode4", 3, 0)

        # An empty Mode5 now means a truly empty Domoticz text value (sValue="").
        # A manually configured no-event message is still supported.
        no_event_text = Parameters.get("Mode5", "")
        if no_event_text is None or str(no_event_text).strip() == "":
            self.noEventText = ""
        else:
            self.noEventText = str(no_event_text)

        self._load_device_icon()

        if UNIT_WEEKEND not in Devices:
            Domoticz.Device(Name="F1 Weekend", Unit=UNIT_WEEKEND, TypeName="Text",
                            Image=self.imageID, Used=1).Create()
            Domoticz.Log("Device F1 Weekend created.")

        if UNIT_NEXT_EVENT not in Devices:
            Domoticz.Device(Name="Next Event", Unit=UNIT_NEXT_EVENT, TypeName="Text",
                            Image=self.imageID, Used=1).Create()
            Domoticz.Log("Device Next Event created.")

        self._apply_device_icon()

        Domoticz.Heartbeat(60)
        Domoticz.Log("F1 Info plugin started.")

        Domoticz.Log(
            "F1 Info: time zone mode '" + self.tzMode + "', fixed UTC offset "
            + str(self.offset) + ", Domoticz location setting '"
            + str(Settings.get("Location", "")) + "'"
        )
        self._lookupTimeZone()
        self._fetchCalendar()

    def onHeartbeat(self):
        self.heartbeatCount += 1

        self._drainFetchResults()

        if (self.tzMode == "domoticz" and self.tz is None
                and self.heartbeatCount >= self.tzNextRetry):
            self._lookupTimeZone()

        if self.cachedEvents:
            # Both devices move on by the clock, not only after a fetch.
            self._updateWeekendDevice()
            self._updateNextEventDevice()

        if self.heartbeatCount < self.nextFetchHeartbeat:
            return

        Domoticz.Debug("Heartbeat: fetching ICS calendar.")
        self._fetchCalendar()

    def _domoticzLocation(self):
        """Latitude/longitude from the Domoticz settings ("lat;lon"), or None."""
        raw = str(Settings.get("Location", "") or "")
        parts = [p.strip().replace(",", ".") for p in re.split(r"[;\s]+", raw) if p.strip()]
        if len(parts) != 2:
            return None
        try:
            lat, lon = float(parts[0]), float(parts[1])
        except ValueError:
            return None
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return None
        return lat, lon

    def _lookupTimeZone(self):
        """Start a background lookup of the IANA time zone of the Domoticz
        location. Until it succeeds (or when it cannot) the fixed UTC offset
        is used."""
        if self.tzMode != "domoticz" or self._stop_event.is_set():
            return
        location = self._domoticzLocation()
        if location is None:
            Domoticz.Error(
                "F1 Info: no valid Domoticz location found in the settings ('"
                + str(Settings.get("Location", "")) + "'); using UTC offset "
                + str(self.offset)
            )
            self.tzMode = "offset"
            return
        with self._fetch_lock:
            if self.tzLookupInProgress:
                return
            self.tzLookupInProgress = True
        log = Domoticz.Debug if self.tzErrorLogged else Domoticz.Log
        log("F1 Info: looking up the time zone for %.1f, %.1f" % location)
        self._tz_thread = threading.Thread(
            target=self._timeZoneWorker,
            args=location,
            name="F1-TimeZone-Lookup",
            daemon=True
        )
        self._tz_thread.start()

    def _timeZoneWorker(self, lat, lon):
        """Runs on a background thread; hands the result back via the queue."""
        try:
            url = ("https://api.open-meteo.com/v1/forecast?latitude=%.1f&longitude=%.1f"
                   "&current=temperature_2m&timezone=auto" % (lat, lon))
            req = urllib.request.Request(
                url, headers={"User-Agent": "Mozilla/5.0 compatible Domoticz F1 plugin"}
            )
            with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
                name = json.loads(resp.read().decode("utf-8", errors="replace")).get("timezone")
            ZoneInfo(name)
            self._result_queue.put(("tz", name))
        except Exception as e:
            self._result_queue.put(("tzerror", str(e)))
        finally:
            with self._fetch_lock:
                self.tzLookupInProgress = False

    def _describeCurrentOffset(self):
        """Current UTC offset of the chosen time zone, e.g. 'currently UTC+1,
        winter time' or 'currently UTC+2, summer time'."""
        now = datetime.datetime.now(self.tz)
        minutes = int(now.utcoffset().total_seconds() // 60)
        sign = "+" if minutes >= 0 else "-"
        hours, rest = divmod(abs(minutes), 60)
        text = "currently UTC" + sign + str(hours) + (":%02d" % rest if rest else "")
        # Only mention summer/winter time for zones that actually switch.
        jan = datetime.datetime(now.year, 1, 1, tzinfo=self.tz).utcoffset()
        jul = datetime.datetime(now.year, 7, 1, tzinfo=self.tz).utcoffset()
        if jan != jul:
            text += ", summer time" if now.dst() else ", winter time"
        return text

    def _utcToLocal(self, dt_utc):
        """Naive UTC datetime -> naive local datetime in the chosen time zone."""
        if self.tz is not None:
            return dt_utc.replace(tzinfo=datetime.timezone.utc) \
                         .astimezone(self.tz).replace(tzinfo=None)
        return dt_utc + datetime.timedelta(hours=self.offset)

    def _fetchCalendar(self):
        """Trigger a background fetch of the ICS feed. Runs on the main/callback
        thread; only starts a worker thread and returns immediately, it never
        blocks on network I/O itself."""
        if self._stop_event.is_set():
            Domoticz.Debug("Shutdown in progress, skipping ICS fetch trigger.")
            return

        with self._fetch_lock:
            if self._fetch_in_progress:
                Domoticz.Debug("ICS fetch already in progress, skipping this trigger.")
                return
            self._fetch_in_progress = True
        self.nextFetchHeartbeat = self.heartbeatCount + self.pollInterval

        Domoticz.Debug("GET " + self.ics_url)
        self._fetch_thread = threading.Thread(
            target=self._fetchCalendarWorker,
            args=(self.ics_url,),
            name="F1-Calendar-Fetch",
            daemon=True
        )
        self._fetch_thread.start()

    def _fetchCalendarWorker(self, url):
        """Runs on a background thread. Does ONLY the blocking network call and
        hands the outcome back via self._result_queue - it must never call the
        Domoticz API (Devices, Update, logging); that happens in onHeartbeat."""
        if self._stop_event.is_set():
            with self._fetch_lock:
                self._fetch_in_progress = False
            return

        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0 compatible Domoticz F1 plugin"
                }
            )
            with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
                ics_text = resp.read().decode("utf-8", errors="replace")
            self._result_queue.put(("ok", ics_text))
        except Exception as e:
            self._result_queue.put(("error", str(e)))
        finally:
            with self._fetch_lock:
                self._fetch_in_progress = False

    def _drainFetchResults(self):
        """Consume any ICS fetch results left by the background worker since the
        last heartbeat. Called every onHeartbeat tick; a no-op when nothing is
        pending."""
        while True:
            try:
                status, payload = self._result_queue.get_nowait()
            except queue.Empty:
                return

            if status == "tz":
                self.tz = ZoneInfo(payload)
                Domoticz.Log(
                    "F1 Info: using time zone " + payload + " ("
                    + self._describeCurrentOffset() + ")"
                )
                if self.cachedEvents:
                    # Local times change with the time zone: parse again.
                    self._applyEvents(self.cachedEvents)
                continue

            if status == "tzerror":
                # Retry with a growing interval (10, 20, 40 ... max 360 min) and
                # only log the first failure as an error, so an internet outage
                # does not fill the log.
                message = ("F1 Info: time zone lookup failed (" + payload
                           + "); using UTC offset " + str(self.offset)
                           + " for now, retrying in "
                           + str(self.tzRetryHeartbeats) + " min")
                if self.tzErrorLogged:
                    Domoticz.Debug(message)
                else:
                    Domoticz.Error(message)
                    self.tzErrorLogged = True
                self.tzNextRetry = self.heartbeatCount + self.tzRetryHeartbeats
                self.tzRetryHeartbeats = min(self.tzRetryHeartbeats * 2,
                                             TZ_LOOKUP_RETRY_MAX_HEARTBEATS)
                continue

            if status == "error":
                retry = min(FETCH_RETRY_HEARTBEATS, self.pollInterval)
                Domoticz.Error("Failed to fetch ICS: " + payload
                               + "; retrying in " + str(retry) + " min")
                self.nextFetchHeartbeat = self.heartbeatCount + retry
                continue

            self._processICSText(payload)

    def _processICSText(self, ics_text):
        try:
            events = self._parseICS(ics_text)
        except Exception as e:
            Domoticz.Error("Error parsing ICS: " + str(e))
            return
        self._applyEvents(events)

    def _applyEvents(self, events):
        self.cachedEvents = events
        try:
            self.parsedEvents = self._parseEvents(events)
        except Exception as e:
            Domoticz.Error("Error processing ICS events: " + str(e))
            return
        self._updateWeekendDevice()
        self._updateNextEventDevice()

    def _deviceExists(self, unit):
        """False when the user deleted the device. Only a debug line, so a
        missing device does not log an error every minute."""
        if unit in Devices:
            return True
        Domoticz.Debug("Device unit " + str(unit) + " not found, skipping update.")
        return False

    def _updateWeekendDevice(self):
        if not self._deviceExists(UNIT_WEEKEND):
            return
        try:
            text, location = self._buildWeekendText(self.parsedEvents)

            # If text is empty, use Mode5. When Mode5 is blank this remains "".
            display_text = text if text else self.noEventText
            device_name = location if location else "F1 Weekend"

            # Check always whether text changed, including transitions to an empty value.
            if display_text != self.lastText or location != self.lastLocation:
                Devices[UNIT_WEEKEND].Update(
                    nValue=0,
                    sValue=display_text,
                    Name=device_name
                )

                self.lastText = display_text
                self.lastLocation = location

                Domoticz.Log("Weekend device updated (" + device_name + ")")

        except Exception as e:
            Domoticz.Error("Error updating F1 Weekend device: " + str(e))

    def _updateNextEventDevice(self):
        if not self._deviceExists(UNIT_NEXT_EVENT):
            return
        try:
            next_event = self._buildNextEventText(self.parsedEvents)

            if next_event != self.lastNextEvent:
                Devices[UNIT_NEXT_EVENT].Update(
                    nValue=0,
                    sValue=next_event
                )
                self.lastNextEvent = next_event
                Domoticz.Log("Next Event device updated")

        except Exception as e:
            Domoticz.Error("Error updating Next Event device: " + str(e))

    def _parseICS(self, ics_text):
        lines = ics_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")

        unfolded = []
        for line in lines:
            if line and line[0] in (" ", "\t") and unfolded:
                unfolded[-1] += line[1:]
            else:
                unfolded.append(line)

        events = []
        in_event = False
        ev = {}

        for line in unfolded:
            if line == "BEGIN:VEVENT":
                in_event = True
                ev = {}

            elif line == "END:VEVENT":
                if in_event and "SUMMARY" in ev and "DTSTART" in ev:
                    events.append(ev)
                in_event = False

            elif in_event:
                if line.upper().startswith(("SUMMARY:", "SUMMARY;")):
                    # SUMMARY may carry parameters (SUMMARY;LANGUAGE=nl:...).
                    colon = line.find(":")
                    if colon != -1:
                        ev["SUMMARY"] = self._unescapeText(line[colon + 1:])

                elif line.upper().startswith(("DTSTART", "DTEND")):
                    key = "DTSTART" if line.upper().startswith("DTSTART") else "DTEND"
                    parsed = self._parseDtProperty(line)
                    if parsed is not None:
                        ev[key], ev[key + "_TZID"] = parsed

        return events

    @staticmethod
    def _unescapeText(value):
        """Undo the ICS text escapes for backslash, semicolon, comma and newline."""
        return re.sub(r"\\([\\;,nN])",
                      lambda m: "\n" if m.group(1) in "nN" else m.group(1), value)

    @staticmethod
    def _parseDtProperty(line):
        """'DTSTART;TZID=Europe/Amsterdam:20260306T013000' -> (value, tzid).
        tzid is "UTC" for values ending in Z and "LOCAL" when no TZID is given."""
        colon = line.find(":")
        if colon == -1:
            return None
        # Keep the TZID's own case: zoneinfo names such as
        # "Europe/Amsterdam" are case-sensitive.
        prop = line[:colon]
        value = line[colon + 1:]
        if value.endswith("Z"):
            return value, "UTC"
        tzid = next(
            (p[5:] for p in prop.split(";") if p.upper().startswith("TZID=")),
            "LOCAL"
        )
        return value, tzid

    def _parseDT(self, dt_str, tzid):
        dt_str = dt_str.rstrip("Z")

        if "T" in dt_str:
            dt = datetime.datetime.strptime(dt_str, "%Y%m%dT%H%M%S")
        else:
            dt = datetime.datetime.strptime(dt_str, "%Y%m%d")

        if tzid == "UTC":
            dt = self._utcToLocal(dt)
        elif tzid == "LOCAL":
            # Floating time without TZID: already the wall-clock time.
            pass
        else:
            # TZID-tagged value: convert the wall-clock time to
            # UTC using the named IANA zone, then apply the same offset used
            # for the "now" comparisons so both bases line up.
            try:
                dt_utc = dt.replace(tzinfo=ZoneInfo(tzid)) \
                           .astimezone(datetime.timezone.utc) \
                           .replace(tzinfo=None)
                dt = self._utcToLocal(dt_utc)
            except Exception:
                # Unknown/non-IANA TZID: keep the wall-clock value but make
                # it visible.
                Domoticz.Debug(
                    "_parseDT: unrecognized TZID '" + str(tzid) +
                    "', using wall-clock value without timezone conversion"
                )

        return dt

    def _parseSummary(self, summary):
        m = re.match(r'^F1:\s*(.+?)\s*\((.+)\)\s*$', summary)
        if m:
            return m.group(1).strip(), m.group(2).strip()

        if SESSION_SEP in summary:
            left, session = summary.rsplit(SESSION_SEP, 1)
            location = re.sub(r'^Formula\s+1\s+', '', left.strip())
            location = re.sub(r'\s+\d{4}$', '', location.strip())
            return session.strip(), location.strip()

        return summary.strip(), ""

    def _sessionPassesFilter(self, session_lower):
        # sessionFilter is validated in onStart: "all", "sprint_race" or "race".
        if self.sessionFilter == "all":
            return True
        if self.sessionFilter == "sprint_race":
            return not TRAINING_RE.search(session_lower)
        return "grand prix" in session_lower

    def _parseEvents(self, events):
        """Raw ICS events -> sorted (start, end, session, location) in local
        time. Done once per fetch (or time zone change), not every minute."""
        parsed = []
        for ev in events:
            dt_start = self._parseDT(ev["DTSTART"], ev["DTSTART_TZID"])
            session, location = self._parseSummary(ev["SUMMARY"])
            # Use the end time when available; without DTEND assume 2 hours.
            if "DTEND" in ev:
                dt_end = self._parseDT(ev["DTEND"], ev["DTEND_TZID"])
            else:
                dt_end = dt_start + datetime.timedelta(hours=2)
            parsed.append((dt_start, dt_end, session, location))
        parsed.sort(key=lambda x: x[0])
        return parsed

    @staticmethod
    def _utcNow():
        """Naive UTC now (datetime.utcnow() is deprecated since Python 3.12)."""
        return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)

    def _buildWeekendText(self, events):
        now = self._utcToLocal(self._utcNow())
        parsed = [(dt, session, location) for dt, _, session, location in events]

        future_idx = None
        for i, item in enumerate(parsed):
            dt = item[0]
            if dt >= now - datetime.timedelta(hours=WINDOW_HOURS):
                future_idx = i
                break

        if future_idx is None:
            return "", ""

        anchor_dt, _, race_location = parsed[future_idx]

        # Same location AND within a few days of the next session, so a feed
        # holding two seasons (or a circuit used twice a year) does not merge
        # two weekends into one.
        weekend_window = datetime.timedelta(days=WEEKEND_DAYS)
        weekend_events = [
            (dt, session)
            for dt, session, loc in parsed
            if loc == race_location and abs(dt - anchor_dt) <= weekend_window
        ]

        if not weekend_events:
            return "", ""

        filtered_events = [
            (dt, session)
            for dt, session in weekend_events
            if self._sessionPassesFilter(session.lower())
        ]

        if not filtered_events:
            return "", ""

        lines = [self._formatSessionLine(dt, session) for dt, session in filtered_events]

        return "\n".join(lines), race_location

    def _formatSessionLine(self, dt, session):
        """'Sun 29 Nov 17:00 : Grand Prix' in the configured language."""
        return (self.days[dt.weekday()] + " " + str(dt.day) + " "
                + self.months[dt.month] + " " + dt.strftime("%H:%M")
                + " : " + session)

    def _buildNextEventText(self, events):
        now = self._utcToLocal(self._utcNow())
        cutoff = now + datetime.timedelta(days=self.nextEventDays)

        for dt_start, dt_end, session, location in events:
            # The session is over once its end time has passed.
            if now >= dt_end:
                continue
            if not self._sessionPassesFilter(session.lower()):
                continue
            if dt_start > cutoff:
                return self.noEventText

            date_line = self._formatSessionLine(dt_start, session)
            if location:
                return location + "<br>" + date_line
            return date_line

        return self.noEventText

    def onStop(self):
        start = time.time()

        self._stop_event.set()

        for thread in (self._fetch_thread, self._tz_thread):
            if thread is not None and thread.is_alive():
                Domoticz.Debug("F1 Info: waiting for " + thread.name + ".")
                thread.join(timeout=FETCH_TIMEOUT + 1)

        self._fetch_thread = None
        self._tz_thread = None

        Domoticz.Log(f"F1 Info plugin stopped ({time.time() - start:.2f}s).")


_plugin = BasePlugin()


def onStart():
    _plugin.onStart()


def onStop():
    _plugin.onStop()


def onHeartbeat():
    _plugin.onHeartbeat()

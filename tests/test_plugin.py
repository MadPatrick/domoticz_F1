"""Tests for plugin.py with a fake Domoticz API and a sample ICS feed.

Run from the repository root:  python3 -m unittest discover tests
"""
import builtins
import datetime
import importlib
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import fake_domoticz  # noqa: E402

fake_domoticz.install({})
import plugin  # noqa: E402


def make_params(language="en", session_filter="all", tz_mode="offset"):
    return {"Language": language, "Mode1": "1", "Mode2": "60",
            "Mode3": session_filter, "Mode4": "3", "Mode5": "", "Mode6": tz_mode}


def utc_stamp(days, hour):
    day = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=days)
    return day.strftime("%Y%m%dT") + "%02d0000Z" % hour


def vevent(uid, summary, start, end):
    # Same layout as files-f1.motorsportcalendars.com: CRLF, UTC times.
    return ("BEGIN:VEVENT\r\nUID:http://2026.f1calendar.com/#" + uid + "\r\n"
            "SUMMARY:F1: " + summary + "\r\nDTSTART:" + start + "\r\n"
            "DTEND:" + end + "\r\nEND:VEVENT\r\n")


def sample_feed(practice, qualifying, location):
    """One weekend starting tomorrow, plus the same Grand Prix a year later."""
    out = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\n"
    for year, offset in (("2026", 0), ("2027", 364)):
        out += vevent("GP21_" + year + "_fp1", practice + " (" + location + ")",
                      utc_stamp(offset + 1, 10), utc_stamp(offset + 1, 11))
        out += vevent("GP21_" + year + "_qualifying", qualifying + " (" + location + ")",
                      utc_stamp(offset + 2, 14), utc_stamp(offset + 2, 15))
        out += vevent("GP21_" + year + "_gp", "Grand Prix (" + location + ")",
                      utc_stamp(offset + 3, 13), utc_stamp(offset + 3, 15))
    return out + "END:VCALENDAR\r\n"


EN_FEED = sample_feed("FP1", "Qualifying", "Qatar Grand Prix")
NL_FEED = sample_feed("Vrije Training 1", "Kwalificatie", "Grand Prix van Qatar")


class PluginTestCase(unittest.TestCase):
    def setUp(self):
        # No network in the tests: onStart would start a real ICS fetch and
        # time zone lookup, whose results could land in a test's heartbeat.
        for name in ("_fetchCalendarWorker", "_timeZoneWorker"):
            patcher = mock.patch.object(plugin.BasePlugin, name, self._no_network)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(plugin.urllib.request, "urlopen",
                                    side_effect=AssertionError("network used in a test"))
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def _no_network(self, *args):
        with self._fetch_lock:
            self._fetch_in_progress = False
            self.tzLookupInProgress = False

    def start(self, **kwargs):
        fake_domoticz.install(make_params(**kwargs))
        self.plugin = plugin.BasePlugin()
        self.plugin.onStart()
        self.addCleanup(self.plugin.onStop)
        return self.plugin

    def weekend_lines(self):
        return builtins.Devices[plugin.UNIT_WEEKEND].sValue.split("\n")


class SessionFilterTest(PluginTestCase):
    def test_all_shows_every_session(self):
        self.start(language="en", session_filter="all")._processICSText(EN_FEED)
        lines = self.weekend_lines()
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[0].endswith(": FP1"))

    def test_sprint_race_hides_practice_in_english(self):
        self.start(language="en", session_filter="sprint_race")._processICSText(EN_FEED)
        sessions = [line.split(" : ")[1] for line in self.weekend_lines()]
        self.assertEqual(sessions, ["Qualifying", "Grand Prix"])

    def test_sprint_race_hides_practice_in_dutch(self):
        self.start(language="nl", session_filter="sprint_race")._processICSText(NL_FEED)
        sessions = [line.split(" : ")[1] for line in self.weekend_lines()]
        self.assertEqual(sessions, ["Kwalificatie", "Grand Prix"])

    def test_race_shows_only_grand_prix(self):
        self.start(language="en", session_filter="race")._processICSText(EN_FEED)
        self.assertEqual(len(self.weekend_lines()), 1)
        self.assertTrue(self.weekend_lines()[0].endswith(": Grand Prix"))

    def test_invalid_filter_falls_back_to_all(self):
        self.start(session_filter="bogus")._processICSText(EN_FEED)
        self.assertEqual(len(self.weekend_lines()), 3)
        self.assertTrue(any("Invalid Mode3" in e for e in fake_domoticz.errors()))


class WeekendTest(PluginTestCase):
    def test_next_season_is_not_merged(self):
        self.start()._processICSText(EN_FEED)
        self.assertEqual(len(self.weekend_lines()), 3)

    def test_device_named_after_location(self):
        self.start()._processICSText(EN_FEED)
        self.assertEqual(builtins.Devices[plugin.UNIT_WEEKEND].Name, "Qatar Grand Prix")

    def test_dutch_day_names(self):
        self.start(language="nl")._processICSText(NL_FEED)
        self.assertIn(self.weekend_lines()[0][:2], plugin.DAYS_NL)

    def test_next_event_device(self):
        self.start()._processICSText(EN_FEED)
        location, line = builtins.Devices[plugin.UNIT_NEXT_EVENT].sValue.split("<br>")
        self.assertEqual(location, "Qatar Grand Prix")
        self.assertTrue(line.endswith(": FP1"))

    def test_folded_summary_lines_are_unfolded(self):
        feed = EN_FEED.replace("SUMMARY:F1: FP1 (Qatar Grand Prix)",
                               "SUMMARY:F1: FP1 (Qatar Gr\r\n and Prix)")
        self.start()._processICSText(feed)
        self.assertEqual(builtins.Devices[plugin.UNIT_WEEKEND].Name, "Qatar Grand Prix")


class TimeConversionTest(PluginTestCase):
    def test_fixed_offset(self):
        p = self.start(tz_mode="offset")
        dt = p._parseDT("20261129T160000Z", "UTC")
        self.assertEqual(dt, datetime.datetime(2026, 11, 29, 17, 0))

    def test_time_zone_follows_summer_time(self):
        p = self.start()
        p.tz = plugin.ZoneInfo("Europe/Amsterdam")
        self.assertEqual(p._parseDT("20260705T140000Z", "UTC").hour, 16)  # CEST
        self.assertEqual(p._parseDT("20261129T160000Z", "UTC").hour, 17)  # CET

    def test_tzid_wall_clock_is_converted(self):
        p = self.start(tz_mode="offset")
        dt = p._parseDT("20260705T160000", "Europe/Amsterdam")  # 14:00 UTC
        self.assertEqual(dt, datetime.datetime(2026, 7, 5, 15, 0))

    def test_tzid_property(self):
        self.assertEqual(
            plugin.BasePlugin._parseDtProperty("DTSTART;TZID=Europe/Amsterdam:20260705T160000"),
            ("20260705T160000", "Europe/Amsterdam"))
        self.assertEqual(plugin.BasePlugin._parseDtProperty("DTEND:20260705T160000Z"),
                         ("20260705T160000Z", "UTC"))


class TimeZoneRetryTest(PluginTestCase):
    def test_backoff_and_single_error(self):
        p = self.start(tz_mode="domoticz")
        p._lookupTimeZone = lambda: None  # no network in tests
        fake_domoticz.LOG.clear()
        for _ in range(5):
            p._result_queue.put(("tzerror", "offline"))
            p.heartbeatCount += 1
            p._drainFetchResults()
        self.assertEqual(len(fake_domoticz.errors()), 1)
        self.assertEqual(p.tzRetryHeartbeats, 320)
        p._result_queue.put(("tzerror", "offline"))
        p._drainFetchResults()
        self.assertEqual(p.tzRetryHeartbeats, plugin.TZ_LOOKUP_RETRY_MAX_HEARTBEATS)


class LowPriorityFixesTest(PluginTestCase):
    def test_summary_with_parameters_and_escapes(self):
        feed = EN_FEED.replace("SUMMARY:F1: FP1 (Qatar Grand Prix)",
                               "SUMMARY;LANGUAGE=en:F1: FP1 (Qatar Grand Prix)")
        feed = feed.replace("Qatar Grand Prix", "Qatar\\, Lusail")
        self.start()._processICSText(feed)
        self.assertEqual(len(self.weekend_lines()), 3)
        self.assertEqual(builtins.Devices[plugin.UNIT_WEEKEND].Name, "Qatar, Lusail")

    def test_half_hour_offset(self):
        fake_domoticz.install(dict(make_params(), Mode1="5,5"))
        p = plugin.BasePlugin()
        p.onStart()
        self.addCleanup(p.onStop)
        self.assertEqual(p._parseDT("20261129T160000Z", "UTC"),
                         datetime.datetime(2026, 11, 29, 21, 30))

    def test_failed_fetch_retries_after_five_minutes(self):
        p = self.start()
        p._fetchCalendar = lambda: setattr(p, "nextFetchHeartbeat", p.heartbeatCount + p.pollInterval)
        p._result_queue.put(("error", "timeout"))
        p.onHeartbeat()
        self.assertEqual(p.nextFetchHeartbeat, p.heartbeatCount + plugin.FETCH_RETRY_HEARTBEATS)

    def test_events_parsed_once_per_fetch(self):
        p = self.start()
        p._processICSText(EN_FEED)
        calls = []
        original = p._parseDT
        p._parseDT = lambda *a: calls.append(a) or original(*a)
        p.onHeartbeat()
        self.assertEqual(calls, [])



class ReviewDecemberTest(PluginTestCase):
    def test_deleted_device_logs_no_error(self):
        p = self.start()
        p._processICSText(EN_FEED)
        del builtins.Devices[plugin.UNIT_NEXT_EVENT]
        del builtins.Devices[plugin.UNIT_WEEKEND]
        fake_domoticz.LOG.clear()
        p.lastNextEvent = p.lastText = None
        p.onHeartbeat()
        p._processICSText(EN_FEED)
        self.assertEqual(fake_domoticz.errors(), [])

    def test_weekend_device_follows_the_clock(self):
        p = self.start()
        p._processICSText(EN_FEED)
        before = builtins.Devices[plugin.UNIT_WEEKEND].sValue
        # One week later the 2026 weekend is over: without a new fetch the
        # weekend device moves on at the next heartbeat.
        week = datetime.timedelta(days=7)
        later = plugin.BasePlugin._utcNow() + week
        with mock.patch.object(plugin.BasePlugin, "_utcNow", staticmethod(lambda: later)):
            p.onHeartbeat()
        self.assertNotEqual(builtins.Devices[plugin.UNIT_WEEKEND].sValue, before)

    def test_floating_time_logs_nothing(self):
        p = self.start(tz_mode="offset")
        fake_domoticz.LOG.clear()
        self.assertEqual(p._parseDT("20261129T160000", "LOCAL"),
                         datetime.datetime(2026, 11, 29, 16, 0))
        self.assertEqual(fake_domoticz.LOG, [])


if __name__ == "__main__":
    unittest.main()

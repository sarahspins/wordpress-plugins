import datetime as dt
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from tv_power import cec_devices, cec_failed, desired_state, event_window, fallback_window, next_transition, schedule_snapshot, schedule_url, send_cec, week_start


ZONE = ZoneInfo("America/Chicago")
CONFIG = {
    "schedule_base_url": "https://example.test/cache",
    "timezone": "America/Chicago",
    "wake_minutes_before": 15,
    "standby_minutes_after": 15,
    "fallback_on": "05:30",
    "fallback_off": "23:00",
}


class TvPowerTests(unittest.TestCase):
    @patch("tv_power.urlopen", side_effect=OSError("Wi-Fi disconnected"))
    def test_display_snapshot_uses_persisted_today_and_rejects_yesterday(self, _):
        with tempfile.TemporaryDirectory() as scratch:
            directory = Path(scratch)
            now = dt.datetime(2026, 12, 1, 9, tzinfo=ZONE)
            day = {"date": "2026-12-01", "gold": [], "silver": [{"title": "Public Skating"}]}
            cache = directory / "display-weekly-schedule.json"
            cache.write_text(json.dumps({"weekStart": week_start(now), "days": [day]}))
            os.utime(cache, (0, 0))
            self.assertEqual(day, schedule_snapshot(CONFIG, directory, now)["day"])
            self.assertIsNone(schedule_snapshot(CONFIG, directory, now + dt.timedelta(days=1))["day"])

    @patch("tv_power.time.sleep")
    @patch("tv_power.subprocess.run")
    def test_wake_announces_detected_hdmi_as_active_source(self, run, sleep):
        run.side_effect = [
            unittest.mock.Mock(stdout=""),
            unittest.mock.Mock(stdout=""),
            unittest.mock.Mock(stdout="Physical Address: 1.0.0.0\n1.0.0.0\n"),
            unittest.mock.Mock(stdout=""),
            unittest.mock.Mock(stdout="pwr-state: on\n"),
        ] * 2
        result = send_cec("on", {"cec_device": "/dev/cec0"})
        self.assertEqual({"/dev/cec0": "on"}, result)
        self.assertEqual(10, run.call_count)
        self.assertEqual(
            ["cec-ctl", "-d", "/dev/cec0", "--active-source", "phys-addr=1.0.0.0"],
            run.call_args_list[-2].args[0],
        )
        self.assertEqual([2, 5, 2], [call.args[0] for call in sleep.call_args_list])

    @patch("tv_power.subprocess.run")
    def test_standby_does_not_change_input(self, run):
        run.side_effect = [
            unittest.mock.Mock(stdout=""),
            unittest.mock.Mock(stdout=""),
            unittest.mock.Mock(stdout="pwr-state: standby\n"),
        ]
        result = send_cec("standby", {"cec_device": "/dev/cec0"})
        self.assertEqual({"/dev/cec0": "standby"}, result)
        self.assertEqual(3, run.call_count)

    @patch("tv_power.Path.glob")
    def test_auto_discovers_every_cec_adapter(self, glob):
        glob.return_value = [Path("/dev/cec1"), Path("/dev/cec0")]
        self.assertEqual(["/dev/cec0", "/dev/cec1"], cec_devices({"cec_devices": "auto"}))

    def test_week_uses_monday(self):
        now = dt.datetime(2026, 11, 12, 12, tzinfo=ZONE)
        self.assertEqual(week_start(now), "2026-11-09")
        self.assertEqual(schedule_url(CONFIG, now), "https://example.test/cache/week-2026-11-09.json")

    def test_combines_both_rinks_and_applies_margins(self):
        now = dt.datetime(2026, 11, 12, 12, tzinfo=ZONE)
        payload = {"days": [{
            "date": "2026-11-12",
            "gold": [{"start": "2026-11-12T06:00:00-06:00", "end": "2026-11-12T22:00:00-06:00"}],
            "silver": [{"start": "2026-11-12T05:30:00-06:00", "end": "2026-11-12T23:15:00-06:00"}],
        }]}
        start, end = event_window(payload, now, CONFIG)
        self.assertEqual(start, dt.datetime(2026, 11, 12, 5, 15, tzinfo=ZONE))
        self.assertEqual(end, dt.datetime(2026, 11, 12, 23, 30, tzinfo=ZONE))

    def test_valid_empty_day_stays_off(self):
        now = dt.datetime(2026, 11, 12, 12, tzinfo=ZONE)
        self.assertIsNone(event_window({"days": [{"date": "2026-11-12", "gold": [], "silver": []}]}, now, CONFIG))
        self.assertEqual(desired_state(now, None), "standby")

    def test_midnight_synthetic_class_card_is_not_an_event(self):
        now = dt.datetime(2026, 11, 12, 12, tzinfo=ZONE)
        payload = {"days": [{
            "date": "2026-11-12",
            "gold": [{"start": "2026-11-12T06:00:00-06:00", "end": "2026-11-12T07:00:00-06:00", "startMinutes": 360}],
            "silver": [{
                "start": "2026-11-12T00:00:00-06:00", "end": "2026-11-12T00:30:00-06:00",
                "startMinutes": 0, "eventTypeId": "c",
            }],
        }]}
        start, _end = event_window(payload, now, CONFIG)
        self.assertEqual(start, dt.datetime(2026, 11, 12, 5, 45, tzinfo=ZONE))

    def test_window_edges(self):
        window = (
            dt.datetime(2026, 11, 12, 5, 45, tzinfo=ZONE),
            dt.datetime(2026, 11, 12, 23, 30, tzinfo=ZONE),
        )
        self.assertEqual(desired_state(window[0], window), "on")
        self.assertEqual(desired_state(window[1], window), "standby")
        self.assertEqual(next_transition(window[0], window), window[1])
        self.assertIsNone(next_transition(window[1], window))

    def test_fallback_hours(self):
        now = dt.datetime(2026, 11, 12, 12, tzinfo=ZONE)
        self.assertEqual(fallback_window(now, CONFIG), (
            dt.datetime(2026, 11, 12, 5, 30, tzinfo=ZONE),
            dt.datetime(2026, 11, 12, 23, 0, tzinfo=ZONE),
        ))


class CecFailureTests(unittest.TestCase):
    def test_all_adapter_errors_count_as_failure(self):
        self.assertTrue(cec_failed({"/dev/cec0": "error: timeout", "/dev/cec1": "error: nack"}))
        self.assertTrue(cec_failed({}))

    def test_one_responding_adapter_is_not_a_failure(self):
        self.assertFalse(cec_failed({"/dev/cec0": "error: timeout", "/dev/cec1": "standby"}))


if __name__ == "__main__":
    unittest.main()

"""Alertas: persistência mínima, silêncio entre repetições e preferências."""

import time
import unittest

from netmon.monitor.alerts import AlertManager, format_duration

from .helpers import TempDbCase

T0 = 1_700_000_000_000
SEC, MIN = 1000, 60_000


class AlertsCase(TempDbCase):
    def setUp(self):
        super().setUp()
        self.sent = []
        self.queue = self.bus.subscribe()
        self.alerts = AlertManager(self.settings, self.storage, self.bus,
                                   notifier=lambda title, message, sound: self.sent.append((title, message, sound)) or True)

    def wait_notifications(self, count, timeout=2.0):
        deadline = time.monotonic() + timeout
        while len(self.sent) < count and time.monotonic() < deadline:
            time.sleep(0.01)
        return len(self.sent)

    def kinds(self):
        return [e["kind"] for e in reversed(self.storage.events())]


class Sustain(AlertsCase):
    def test_condition_must_persist_before_alerting(self):
        self.assertIsNone(self.alerts.condition(T0, "latency", True, "warning", "150 ms"))
        self.assertIsNone(self.alerts.condition(T0 + 10 * SEC, "latency", True, "warning", "150 ms"))
        event = self.alerts.condition(T0 + 20 * SEC, "latency", True, "warning", "150 ms")
        self.assertEqual((event["kind"], event["title"], event["notified"]), ("latency", "Latência elevada", True))
        self.assertIn("latency", self.alerts.active)
        self.assertEqual(self.alerts.active["latency"]["since"], T0)

    def test_short_spike_never_alerts(self):
        self.alerts.condition(T0, "latency", True, "warning", "pico")
        self.alerts.condition(T0 + 5 * SEC, "latency", False, "warning", "")
        self.alerts.condition(T0 + 30 * SEC, "latency", True, "warning", "outro pico")
        self.assertEqual(self.storage.events(), [])

    def test_ongoing_condition_alerts_only_once(self):
        for i in range(0, 120, 2):
            self.alerts.condition(T0 + i * SEC, "loss", True, "warning", "perda")
        self.assertEqual(self.kinds(), ["loss"])
        self.assertEqual(self.wait_notifications(1), 1)

    def test_recovery_is_recorded_without_notification(self):
        for i in range(0, 40, 2):
            self.alerts.condition(T0 + i * SEC, "jitter", True, "warning", "jitter")
        self.alerts.condition(T0 + 100 * SEC, "jitter", False, "warning", "")
        events = self.storage.events()
        self.assertEqual(events[0]["kind"], "jitter_ok")
        self.assertFalse(events[0]["notified"])
        self.assertIn("1 min 40 s", events[0]["message"])
        self.assertEqual(self.alerts.active, {})

    def test_clear_all_forgets_pending_conditions(self):
        self.alerts.condition(T0, "latency", True, "warning", "x")
        self.alerts.clear_all()
        self.assertIsNone(self.alerts.condition(T0 + 25 * SEC, "latency", True, "warning", "x"))


class Cooldown(AlertsCase):
    def test_repeats_inside_the_silence_window_are_logged_but_not_notified(self):
        first = self.alerts.emit(T0, "latency", "warning", "a")
        second = self.alerts.emit(T0 + 1 * MIN, "latency", "warning", "b")
        third = self.alerts.emit(T0 + 11 * MIN, "latency", "warning", "c")
        self.assertEqual([first["notified"], second["notified"], third["notified"]], [True, False, True])
        self.assertEqual(len(self.storage.events()), 3)
        self.assertEqual(self.wait_notifications(2), 2)

    def test_silence_is_per_kind(self):
        self.alerts.emit(T0, "latency", "warning", "a")
        self.assertTrue(self.alerts.emit(T0 + 1000, "loss", "warning", "b")["notified"])

    def test_force_bypasses_the_silence(self):
        self.alerts.emit(T0, "online", "good", "voltou")
        self.assertTrue(self.alerts.emit(T0 + 1000, "online", "good", "voltou de novo", force=True)["notified"])


class Preferences(AlertsCase):
    def test_disabled_kind_is_recorded_without_notification(self):
        self.settings.update({"alerts": {"types": {"jitter": False}}})
        event = self.alerts.emit(T0, "jitter", "warning", "x")
        self.assertFalse(event["notified"])
        self.assertEqual(len(self.storage.events()), 1)
        time.sleep(0.05)
        self.assertEqual(self.sent, [])

    def test_all_alerts_disabled(self):
        self.settings.update({"alerts": {"enabled": False}})
        self.assertFalse(self.alerts.emit(T0, "offline", "critical", "x")["notified"])

    def test_macos_notification_can_be_turned_off(self):
        self.settings.update({"alerts": {"macos_notifications": False}})
        self.assertTrue(self.alerts.emit(T0, "offline", "critical", "x")["notified"])
        time.sleep(0.05)
        self.assertEqual(self.sent, [])

    def test_sound_preference_reaches_the_notifier(self):
        self.settings.update({"alerts": {"sound": True}})
        self.alerts.emit(T0, "offline", "critical", "sem internet")
        self.wait_notifications(1)
        self.assertEqual(self.sent, [("Internet fora do ar", "sem internet", True)])

    def test_events_reach_open_screens(self):
        self.alerts.emit(T0, "offline", "critical", "sem internet")
        name, payload = self.queue.get(timeout=1)
        self.assertEqual((name, payload["kind"], payload["severity"]), ("event", "offline", "critical"))


class Durations(unittest.TestCase):
    def test_format(self):
        self.assertEqual(format_duration(42), "42 s")
        self.assertEqual(format_duration(125), "2 min 05 s")
        self.assertEqual(format_duration(3 * 3600 + 120), "3 h 02 min")
        self.assertEqual(format_duration(2 * 86400 + 3600), "2 d 01 h")


if __name__ == "__main__":
    unittest.main()

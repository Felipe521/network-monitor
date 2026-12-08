"""Cenários da máquina de estados da conexão (lógica pura, sem rede)."""

import unittest

from netmon.config import DEFAULTS
from netmon.monitor.connectivity import OFFLINE, ONLINE, UNSTABLE, ConnectivityTracker
from netmon.storage import GATEWAY

TH = dict(DEFAULTS["thresholds"])
GOOD = {GATEWAY: 3.0, "a": 20.0, "b": 22.0, "c": 21.0}
WAN_DOWN = {GATEWAY: 3.0, "a": None, "b": None, "c": None}
ALL_DOWN = {GATEWAY: None, "a": None, "b": None, "c": None}
T0 = 1_700_000_000_000
STEP = 2000


class Scenario(unittest.TestCase):
    def setUp(self):
        self.tracker = ConnectivityTracker()
        self.ts = T0
        self.transitions = []

    def cycle(self, results, **kw):
        summary = self.tracker.update(self.ts, dict(results), TH, interval_s=2, window_s=60, **kw)
        self.transitions += summary["transitions"]
        self.ts += STEP
        return summary

    def feed(self, results, n, **kw):
        summary = None
        for _ in range(n):
            summary = self.cycle(results, **kw)
        return summary

    def kinds(self):
        return [t["type"] for t in self.transitions]


class SteadyState(Scenario):
    def test_healthy_connection_is_online_with_full_score(self):
        s = self.feed(GOOD, 30)
        self.assertEqual(s["state"], ONLINE)
        self.assertEqual(s["loss"], 0.0)
        self.assertEqual(s["avg"], 21.0)          # mediana dos servidores externos
        self.assertEqual(s["rtt"], 21.0)
        self.assertEqual(s["via"], "icmp")
        self.assertEqual(s["score"], 100)
        self.assertEqual(s["online_since"], T0)
        self.assertEqual(self.transitions, [])
        self.assertEqual(s["targets"][GATEWAY]["avg"], 3.0)

    def test_window_only_keeps_recent_samples(self):
        self.feed(GOOD, 100)                       # 200 s de medições, janela de 60 s
        s = self.cycle(GOOD)
        self.assertLessEqual(s["samples"], 31)

    def test_removed_target_leaves_the_summary(self):
        self.feed(GOOD, 5)
        s = self.cycle({GATEWAY: 3.0, "a": 20.0})
        self.assertEqual(set(s["targets"]), {GATEWAY, "a"})

    def test_reset_forgets_everything(self):
        self.feed(GOOD, 5)
        self.tracker.reset()
        self.assertEqual(self.tracker.state, "unknown")
        self.assertIsNone(self.tracker.online_since)


class Outages(Scenario):
    def test_single_lost_cycle_is_not_an_outage(self):
        self.feed(GOOD, 20)
        s = self.cycle(WAN_DOWN)
        self.assertEqual(s["state"], UNSTABLE)
        self.assertIn("sem resposta neste ciclo", s["reasons"])
        s = self.cycle(GOOD)
        self.assertNotIn("offline", self.kinds())
        self.assertIsNone(s["outage_start"])
        self.assertEqual(s["fail_streak"], 0)

    def test_offline_after_three_failures_dated_from_the_first(self):
        self.feed(GOOD, 10)
        first_fail = self.ts
        self.feed(WAN_DOWN, 2)
        self.assertNotIn("offline", self.kinds())
        s = self.cycle(WAN_DOWN)
        self.assertEqual(s["state"], OFFLINE)
        self.assertEqual(s["score"], 0)
        self.assertEqual(self.transitions, [{"type": "offline", "start": first_fail, "scope": "wan"}])
        self.assertIsNone(s["online_since"])

    def test_recovery_closes_the_outage_with_its_duration(self):
        self.feed(GOOD, 10)
        first_fail = self.ts
        self.feed(WAN_DOWN, 8)
        back = self.ts
        s = self.cycle(GOOD)
        self.assertEqual(self.transitions[-1],
                         {"type": "online", "start": first_fail, "end": back, "scope": "wan", "interrupted": False})
        self.assertEqual(back - first_fail, 8 * STEP)
        self.assertEqual(s["online_since"], back)
        self.assertEqual(self.tracker.last_recovery, back)
        self.assertNotEqual(s["state"], OFFLINE)

    def test_only_one_offline_event_per_outage(self):
        self.feed(GOOD, 5)
        self.feed(WAN_DOWN, 20)
        self.assertEqual(self.kinds().count("offline"), 1)

    def test_configurable_failure_count(self):
        th = dict(TH, offline_after_failures=5)
        for _ in range(4):
            s = self.tracker.update(self.ts, dict(WAN_DOWN), th, 2, 60)
            self.ts += STEP
            self.assertEqual(s["transitions"], [])
        s = self.tracker.update(self.ts, dict(WAN_DOWN), th, 2, 60)
        self.assertEqual(s["transitions"][0]["type"], "offline")


class FaultLocation(Scenario):
    def test_router_answers_means_fault_is_after_it(self):
        self.feed(GOOD, 5)
        self.feed(WAN_DOWN, 3)
        self.assertEqual(self.transitions[-1]["scope"], "wan")

    def test_router_silent_means_local_network(self):
        self.feed(GOOD, 5)
        self.feed(ALL_DOWN, 3)
        self.assertEqual(self.transitions[-1]["scope"], "lan")

    def test_no_interface_means_this_mac(self):
        self.feed(GOOD, 5)
        self.feed(ALL_DOWN, 3, link_up=False)
        self.assertEqual(self.transitions[-1]["scope"], "link")

    def test_without_router_monitoring_location_is_unknown(self):
        self.feed({"a": 20.0, "b": 21.0}, 5)
        self.feed({"a": None, "b": None}, 3)
        self.assertEqual(self.transitions[-1]["scope"], "unknown")


class IcmpBlocked(Scenario):
    def test_tcp_answer_means_there_is_internet(self):
        s = self.feed(WAN_DOWN, 10, tcp_rtt=35.0)
        self.assertEqual(s["state"], ONLINE)
        self.assertTrue(s["reachable"])
        self.assertEqual(s["via"], "tcp")
        self.assertEqual(s["rtt"], 35.0)
        self.assertNotIn("offline", self.kinds())

    def test_loss_is_not_invented_when_only_tcp_answers(self):
        s = self.feed(WAN_DOWN, 10, tcp_rtt=35.0)
        self.assertIsNone(s["loss"])


class SleepAndWake(Scenario):
    def test_clock_jump_is_a_pause_not_an_outage(self):
        self.feed(GOOD, 10)
        self.ts += 10 * 60 * 1000                  # Mac suspenso por 10 min
        s = self.cycle(GOOD)
        self.assertEqual(self.kinds(), ["gap"])
        self.assertEqual(s["state"], ONLINE)
        self.assertEqual(s["samples"], 1)          # janelas recomeçam do zero

    def test_failures_right_after_waking_are_forgiven(self):
        self.feed(GOOD, 10)
        self.ts += 10 * 60 * 1000
        s = self.feed(ALL_DOWN, 5)                 # 10 s de carência para o Wi-Fi reassociar
        self.assertNotIn("offline", self.kinds())
        self.assertIsNone(s["outage_start"])

    def test_failures_after_the_grace_period_count(self):
        self.feed(GOOD, 10)
        self.ts += 10 * 60 * 1000
        self.feed(ALL_DOWN, 5)
        self.feed(ALL_DOWN, 3)
        self.assertIn("offline", self.kinds())

    def test_outage_cut_by_sleep_ends_at_the_last_measurement(self):
        self.feed(GOOD, 5)
        first_fail = self.ts
        self.feed(WAN_DOWN, 4)
        last_measured = self.ts - STEP
        self.ts += 30 * 60 * 1000
        self.cycle(GOOD)
        closing = [t for t in self.transitions if t["type"] == "online"][0]
        self.assertTrue(closing["interrupted"])
        self.assertEqual((closing["start"], closing["end"]), (first_fail, last_measured))


class Instability(Scenario):
    def test_high_latency(self):
        s = self.feed({GATEWAY: 3.0, "a": 150.0, "b": 160.0, "c": 155.0}, 10)
        self.assertEqual(s["state"], UNSTABLE)
        self.assertTrue(any("latência" in r for r in s["reasons"]))

    def test_high_jitter(self):
        for i in range(20):
            v = 10.0 if i % 2 else 90.0
            s = self.cycle({GATEWAY: 3.0, "a": v, "b": v, "c": v})
        self.assertEqual(s["state"], UNSTABLE)
        self.assertGreaterEqual(s["jitter"], 30)
        self.assertTrue(any("jitter" in r for r in s["reasons"]))

    def test_packet_loss(self):
        for i in range(30):
            s = self.cycle(WAN_DOWN if i % 10 == 5 else GOOD)
        self.assertEqual(s["state"], UNSTABLE)
        self.assertAlmostEqual(s["loss"], 10.0, delta=0.5)
        self.assertNotIn("offline", self.kinds())

    def test_silent_server_does_not_fabricate_loss(self):
        s = self.feed({GATEWAY: 3.0, "a": 20.0, "b": 22.0, "c": None}, 10)
        self.assertEqual(s["state"], ONLINE)
        self.assertEqual(s["loss"], 0.0)
        self.assertTrue(s["targets"]["c"]["unresponsive"])
        self.assertFalse(s["targets"]["a"]["unresponsive"])


class OwnSpeedTest(Scenario):
    """Ciclos medidos enquanto o próprio monitor satura o link (``hold``)."""

    LOADED = {GATEWAY: 40.0, "a": 400.0, "b": 15.0, "c": 380.0}

    def test_latency_under_own_load_is_not_instability(self):
        self.feed(GOOD, 20)
        for i in range(10):
            loaded = dict(self.LOADED) if i % 2 else dict(GOOD)
            s = self.cycle(loaded, hold=True)
        self.assertEqual(s["state"], ONLINE)
        self.assertEqual(s["avg"], 21.0)
        self.assertEqual(s["jitter"], 0.0)
        self.assertEqual(s["reasons"], [])

    def test_latest_value_is_still_reported(self):
        self.feed(GOOD, 5)
        s = self.cycle(self.LOADED, hold=True)
        self.assertEqual(s["targets"]["a"]["last"], 400.0)
        self.assertEqual(s["rtt"], 380.0)

    def test_one_lost_echo_under_load_keeps_the_state(self):
        self.feed(GOOD, 20)
        s = self.cycle(WAN_DOWN, hold=True)
        self.assertEqual(s["state"], ONLINE)

    def test_real_outage_during_the_test_is_still_detected(self):
        self.feed(GOOD, 20)
        s = self.feed(WAN_DOWN, 3, hold=True)
        self.assertEqual(s["state"], OFFLINE)
        self.assertIn("offline", self.kinds())


if __name__ == "__main__":
    unittest.main()

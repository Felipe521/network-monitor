"""Motor de monitoramento de ponta a ponta, com um pinger de mentira no lugar da rede."""

import time
import unittest
from unittest import mock

from netmon.monitor import engine as engine_module
from netmon.monitor.engine import Engine
from netmon.storage import GATEWAY, INTERNET, now_ms

from .helpers import FakePinger, TempDbCase

GW = "192.168.1.1"
ALL_UP = {GW: 3.0, "1.1.1.1": 20.0, "8.8.8.8": 22.0, "9.9.9.9": 21.0}
WAN_DOWN = {GW: 3.0}
NETINFO = {"interface": "en0", "local_ip": "192.168.1.6", "prefix": 24, "gateway": GW, "kind": "ethernet", "dns": []}


class EngineCase(TempDbCase):
    tcp_rtt = None

    def setUp(self):
        super().setUp()
        self.notified = []
        self.pinger = FakePinger(ALL_UP)
        self.engine = Engine(self.settings, self.storage, self.bus, pinger=self.pinger,
                             notifier=lambda title, message, sound: self.notified.append(title) or True)
        self.engine.netinfo = dict(NETINFO)
        patcher = mock.patch.object(engine_module, "tcp_connect_any", lambda *a, **k: self.tcp_rtt)
        patcher.start()
        self.addCleanup(patcher.stop)

    def cycles(self, n, table=None):
        if table is not None:
            self.pinger.table = dict(table)
        for _ in range(n):
            self.engine._ping_cycle()
            time.sleep(0.002)                      # cada ciclo com seu próprio milissegundo
        return self.engine.snapshot()["connection"]

    def event_kinds(self):
        return [e["kind"] for e in reversed(self.storage.events())]

    def wait_for(self, predicate, timeout=6.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.05)
        return False


class PingCycle(EngineCase):
    def test_each_cycle_is_stored_and_published(self):
        queue = self.bus.subscribe()
        conn = self.cycles(5)
        self.assertEqual(conn["state"], "online")
        self.assertEqual(conn["rtt"], 21.0)
        self.assertEqual(set(conn["targets"]), {GATEWAY, "1.1.1.1", "8.8.8.8", "9.9.9.9"})
        cycles = self.storage.recent_samples(60)["cycles"]
        self.assertEqual(len(cycles), 5)
        self.assertEqual(cycles[0]["rtt"], {GATEWAY: 3.0, "1.1.1.1": 20.0, "8.8.8.8": 22.0, "9.9.9.9": 21.0,
                                            INTERNET: 21.0})
        name, tick = queue.get_nowait()
        self.assertEqual((name, tick["state"], tick["rtt"]), ("tick", "online", 21.0))

    def test_disabled_targets_and_router_are_not_pinged(self):
        self.settings.update({"monitor": {"include_gateway": False, "ping_targets": [
            {"name": "Cloudflare", "host": "1.1.1.1", "enabled": True},
            {"name": "Google", "host": "8.8.8.8", "enabled": False}]}})
        conn = self.cycles(1)
        self.assertEqual(self.pinger.calls[-1], ["1.1.1.1"])
        self.assertEqual(set(conn["targets"]), {"1.1.1.1"})

    def test_wifi_gets_a_discarded_warm_up_echo(self):
        self.cycles(1)
        self.assertEqual(len(self.pinger.calls), 1)
        self.engine.netinfo["kind"] = "wifi"
        self.cycles(1)
        self.assertEqual(self.pinger.calls[-2], [GW])                  # aquecimento do rádio
        self.assertEqual(len(self.pinger.calls[-1]), 4)                # medição de fato


class OutageFlow(EngineCase):
    def test_outage_is_detected_recorded_alerted_and_closed(self):
        self.cycles(5)
        conn = self.cycles(2, WAN_DOWN)
        self.assertNotEqual(conn["state"], "offline")                  # 2 falhas ainda não são queda
        self.assertEqual(self.storage.outages(), [])

        conn = self.cycles(1)
        self.assertEqual(conn["state"], "offline")
        self.assertEqual(conn["score"], 0)
        outage = self.storage.outages()[0]
        self.assertTrue(outage["ongoing"])
        self.assertEqual(outage["scope"], "wan")
        self.assertIn("depois do roteador", outage["detail"])
        self.assertEqual(self.engine.snapshot()["outages"]["count_24h"], 1)

        self.cycles(3)                                                 # continua fora: sem novos alertas
        self.assertEqual(self.event_kinds(), ["offline"])

        conn = self.cycles(1, ALL_UP)
        self.assertNotEqual(conn["state"], "offline")
        outage = self.storage.outages()[0]
        self.assertFalse(outage["ongoing"])
        self.assertGreater(outage["end_ts"], outage["start_ts"])
        self.assertEqual(self.event_kinds(), ["offline", "online"])
        events = self.storage.events()
        self.assertTrue(all(e["notified"] for e in events))
        self.assertTrue(self.wait_for(lambda: len(self.notified) == 2))
        self.assertEqual(self.notified, ["Internet fora do ar", "Conexão restabelecida"])

    def test_no_loss_alert_right_after_recovery(self):
        self.settings.update({"alerts": {"sustain_s": 0}})
        self.cycles(5)
        self.cycles(4, WAN_DOWN)
        self.cycles(10, ALL_UP)
        # A janela ainda contém a queda; isso não vira um segundo alerta de "perda de pacotes".
        self.assertNotIn("loss", self.event_kinds())

    def test_fault_in_the_local_network_is_labelled_as_such(self):
        self.cycles(5)
        self.cycles(3, {})
        outage = self.storage.outages()[0]
        self.assertEqual(outage["scope"], "lan")
        self.assertIn("rede local", outage["detail"])

    def test_blocked_icmp_with_working_tcp_is_not_an_outage(self):
        self.tcp_rtt = 30.0
        conn = self.cycles(6, WAN_DOWN)
        self.assertEqual((conn["state"], conn["via"]), ("online", "tcp"))
        self.assertEqual(self.storage.outages(), [])
        self.assertIsNone(conn["loss"])


class DuringSpeedTest(EngineCase):
    LOADED = {GW: 40.0, "1.1.1.1": 600.0, "8.8.8.8": 650.0, "9.9.9.9": 620.0}

    def test_own_load_is_flagged_and_raises_no_alert(self):
        self.settings.update({"alerts": {"sustain_s": 0}})
        self.cycles(10)
        self.engine.mark_busy(True)
        conn = self.cycles(10, self.LOADED)
        self.assertEqual(conn["state"], "online")
        self.assertTrue(conn["flagged"])
        self.assertEqual(self.event_kinds(), [])
        flagged = [c for c in self.storage.recent_samples(60)["cycles"] if c["flagged"]]
        self.assertEqual(len(flagged), 10)
        # ...e fica fora do resumo usado no diagnóstico:
        now = now_ms()
        summary = self.storage.ping_summary(now - 600_000, now + 1)[INTERNET]
        self.assertEqual((summary["sent"], summary["max"]), (10, 21.0))

    def test_cycles_stay_flagged_for_a_moment_after_the_test(self):
        self.engine.mark_busy(True)
        self.engine.mark_busy(False)
        self.assertTrue(self.cycles(1)["flagged"])

    def test_sustained_real_latency_does_alert(self):
        self.settings.update({"alerts": {"sustain_s": 0}})
        self.cycles(5, self.LOADED)
        self.assertIn("latency", self.event_kinds())


class PauseAndResume(EngineCase):
    def test_pause_closes_an_open_outage_and_is_not_counted_as_one(self):
        self.engine._monitoring.set()
        self.cycles(3, WAN_DOWN)
        self.assertTrue(self.storage.outages()[0]["ongoing"])
        self.engine.set_monitoring(False)
        self.assertFalse(self.engine.monitoring)
        self.assertEqual(self.engine.snapshot()["connection"]["state"], "paused")
        outage = self.storage.outages()[0]
        self.assertFalse(outage["ongoing"])
        self.assertIn("pausado", outage["detail"])
        self.engine.set_monitoring(True)
        self.assertTrue(self.engine.monitoring)
        titles = [e["title"] for e in self.storage.events(kinds=["monitor"])]
        self.assertEqual(titles, ["Monitoramento retomado", "Monitoramento pausado"])
        conn = self.cycles(1, ALL_UP)
        self.assertEqual(conn["state"], "online")
        self.assertEqual(len(self.storage.outages()), 1)               # retomar não cria queda nova


class Lifecycle(EngineCase):
    """Sobe as threads de verdade (só com as coletas de rede neutralizadas) e encerra."""

    def start(self):
        for name in ("_refresh_local", "_netinfo_cycle", "_traffic_cycle", "_dns_cycle", "_http_cycle",
                     "_housekeeping"):
            setattr(self.engine, name, lambda: None)
        self.settings.update({"monitor": {"ping_interval_s": 1}})
        self.engine.start()

    def test_monitoring_starts_by_itself_and_stops_cleanly(self):
        self.start()
        self.assertTrue(self.engine.monitoring)
        self.assertTrue(self.wait_for(lambda: len(self.storage.recent_samples(60)["cycles"]) >= 2))
        threads = list(self.engine._threads)
        self.assertEqual(len(threads), 6)
        started = time.monotonic()
        self.engine.stop()
        self.assertLess(time.monotonic() - started, 5.0)
        self.assertTrue(all(not t.is_alive() for t in threads), "sobraram threads de coleta rodando")
        self.assertTrue(self.pinger.closed)
        count = len(self.storage.recent_samples(60)["cycles"])
        time.sleep(1.3)
        self.assertEqual(len(self.storage.recent_samples(60)["cycles"]), count, "ainda mede depois de encerrado")
        self.engine.stop()                                             # chamar de novo é inofensivo

    def test_stopping_during_an_outage_closes_it(self):
        self.pinger.table = dict(WAN_DOWN)
        self.start()
        self.assertTrue(self.wait_for(lambda: len(self.storage.outages()) == 1))
        self.engine.stop()
        outage = self.storage.outages()[0]
        self.assertFalse(outage["ongoing"])
        self.assertIn("encerrado", outage["detail"])

    def test_autostart_off_keeps_the_monitor_paused(self):
        self.settings.update({"monitor": {"autostart": False}})
        self.start()
        time.sleep(0.8)
        self.engine.stop()
        self.assertEqual(self.storage.recent_samples(60)["cycles"], [])

    def test_a_crashing_collector_does_not_stop_the_others(self):
        boom = {"n": 0}

        def failing():
            boom["n"] += 1
            raise RuntimeError("falha simulada")

        for name in ("_refresh_local", "_netinfo_cycle", "_dns_cycle", "_http_cycle", "_housekeeping"):
            setattr(self.engine, name, lambda: None)
        self.engine._traffic_cycle = failing
        self.engine.start()
        self.assertTrue(self.wait_for(lambda: boom["n"] >= 2 and len(self.storage.recent_samples(60)["cycles"]) >= 1))
        self.engine.stop()


if __name__ == "__main__":
    unittest.main()

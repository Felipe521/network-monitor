"""Regras do diagnóstico, exercitadas com históricos montados no banco de teste.

Cada cenário grava uma hora de medições com um defeito conhecido e confere se o
diagnóstico o encontra, onde o localiza — e se evita afirmar mais do que os
dados permitem.
"""

import unittest

from netmon import stats
from netmon.diagnostics import diagnose
from netmon.storage import GATEWAY, INTERNET, now_ms

from .helpers import TempDbCase, insert_ping

STEP = 5000
NAMES = {GATEWAY: {"name": "Roteador"}, "a": {"name": "Cloudflare"}, "b": {"name": "Google"}, "c": {"name": "Quad9"}}


class DiagnosticsCase(TempDbCase):
    def setUp(self):
        super().setUp()
        self.now = now_ms() // 60000 * 60000
        self.start = self.now - 3600 * 1000 + STEP

    def record(self, fn, start=None, end=None, flag=0):
        """Grava ciclos de ping; ``fn(i, ts)`` devolve {alvo: rtt}. A mediana externa vira @internet."""
        rows = []
        ts = self.start if start is None else start
        end = self.now if end is None else end
        i = 0
        while ts < end:
            results = fn(i, ts)
            external = [v for k, v in results.items() if k != GATEWAY and v is not None]
            results = dict(results)
            results[INTERNET] = stats.median(external)
            rows += [(ts, key, rtt, flag) for key, rtt in results.items()]
            ts += STEP
            i += 1
        insert_ping(self.storage, rows)

    def diagnose(self, range_key="1h"):
        return diagnose(self.storage, self.settings, range_key, now=self.now, target_names=NAMES)

    def finding(self, result, fid):
        found = [f for f in result["findings"] if f["id"] == fid]
        self.assertEqual(len(found), 1, "esperava o achado %r; vieram %r" % (fid, [f["id"] for f in result["findings"]]))
        return found[0]

    def check(self, result, name):
        return next(c for c in result["checks"] if c["name"] == name)


def healthy(i, ts):
    return {GATEWAY: 3.0, "a": 20.0, "b": 22.0, "c": 21.0}


class Baseline(DiagnosticsCase):
    def test_empty_history_says_there_is_not_enough_data(self):
        result = self.diagnose()
        self.assertEqual(result["status"], "insufficient")
        self.assertEqual(result["findings"], [])

    def test_healthy_hour_has_no_findings(self):
        self.record(healthy)
        result = self.diagnose()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["findings"], [])
        self.assertEqual(result["headline"], "Nenhum problema detectado neste período.")
        for name in ("Disponibilidade", "Perda de pacotes", "Latência", "Jitter", "Roteador"):
            self.assertEqual(self.check(result, name)["status"], "ok", name)
        self.assertEqual(self.check(result, "DNS")["status"], "na")           # nada medido ≠ tudo certo
        self.assertEqual(result["summary"]["availability_pct"], 100.0)
        self.assertEqual(result["summary"]["latency_ms"], 21.0)

    def test_unknown_range(self):
        with self.assertRaises(ValueError):
            self.diagnose("2h")


class Latency(DiagnosticsCase):
    def test_slow_internet_with_healthy_router_points_past_the_router(self):
        self.record(lambda i, ts: {GATEWAY: 3.0, "a": 180.0, "b": 190.0, "c": 185.0})
        result = self.diagnose()
        f = self.finding(result, "latency")
        self.assertEqual(f["severity"], "warning")
        self.assertEqual(f["scope"]["key"], "upstream")
        self.assertEqual(result["status"], "attention")
        self.assertTrue(f["causes"] and f["suggestions"] and f["evidence"])
        self.assertIsNotNone(f["when"])

    def test_upstream_does_not_single_out_the_provider(self):
        self.record(lambda i, ts: {GATEWAY: 3.0, "a": 180.0, "b": 190.0, "c": 185.0})
        f = self.finding(self.diagnose(), "latency")
        # O trecho "depois do roteador" inclui modem, cabeamento, operadora e a própria internet.
        self.assertIn("não distinguem", f["scope"]["explanation"])
        self.assertNotIn("culpa", (f["detected"] + f["scope"]["explanation"]).lower())

    def test_slow_router_points_to_the_local_network(self):
        self.record(lambda i, ts: {GATEWAY: 120.0, "a": 180.0, "b": 190.0, "c": 185.0})
        f = self.finding(self.diagnose(), "latency")
        self.assertEqual(f["scope"]["key"], "local")

    def test_without_router_data_the_origin_is_undetermined(self):
        self.record(lambda i, ts: {"a": 180.0, "b": 190.0, "c": 185.0})
        result = self.diagnose()
        f = self.finding(result, "latency")
        self.assertEqual(f["scope"]["key"], "undetermined")
        self.assertTrue(any("roteador não está sendo monitorado" in n.lower() for n in result["notes"]))

    def test_critical_above_the_critical_limit(self):
        self.record(lambda i, ts: {GATEWAY: 3.0, "a": 400.0, "b": 410.0, "c": 405.0})
        result = self.diagnose()
        self.assertEqual(self.finding(result, "latency")["severity"], "critical")
        self.assertEqual(result["status"], "problem")

    def test_one_slow_server_is_only_informative(self):
        self.record(lambda i, ts: {GATEWAY: 3.0, "a": 20.0, "b": 22.0, "c": 260.0})
        result = self.diagnose()
        f = self.finding(result, "latency_single")
        self.assertEqual((f["severity"], f["scope"]["key"]), ("info", "service"))
        self.assertIn("Quad9", f["detected"])
        self.assertEqual(result["status"], "ok")

    def test_latency_caused_by_our_own_speed_test_is_ignored(self):
        test_start, test_end = self.now - 1800_000, self.now - 1740_000

        def with_spike(i, ts):
            if test_start <= ts <= test_end:
                return {GATEWAY: 30.0, "a": 600.0, "b": 650.0, "c": 620.0}
            return healthy(i, ts)

        self.record(with_spike)
        self.storage.add_speedtest({"ts": test_start, "ended_ts": test_end, "status": "ok", "engine": "cloudflare",
                                    "download_mbps": 400.0, "upload_mbps": 300.0, "ping_ms": 20.0})
        result = self.diagnose()
        self.assertEqual([f["id"] for f in result["findings"] if f["indicator"] in ("Latência", "Jitter")], [])
        self.assertEqual(result["summary"]["excluded_speedtests"], 1)
        self.assertTrue(any("teste(s) de velocidade" in n for n in result["notes"]))

    def test_long_range_uses_minute_summaries(self):
        self.record(lambda i, ts: {GATEWAY: 3.0, "a": 180.0, "b": 190.0, "c": 185.0},
                    start=self.now - 3 * 3600 * 1000, end=self.now - 2 * 3600 * 1000)
        self.storage.aggregate_minutes(now=self.now)
        result = self.diagnose("24h")
        self.assertEqual(self.finding(result, "latency")["scope"]["key"], "upstream")


class PacketLoss(DiagnosticsCase):
    def test_loss_on_every_server_past_a_healthy_router(self):
        def lossy(i, ts):
            if i % 10 == 0:
                return {GATEWAY: 3.0, "a": None, "b": None, "c": None}
            return healthy(i, ts)

        self.record(lossy)
        result = self.diagnose()
        f = self.finding(result, "loss")
        self.assertEqual((f["severity"], f["scope"]["key"]), ("critical", "upstream"))
        self.assertEqual(result["findings"][0]["id"], "loss")        # o mais grave vem primeiro
        self.assertAlmostEqual(result["summary"]["loss_pct"], 10.0, delta=0.3)

    def test_loss_that_already_shows_at_the_router_is_local(self):
        def lossy(i, ts):
            if i % 10 == 0:
                return {GATEWAY: None, "a": None, "b": None, "c": None}
            return healthy(i, ts)

        self.record(lossy)
        self.assertEqual(self.finding(self.diagnose(), "loss")["scope"]["key"], "local")

    def test_loss_on_a_single_server_is_not_a_connection_problem(self):
        self.record(lambda i, ts: {GATEWAY: 3.0, "a": 20.0, "b": 22.0, "c": None if i % 5 == 0 else 21.0})
        result = self.diagnose()
        f = self.finding(result, "loss_single")
        self.assertEqual((f["severity"], f["scope"]["key"]), ("info", "service"))
        self.assertIn("Quad9", f["detected"])
        self.assertEqual([x["id"] for x in result["findings"] if x["id"] == "loss"], [])

    def test_server_that_never_answers_is_reported_and_left_out(self):
        self.record(lambda i, ts: {GATEWAY: 3.0, "a": 20.0, "b": 22.0, "c": None})
        result = self.diagnose()
        f = self.finding(result, "target_silent_c")
        self.assertEqual(f["severity"], "info")
        self.assertEqual(result["summary"]["loss_pct"], 0.0)


class Jitter(DiagnosticsCase):
    def test_oscillating_latency(self):
        def oscillating(i, ts):
            v = 10.0 if i % 2 else 90.0
            return {GATEWAY: 3.0, "a": v, "b": v, "c": v}

        self.record(oscillating)
        f = self.finding(self.diagnose(), "jitter")
        self.assertEqual((f["severity"], f["scope"]["key"]), ("warning", "upstream"))


class OutagesDiagnosis(DiagnosticsCase):
    def add_outage(self, minutes_ago, seconds, scope):
        start = self.now - minutes_ago * 60000
        oid = self.storage.open_outage(start, scope)
        self.storage.close_outage(oid, start + seconds * 1000)
        return start, start + seconds * 1000

    def record_with_outages(self, windows):
        def fn(i, ts):
            if any(a <= ts < b for a, b in windows):
                return {GATEWAY: 3.0, "a": None, "b": None, "c": None}
            return healthy(i, ts)
        self.record(fn)

    def test_single_short_outage_past_the_router(self):
        window = self.add_outage(30, 40, "wan")
        self.record_with_outages([window])
        result = self.diagnose()
        f = self.finding(result, "outages")
        self.assertEqual((f["severity"], f["scope"]["key"], f["title"]), ("warning", "upstream", "Queda de conexão"))
        self.assertEqual(f["when"]["episodes"], 1)
        self.assertEqual(self.check(result, "Disponibilidade")["status"], "warn")
        self.assertLess(result["summary"]["availability_pct"], 100.0)
        # A perda durante a queda não é contada de novo como "perda de pacotes".
        self.assertEqual([x["id"] for x in result["findings"] if x["id"] == "loss"], [])

    def test_recurrent_outages_are_critical(self):
        windows = [self.add_outage(m, 30, "wan") for m in (50, 35, 20)]
        self.record_with_outages(windows)
        result = self.diagnose()
        f = self.finding(result, "outages")
        self.assertEqual((f["severity"], f["title"]), ("critical", "Quedas de conexão"))
        self.assertEqual(result["status"], "problem")
        self.assertEqual(result["summary"]["outages"], 3)

    def test_outage_scope_follows_what_was_observed(self):
        for scope, expected in (("lan", "local"), ("link", "device"), ("unknown", "undetermined")):
            with self.subTest(scope=scope):
                self.storage.execute("DELETE FROM outages")
                self.storage.execute("DELETE FROM ping_samples")
                window = self.add_outage(30, 40, scope)
                self.record_with_outages([window])
                self.assertEqual(self.finding(self.diagnose(), "outages")["scope"]["key"], expected)


class DnsAndServices(DiagnosticsCase):
    def add_dns(self, system_ok, system_ms=20.0, reference_ms=15.0, count=20):
        for i in range(count):
            ts = self.start + i * 60000
            ok = system_ok(i)
            self.storage.add_dns(ts, [
                {"resolver": "192.168.1.1", "kind": "system", "hostname": "www.google.com",
                 "ms": system_ms if ok else None, "ok": ok, "error": None if ok else "sem resposta em 2000 ms"},
                {"resolver": "1.1.1.1", "kind": "reference", "hostname": "www.google.com", "ms": reference_ms,
                 "ok": True, "error": None}])

    def test_dns_failures_with_healthy_public_resolvers(self):
        self.record(healthy)
        self.add_dns(lambda i: i % 2 == 0)
        result = self.diagnose()
        f = self.finding(result, "dns_fail")
        self.assertEqual((f["severity"], f["scope"]["key"]), ("critical", "dns"))
        self.assertIn("resolvedores públicos responderam normalmente", f["scope"]["explanation"])
        self.assertIn("sem resposta", f["when"]["text"])

    def test_slow_dns(self):
        self.record(healthy)
        self.add_dns(lambda i: True, system_ms=350.0)
        f = self.finding(self.diagnose(), "dns_slow")
        self.assertEqual(f["severity"], "warning")

    def test_faster_public_dns_is_only_a_suggestion(self):
        self.record(healthy)
        self.add_dns(lambda i: True, system_ms=90.0, reference_ms=12.0)
        f = self.finding(self.diagnose(), "dns_compare")
        self.assertEqual(f["severity"], "info")

    def test_one_failing_service_is_not_blamed_on_the_connection(self):
        self.record(healthy)
        for i in range(10):
            self.storage.add_http(self.start + i * 60000, [
                {"target": "https://www.google.com/generate_204", "ms": 80.0, "status": 204, "ok": True},
                {"target": "https://github.com/robots.txt", "ms": None, "status": None, "ok": i % 2 == 0,
                 "error": "tempo esgotado"}])
        result = self.diagnose()
        f = self.finding(result, "service_down")
        self.assertEqual((f["severity"], f["scope"]["key"]), ("info", "service"))
        self.assertIn("GitHub", f["title"])


class Speed(DiagnosticsCase):
    def add_test(self, down, up, iface_kind, tx_rate=None, minutes_ago=20, **extra):
        ts = self.now - minutes_ago * 60000
        row = {"ts": ts, "ended_ts": ts + 20000, "status": "ok", "engine": "cloudflare", "download_mbps": down,
               "upload_mbps": up, "ping_ms": 18.0, "iface_kind": iface_kind,
               "detail": {"wifi": {"tx_rate": tx_rate} if tx_rate else None}}
        row.update(extra)
        self.storage.add_speedtest(row)

    def test_without_a_plan_nothing_is_called_slow(self):
        self.record(healthy)
        self.add_test(50.0, 20.0, "wifi")
        result = self.diagnose()
        self.assertEqual([f["id"] for f in result["findings"]], [])
        self.assertTrue(any("velocidade contratada" in n for n in result["notes"]))

    def test_slow_over_wifi_points_to_wifi_before_the_provider(self):
        self.settings.update({"speedtest": {"plan_download_mbps": 500, "plan_upload_mbps": 250}})
        self.record(healthy)
        self.add_test(150.0, 200.0, "wifi", tx_rate=300.0)
        f = self.finding(self.diagnose(), "speed_low")
        self.assertEqual(f["scope"]["key"], "local")
        self.assertIn("Wi-Fi é o gargalo provável", f["scope"]["explanation"])
        self.assertTrue(any("cabo" in s for s in f["suggestions"]))

    def test_slow_over_cable_stays_undetermined(self):
        self.settings.update({"speedtest": {"plan_download_mbps": 500}})
        self.record(healthy)
        self.add_test(150.0, 200.0, "ethernet")
        f = self.finding(self.diagnose(), "speed_low")
        self.assertEqual(f["scope"]["key"], "undetermined")
        # A operadora aparece como uma das causas possíveis, nunca como conclusão.
        self.assertGreater(len(f["causes"]), 1)

    def test_speed_within_the_plan(self):
        self.settings.update({"speedtest": {"plan_download_mbps": 500}})
        self.record(healthy)
        self.add_test(470.0, 300.0, "ethernet")
        result = self.diagnose()
        self.assertEqual(result["findings"], [])
        self.assertEqual(self.check(result, "Velocidade")["status"], "ok")

    def test_latency_under_load(self):
        self.record(healthy)
        self.add_test(470.0, 300.0, "ethernet", loaded_ping_down_ms=260.0, loaded_ping_up_ms=90.0)
        f = self.finding(self.diagnose(), "bufferbloat")
        self.assertEqual(f["severity"], "info")

    def test_weak_wifi_signal(self):
        self.record(healthy)
        for i in range(10):
            self.storage.add_wifi(self.start + i * 60000, -78, -92, 120.0, 6)
        f = self.finding(self.diagnose(), "wifi_weak")
        self.assertEqual((f["severity"], f["scope"]["key"]), ("warning", "local"))


if __name__ == "__main__":
    unittest.main()

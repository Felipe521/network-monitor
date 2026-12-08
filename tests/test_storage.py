"""Banco local: gravação, consolidação por minuto, histórico, retenção e persistência."""

import unittest

from netmon.storage import GATEWAY, INTERNET, Storage, now_ms, range_window

from .helpers import TempDbCase, insert_ping

MIN = 60_000


def minute_floor(ts):
    return ts // MIN * MIN


class RangeWindow(unittest.TestCase):
    def test_window_is_aligned_to_the_bucket(self):
        frm, to, bucket = range_window("15m", now=1_700_000_003_210)
        self.assertEqual(bucket, 5000)
        self.assertEqual(to % bucket, 0)
        self.assertEqual(to - frm, 15 * 60 * 1000)
        self.assertGreater(to, 1_700_000_003_210)

    def test_unknown_range(self):
        with self.assertRaises(ValueError):
            range_window("2h")


class PingData(TempDbCase):
    def test_cycle_round_trip_and_flag(self):
        now = now_ms()
        self.storage.add_ping_cycle(now - 4000, {GATEWAY: 3.1, "1.1.1.1": 20.456, INTERNET: 20.456})
        self.storage.add_ping_cycle(now - 2000, {GATEWAY: 3.0, "1.1.1.1": None, INTERNET: None}, flag=1)
        cycles = self.storage.recent_samples(60, now)["cycles"]
        self.assertEqual([c["ts"] for c in cycles], [now - 4000, now - 2000])
        self.assertEqual(cycles[0]["rtt"]["1.1.1.1"], 20.46)
        self.assertFalse(cycles[0]["flagged"])
        self.assertIsNone(cycles[1]["rtt"]["1.1.1.1"])
        self.assertTrue(cycles[1]["flagged"])
        self.assertEqual(self.storage.last_ping_ts(), now - 2000)

    def test_data_survives_closing_and_reopening(self):
        now = now_ms()
        self.storage.add_ping_cycle(now - 1000, {INTERNET: 18.0})
        self.storage.add_event(now, "offline", "critical", "Internet fora do ar", "teste")
        self.reopen()
        self.assertEqual(len(self.storage.recent_samples(60, now)["cycles"]), 1)
        self.assertEqual(self.storage.events()[0]["title"], "Internet fora do ar")

    def test_minute_aggregation_is_correct_and_idempotent(self):
        base = minute_floor(now_ms()) - 10 * MIN
        rows = []
        for m in range(3):                         # 3 minutos completos, 12 amostras cada
            for i in range(12):
                rtt = None if (m == 1 and i < 3) else 20.0 + i
                rows.append((base + m * MIN + i * 5000, INTERNET, rtt, 0))
        insert_ping(self.storage, rows)
        self.assertEqual(self.storage.aggregate_minutes(now=base + 3 * MIN + 5000), 3)
        minutes = self.storage.query("SELECT * FROM ping_minute ORDER BY ts")
        self.assertEqual(len(minutes), 3)
        self.assertEqual((minutes[0]["sent"], minutes[0]["recv"]), (12, 12))
        self.assertAlmostEqual(minutes[0]["avg"], 25.5)
        self.assertEqual((minutes[0]["min"], minutes[0]["max"]), (20.0, 31.0))
        self.assertAlmostEqual(minutes[0]["jitter"], 1.0)
        self.assertEqual((minutes[1]["sent"], minutes[1]["recv"]), (12, 9))
        # Rodar de novo não duplica nem refaz nada.
        self.assertEqual(self.storage.aggregate_minutes(now=base + 3 * MIN + 5000), 0)
        self.assertEqual(len(self.storage.query("SELECT * FROM ping_minute")), 3)

    def test_aggregation_resumes_after_restart(self):
        base = minute_floor(now_ms()) - 10 * MIN
        insert_ping(self.storage, [(base + i * 5000, INTERNET, 20.0, 0) for i in range(12)])
        self.storage.aggregate_minutes(now=base + MIN + 1000)
        self.reopen()
        insert_ping(self.storage, [(base + 2 * MIN + i * 5000, INTERNET, 30.0, 0) for i in range(12)])
        self.assertEqual(self.storage.aggregate_minutes(now=base + 3 * MIN + 1000), 1)
        self.assertEqual(len(self.storage.query("SELECT * FROM ping_minute")), 2)

    def test_current_minute_is_never_consolidated_early(self):
        now = now_ms()
        insert_ping(self.storage, [(now - 1000, INTERNET, 20.0, 0)])
        self.assertEqual(self.storage.aggregate_minutes(now=now), 0)

    def test_history_shows_gaps_as_none_never_zero(self):
        now = minute_floor(now_ms())
        rows = [(now - 60_000 + i * 1000, INTERNET, 20.0 if i % 5 else None, 0) for i in range(10)]
        insert_ping(self.storage, rows)
        hist = self.storage.ping_history("15m", now)
        series = hist["targets"][INTERNET]
        self.assertEqual(len(hist["t"]), 180)
        self.assertEqual(len(series["avg"]), 180)
        filled = [i for i, v in enumerate(series["sent"]) if v is not None]
        self.assertEqual(len(filled), 2)           # 10 s de dados em buckets de 5 s
        self.assertEqual(series["avg"][filled[0]], 20.0)
        self.assertEqual(series["loss"][filled[0]], 20.0)
        empty = [v for i, v in enumerate(series["avg"]) if i not in filled]
        self.assertTrue(all(v is None for v in empty))

    def test_long_ranges_read_the_minute_table(self):
        now = minute_floor(now_ms())
        # Alinhado ao bloco de 5 minutos do gráfico de 24 h, para que os dois minutos de
        # amostras caiam sempre no mesmo bloco, seja qual for a hora em que o teste roda.
        base = (now - 2 * 3600 * 1000) // (5 * MIN) * (5 * MIN)
        insert_ping(self.storage, [(base + i * 5000, INTERNET, 40.0, 0) for i in range(24)])
        self.storage.aggregate_minutes(now=now)
        hist = self.storage.ping_history("24h", now)
        values = [v for v in hist["targets"][INTERNET]["avg"] if v is not None]
        self.assertEqual(values, [40.0])
        self.assertEqual(sum(v for v in hist["targets"][INTERNET]["sent"] if v), 24)

    def test_summary_ignores_flagged_samples_and_excluded_windows(self):
        now = now_ms()
        base = now - 10 * MIN
        rows = [(base + i * 1000, INTERNET, 20.0, 0) for i in range(60)]
        rows += [(base + 60_000 + i * 1000, INTERNET, 500.0, 1) for i in range(30)]       # teste de velocidade
        rows += [(base + 120_000 + i * 1000, INTERNET, 300.0, 0) for i in range(30)]      # janela excluída
        insert_ping(self.storage, rows)
        everything = self.storage.ping_summary(base, now)[INTERNET]
        self.assertEqual(everything["sent"], 90)
        self.assertEqual(everything["source"], "amostras")
        clean = self.storage.ping_summary(base, now, exclude=[(base + 120_000, base + 150_000)])[INTERNET]
        self.assertEqual(clean["sent"], 60)
        self.assertEqual((clean["avg"], clean["max"], clean["p95"], clean["loss"]), (20.0, 20.0, 20.0, 0.0))

    def test_loaded_latency_reads_the_test_window(self):
        insert_ping(self.storage, [(1000, INTERNET, 20.0, 0), (2000, INTERNET, 80.0, 1), (3000, INTERNET, 100.0, 1)])
        self.assertEqual(self.storage.loaded_latency(2000, 3000), 90.0)
        self.assertIsNone(self.storage.loaded_latency(5000, 6000))


class Outages(TempDbCase):
    def test_open_close_and_duration(self):
        now = now_ms()
        oid = self.storage.open_outage(now - 90_000, "wan", "detalhe")
        ongoing = self.storage.outages()[0]
        self.assertTrue(ongoing["ongoing"])
        self.storage.close_outage(oid, now - 30_000)
        done = self.storage.outages()[0]
        self.assertFalse(done["ongoing"])
        self.assertEqual(done["duration_s"], 60.0)
        self.assertEqual(done["scope"], "wan")

    def test_outage_left_open_ends_at_the_last_measurement(self):
        now = now_ms()
        self.storage.open_outage(now - 300_000, "wan")
        self.storage.add_ping_cycle(now - 200_000, {INTERNET: None})
        self.reopen()
        self.assertEqual(self.storage.close_dangling_outages(), 1)
        outage = self.storage.outages()[0]
        self.assertEqual(outage["end_ts"], now - 200_000)
        self.assertIn("fim estimado", outage["detail"])
        self.assertEqual(self.storage.close_dangling_outages(), 0)

    def test_buckets_count_and_sum_durations(self):
        now = minute_floor(now_ms())
        for offset, length in ((50, 20), (40, 40)):
            oid = self.storage.open_outage(now - offset * MIN, "wan")
            self.storage.close_outage(oid, now - offset * MIN + length * 1000)
        buckets = self.storage.outage_buckets("1h", now)
        self.assertEqual(sum(buckets["count"]), 2)
        self.assertEqual(sum(buckets["duration_s"]), 60.0)
        self.assertEqual(len(buckets["t"]), len(buckets["count"]))


class EventsAndTests(TempDbCase):
    def test_events_filter_and_json_payload(self):
        now = now_ms()
        self.storage.add_event(now - 2000, "latency", "warning", "Latência elevada", "150 ms", {"value": 150})
        self.storage.add_event(now - 1000, "offline", "critical", "Internet fora do ar", notified=True)
        events = self.storage.events()
        self.assertEqual([e["kind"] for e in events], ["offline", "latency"])
        self.assertTrue(events[0]["notified"])
        self.assertEqual(events[1]["data"], {"value": 150})
        self.assertEqual(len(self.storage.events(kinds=["latency"])), 1)
        self.storage.clear_events()
        self.assertEqual(self.storage.events(), [])

    def test_speedtest_round_trip(self):
        now = now_ms()
        self.storage.add_speedtest({"ts": now - 600_000, "ended_ts": now - 590_000, "status": "failed",
                                    "engine": "cloudflare", "error": "sem rede"})
        tid = self.storage.add_speedtest({
            "ts": now - 1000, "ended_ts": now, "status": "ok", "engine": "cloudflare", "server": "Cloudflare — GRU",
            "trigger": "manual", "download_mbps": 480.5, "upload_mbps": 350.2, "ping_ms": 18.0, "jitter_ms": 1.2,
            "detail": {"series": {"download": [[0.2, 100.0]]}, "warnings": []}})
        last = self.storage.last_speedtest()
        self.assertEqual(last["id"], tid)
        self.assertEqual(last["detail"]["series"]["download"], [[0.2, 100.0]])
        self.assertEqual(self.storage.last_speedtest(only_ok=True)["download_mbps"], 480.5)
        failed = self.storage.speedtests()[1]
        self.assertIsNone(failed["download_mbps"])           # falha não vira número
        self.assertEqual(self.storage.speedtest_windows(now - 2000, now + 1), [(now - 1000, now)])
        self.storage.delete_speedtest(tid)
        self.assertEqual(self.storage.last_speedtest()["status"], "failed")


class Devices(TempDbCase):
    def test_upsert_by_mac_keeps_one_row_and_the_label(self):
        dev = {"mac": "aa:bb:cc:00:11:22", "ip": "192.168.1.10", "hostname": "tv", "status": "online",
               "network": "192.168.1.0/24"}
        self.storage.upsert_device(dev, 1000)
        device_id = self.storage.devices()[0]["id"]
        self.assertTrue(self.storage.set_device_label(device_id, "TV da sala"))
        self.storage.upsert_device(dict(dev, ip="192.168.1.55", hostname=None), 2000)
        devices = self.storage.devices()
        self.assertEqual(len(devices), 1)
        self.assertEqual((devices[0]["ip"], devices[0]["hostname"], devices[0]["label"]),
                         ("192.168.1.55", "tv", "TV da sala"))
        self.assertEqual((devices[0]["first_seen"], devices[0]["last_seen"]), (1000, 2000))

    def test_ip_only_record_is_merged_when_the_mac_appears(self):
        net = "192.168.1.0/24"
        self.storage.upsert_device({"mac": None, "ip": "192.168.1.7", "status": "online", "network": net}, 1000)
        self.storage.upsert_device({"mac": "aa:bb:cc:00:11:22", "ip": "192.168.1.7", "status": "online",
                                    "network": net}, 2000)
        devices = self.storage.devices()
        self.assertEqual(len(devices), 1)
        self.assertEqual(devices[0]["mac"], "aa:bb:cc:00:11:22")

    def test_mark_offline_and_delete(self):
        net = "192.168.1.0/24"
        self.storage.upsert_device({"mac": "aa:bb:cc:00:11:22", "ip": "192.168.1.7", "status": "online",
                                    "rtt": 2.0, "network": net}, 1000)
        self.storage.mark_devices_offline(net, seen_before=5000)
        device = self.storage.devices()[0]
        self.assertEqual((device["status"], device["rtt"]), ("offline", None))
        self.assertTrue(self.storage.delete_device(device["id"]))
        self.assertFalse(self.storage.delete_device(device["id"]))


class Retention(TempDbCase):
    def test_purge_respects_both_limits(self):
        now = now_ms()
        hour, day = 3600 * 1000, 86400 * 1000
        insert_ping(self.storage, [(now - 50 * hour, INTERNET, 20.0, 0), (now - 10 * hour, INTERNET, 20.0, 0)])
        self.storage.add_event(now - 40 * day, "latency", "warning", "antigo")
        self.storage.add_event(now - 2 * day, "latency", "warning", "recente")
        old = self.storage.open_outage(now - 45 * day, "wan")
        self.storage.close_outage(old, now - 45 * day + 60_000)
        self.storage.open_outage(now - 1000, "wan")
        removed = self.storage.purge(raw_hours=48, history_days=30, now=now)
        self.assertEqual(removed["ping_samples"], 1)
        self.assertEqual(removed["events"], 1)
        self.assertEqual(removed["outages"], 1)
        self.assertEqual(self.storage.query("SELECT COUNT(*) AS n FROM ping_samples")[0]["n"], 1)
        self.assertEqual([e["title"] for e in self.storage.events()], ["recente"])
        self.assertEqual(len(self.storage.outages()), 1)

    def test_settings_and_meta_tables(self):
        self.storage.set_setting("k", "v1")
        self.storage.set_setting("k", "v2")
        self.assertEqual(self.storage.get_setting("k"), "v2")
        self.assertIsNone(self.storage.get_setting("ausente"))
        self.assertEqual(self.storage.get_meta("ausente", "padrão"), "padrão")
        self.assertEqual(self.storage.get_meta("schema_version"), "1")

    def test_db_stats(self):
        self.storage.add_ping_cycle(now_ms(), {INTERNET: 20.0})
        stats = self.storage.db_stats()
        self.assertEqual(stats["rows"]["ping_samples"], 1)
        self.assertGreater(stats["size_bytes"], 0)
        self.assertIsNotNone(stats["first_ts"])

    def test_close_is_safe_to_call_twice(self):
        extra = Storage(str(self.tmp / "outro.db"))
        extra.close()
        extra.close()


if __name__ == "__main__":
    unittest.main()

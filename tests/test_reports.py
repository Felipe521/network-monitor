"""Relatório do período e exportação em CSV."""

import csv
import io
import json
import unittest

from netmon import reports
from netmon.storage import GATEWAY, INTERNET, now_ms

from .helpers import TempDbCase, insert_ping

NAMES = {GATEWAY: {"name": "Roteador"}, "1.1.1.1": {"name": "Cloudflare"}}


def parse(text):
    return list(csv.reader(io.StringIO(text.lstrip("﻿")), delimiter=";" if text.count(";") > text.count(",") else ","))


class Reports(TempDbCase):
    def setUp(self):
        super().setUp()
        self.now = now_ms() // 60000 * 60000
        rows = []
        for i in range(120):
            ts = self.now - 600_000 + i * 5000
            lost = i % 20 == 0
            rows += [(ts, GATEWAY, 3.0, 0), (ts, "1.1.1.1", None if lost else 20.0, 0),
                     (ts, INTERNET, None if lost else 20.0, 0)]
        insert_ping(self.storage, rows)
        oid = self.storage.open_outage(self.now - 300_000, "wan", "detalhe")
        self.storage.close_outage(oid, self.now - 240_000)
        self.storage.add_speedtest({"ts": self.now - 120_000, "ended_ts": self.now - 100_000, "status": "ok",
                                    "engine": "cloudflare", "server": "Cloudflare — GRU", "trigger": "manual",
                                    "download_mbps": 480.0, "upload_mbps": 350.0, "ping_ms": 18.0})
        self.storage.add_speedtest({"ts": self.now - 60_000, "ended_ts": self.now - 59_000, "status": "failed",
                                    "engine": "cloudflare", "trigger": "auto", "error": "sem rede"})
        self.storage.add_event(self.now - 300_000, "offline", "critical", "Internet fora do ar", "x", notified=True)

    def test_report_is_serializable_and_consistent(self):
        report = reports.build_report(self.storage, self.settings, "1h", NAMES, now=self.now)
        json.dumps(report)
        self.assertEqual(report["speedtests"]["count"], 2)
        self.assertEqual(report["speedtests"]["ok"], 1)
        self.assertEqual(report["excluded_speedtest_windows"], 2)
        self.assertIsNotNone(report["loss_pct"])

    def test_latency_csv_has_one_row_per_measured_bucket(self):
        filename, text = reports.export_csv(self.storage, "latency", "1h", NAMES, now=self.now)
        self.assertTrue(filename.startswith("network-monitor-latency-1h-"))
        rows = parse(text)
        self.assertEqual(rows[0][:4], ["horario", "internet_latencia_ms", "internet_perda_pct", "internet_jitter_ms"])
        self.assertIn("Roteador_latencia_ms", rows[0])
        self.assertIn("Cloudflare_latencia_ms", rows[0])
        self.assertEqual(len(rows) - 1, 40)                 # 10 min de dados em buckets de 15 s

    def test_speedtest_csv_keeps_failures_without_numbers(self):
        _, text = reports.export_csv(self.storage, "speedtests", "1h", now=self.now)
        rows = parse(text)
        header = rows[0]
        ok, failed = rows[1], rows[2]
        self.assertEqual(ok[header.index("situacao")], "ok")
        self.assertEqual(failed[header.index("situacao")], "failed")
        self.assertEqual(failed[header.index("download_mbps")], "")
        self.assertEqual(failed[header.index("erro")], "sem rede")

    def test_outage_and_event_csv(self):
        _, text = reports.export_csv(self.storage, "outages", "1h", now=self.now)
        rows = parse(text)
        self.assertEqual(len(rows), 2)
        self.assertIn("wan", rows[1])
        _, text = reports.export_csv(self.storage, "events", "1h", now=self.now)
        self.assertEqual(len(parse(text)), 2)

    def test_unknown_kind_or_range(self):
        with self.assertRaises(ValueError):
            reports.export_csv(self.storage, "senhas", "1h")
        with self.assertRaises(ValueError):
            reports.export_csv(self.storage, "latency", "2h")
        with self.assertRaises(ValueError):
            reports.build_report(self.storage, self.settings, "2h")


if __name__ == "__main__":
    unittest.main()

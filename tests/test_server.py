"""API HTTP local: rotas, validação e as proteções contra acesso de outros sites."""

import http.client
import json
import shutil
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

from netmon.app import App
from netmon.server import create_server
from netmon.storage import INTERNET, now_ms

MARK = {"X-Requested-With": "netmon"}


class ApiCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="netmon-teste-"))
        cls.app = App(data_dir=cls.tmp, port=0, open_browser=False)
        cls.app.notifier = lambda *a: True
        cls.app.build()                                   # monta tudo, sem iniciar as coletas
        cls.app.engine.netinfo = {"interface": "en0", "local_ip": "192.168.1.6", "prefix": 24,
                                  "gateway": "192.168.1.1", "kind": "ethernet", "dns": []}
        cls.server = create_server(cls.app, 0)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.app.stopping.set()
        cls.server.shutdown()
        cls.server.server_close()
        cls.app.engine.pinger.close()
        cls.app.storage.close()
        shutil.rmtree(str(cls.tmp), ignore_errors=True)

    def request(self, method, path, body=None, headers=None, raw_body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = dict(headers or {})
        data = raw_body
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers.setdefault("Content-Type", "application/json")
        try:
            conn.request(method, path, body=data, headers=headers)
            resp = conn.getresponse()
            payload = resp.read()
            content_type = resp.getheader("Content-Type") or ""
            parsed = json.loads(payload) if content_type.startswith("application/json") else payload.decode("utf-8")
            return resp.status, parsed, resp
        finally:
            conn.close()

    def get(self, path, **kw):
        return self.request("GET", path, **kw)


class StaticFiles(ApiCase):
    def test_interface_is_served_with_security_headers(self):
        status, body, resp = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn("Network Monitor", body)
        self.assertTrue(resp.getheader("Content-Type").startswith("text/html"))
        self.assertIn("default-src 'self'", resp.getheader("Content-Security-Policy"))
        self.assertIn("frame-ancestors 'none'", resp.getheader("Content-Security-Policy"))
        self.assertEqual(resp.getheader("X-Content-Type-Options"), "nosniff")

    def test_assets(self):
        for path, kind in (("/js/app.js", "text/javascript"), ("/css/app.css", "text/css"),
                           ("/favicon.svg", "image/svg+xml")):
            status, _, resp = self.get(path)
            self.assertEqual(status, 200, path)
            self.assertTrue(resp.getheader("Content-Type").startswith(kind), path)

    def test_files_outside_the_web_folder_are_not_served(self):
        for path in ("/../netmon/app.py", "/js/../../netmon/__init__.py", "/%2e%2e/netmon/app.py",
                     "/../data/netmon.db", "/nao-existe.js"):
            status, _, _ = self.get(path)
            self.assertEqual(status, 404, path)

    def test_static_paths_are_read_only(self):
        status, _, _ = self.request("POST", "/index.html", body={}, headers=MARK)
        self.assertEqual(status, 405)


class Reads(ApiCase):
    def test_state_before_any_measurement_invents_nothing(self):
        status, state, _ = self.get("/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(state["connection"]["state"], "unknown")
        self.assertFalse(state["app"]["monitoring"])
        self.assertIsNone(state["speedtest"]["last"])
        self.assertIsNone(state["traffic"]["rx_bps"])
        self.assertEqual(state["targets"]["gw"]["host"], "192.168.1.1")

    def test_history_and_live_shapes(self):
        ts = now_ms() - 5000
        self.app.storage.add_ping_cycle(ts, {"gw": 3.0, "1.1.1.1": 20.0, INTERNET: 20.0})
        status, hist, _ = self.get("/api/history?range=15m")
        self.assertEqual(status, 200)
        self.assertEqual(len(hist["ping"]["t"]), 180)
        self.assertIn(INTERNET, hist["ping"]["targets"])
        for key in ("dns", "http", "traffic", "wifi", "speedtests", "outages", "outage_buckets"):
            self.assertIn(key, hist)
        status, live, _ = self.get("/api/live?seconds=60")
        self.assertEqual(status, 200)
        mine = next(c for c in live["cycles"] if c["ts"] == ts)
        self.assertEqual(mine["rtt"]["1.1.1.1"], 20.0)
        self.assertIn("gw", live["targets"])

    def test_invalid_parameters_are_refused(self):
        self.assertEqual(self.get("/api/history?range=2h")[0], 400)
        self.assertEqual(self.get("/api/live?seconds=abc")[0], 400)
        self.assertEqual(self.get("/api/export?kind=senhas&range=1h")[0], 400)
        status, body, _ = self.get("/api/nada")
        self.assertEqual((status, body), (404, {"error": "Endpoint não encontrado."}))

    def test_diagnostics_without_data(self):
        status, diag, _ = self.get("/api/diagnostics?range=24h")
        self.assertEqual(status, 200)
        self.assertIn(diag["status"], ("insufficient", "ok"))

    def test_report_and_system(self):
        self.assertEqual(self.get("/api/report?range=24h")[0], 200)
        status, system, _ = self.get("/api/system")
        self.assertEqual(status, 200)
        self.assertEqual(system["database"]["rows"]["speedtests"], 0)
        self.assertFalse(system["oui"]["installed"])

    def test_csv_export(self):
        self.app.storage.add_ping_cycle(now_ms() - 3000, {"gw": 3.0, INTERNET: 20.0})
        status, text, resp = self.get("/api/export?kind=latency&range=15m")
        self.assertEqual(status, 200)
        self.assertTrue(resp.getheader("Content-Type").startswith("text/csv"))
        self.assertIn("attachment", resp.getheader("Content-Disposition"))
        lines = text.strip().splitlines()
        self.assertTrue(lines[0].lstrip("﻿").startswith("horario"))
        self.assertGreaterEqual(len(lines), 2)

    def test_event_stream_greets_and_delivers(self):
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        try:
            sock.sendall(("GET /api/stream HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n\r\n" % self.port).encode())
            deadline = time.monotonic() + 5
            data = b""
            while b"event: hello" not in data and time.monotonic() < deadline:
                data += sock.recv(4096)
            self.assertIn(b"text/event-stream", data)
            self.assertIn(b"event: hello", data)
            self.app.bus.publish("tick", {"state": "online"})
            while b"event: tick" not in data and time.monotonic() < deadline:
                data += sock.recv(4096)
            self.assertIn(b'data: {"state":"online"}', data)
        finally:
            sock.close()


class Protection(ApiCase):
    def test_foreign_host_header_is_refused(self):
        # Defesa contra DNS rebinding: só atende pelo endereço local.
        status, body, _ = self.get("/api/state", headers={"Host": "evil.example"})
        self.assertEqual(status, 403)
        self.assertEqual(self.get("/", headers={"Host": "evil.example:%d" % self.port})[0], 403)
        self.assertEqual(self.get("/api/state", headers={"Host": "localhost:%d" % self.port})[0], 200)

    def test_changes_need_the_interface_marker_or_a_local_origin(self):
        body = {"active": False}
        self.assertEqual(self.request("POST", "/api/monitor", body=body)[0], 403)
        self.assertEqual(self.request("POST", "/api/monitor", body=body,
                                      headers={"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.request("POST", "/api/monitor", body=body,
                                      headers=dict(MARK, Origin="https://evil.example"))[0], 403)
        self.assertEqual(self.request("POST", "/api/monitor", body=body, headers=MARK)[0], 200)
        self.assertEqual(self.request("POST", "/api/monitor", body=body,
                                      headers={"Origin": "http://127.0.0.1:%d" % self.port})[0], 200)

    def test_form_posts_from_other_sites_cannot_carry_a_body(self):
        status, _, _ = self.request("POST", "/api/monitor", raw_body=b"active=false",
                                    headers=dict(MARK, **{"Content-Type": "text/plain"}))
        self.assertEqual(status, 415)

    def test_malformed_and_oversized_bodies(self):
        status, _, _ = self.request("POST", "/api/monitor", raw_body=b"{nao json",
                                    headers=dict(MARK, **{"Content-Type": "application/json"}))
        self.assertEqual(status, 400)
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        try:
            sock.sendall(("PUT /api/settings HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nX-Requested-With: netmon\r\n"
                          "Content-Type: application/json\r\nContent-Length: 5000000\r\n\r\n" % self.port).encode())
            reply = sock.recv(4096)
            self.assertIn(b" 413 ", reply.split(b"\r\n")[0])
            self.assertIn(b"Connection: close", reply)
        finally:
            sock.close()

    def test_refused_request_does_not_poison_the_connection(self):
        # Corpo de uma requisição recusada não pode ser interpretado como a requisição seguinte.
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("POST", "/api/monitor", body=b"GET /api/state HTTP/1.1\r\n\r\n",
                         headers={"Content-Type": "text/plain", "Origin": "https://evil.example"})
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 403)
            self.assertEqual(resp.getheader("Connection"), "close")
        finally:
            conn.close()

    def test_monitor_endpoint_validates_its_input(self):
        self.assertEqual(self.request("POST", "/api/monitor", body={"active": "sim"}, headers=MARK)[0], 400)


class SettingsApi(ApiCase):
    def tearDown(self):
        self.request("POST", "/api/settings/reset", headers=MARK)

    def test_read_includes_defaults(self):
        status, data, _ = self.get("/api/settings")
        self.assertEqual(status, 200)
        self.assertEqual(data["settings"]["monitor"]["ping_interval_s"], 2)
        self.assertIn("thresholds", data["defaults"])

    def test_valid_change_is_applied_and_persisted(self):
        status, data, _ = self.request("PUT", "/api/settings", body={"monitor": {"ping_interval_s": 5}}, headers=MARK)
        self.assertEqual(status, 200)
        self.assertEqual(data["settings"]["monitor"]["ping_interval_s"], 5)
        self.assertEqual(self.app.settings.get("monitor.ping_interval_s"), 5)
        self.assertIn('"ping_interval_s": 5', self.app.storage.get_setting("settings"))

    def test_invalid_change_is_refused_with_an_explanation(self):
        status, data, _ = self.request("PUT", "/api/settings", body={"monitor": {"ping_interval_s": 0}}, headers=MARK)
        self.assertEqual(status, 422)
        self.assertIn("entre 1 e 60", data["error"])
        self.assertEqual(self.app.settings.get("monitor.ping_interval_s"), 2)
        status, data, _ = self.request("PUT", "/api/settings", body={"segredo": 1}, headers=MARK)
        self.assertEqual(status, 422)
        self.assertEqual(self.request("PUT", "/api/settings", body=[1, 2], headers=MARK)[0], 400)

    def test_reset(self):
        self.request("PUT", "/api/settings", body={"alerts": {"cooldown_min": 45}}, headers=MARK)
        status, data, _ = self.request("POST", "/api/settings/reset", headers=MARK)
        self.assertEqual(status, 200)
        self.assertEqual(data["settings"]["alerts"]["cooldown_min"], 10)


class Actions(ApiCase):
    def test_events_can_be_listed_and_cleared(self):
        self.app.storage.add_event(now_ms(), "latency", "warning", "Latência elevada", "150 ms")
        status, data, _ = self.get("/api/events")
        self.assertEqual(status, 200)
        self.assertTrue(any(e["kind"] == "latency" for e in data["items"]))
        self.assertEqual(self.request("DELETE", "/api/events", headers=MARK)[0], 200)
        self.assertEqual(self.get("/api/events")[1]["items"], [])

    def test_speedtest_history_and_delete(self):
        tid = self.app.storage.add_speedtest({"ts": now_ms(), "status": "ok", "download_mbps": 100.0,
                                              "upload_mbps": 50.0, "engine": "cloudflare"})
        status, data, _ = self.get("/api/speedtests")
        self.assertEqual(status, 200)
        self.assertEqual(data["items"][0]["id"], tid)
        self.assertIn("plan", data)
        self.assertEqual(self.request("DELETE", "/api/speedtests/%d" % tid, headers=MARK)[0], 200)
        self.assertEqual(self.get("/api/speedtests")[1]["items"], [])
        self.assertEqual(self.request("DELETE", "/api/speedtests/abc", headers=MARK)[0], 404)

    def test_device_rename_and_forget(self):
        self.app.storage.upsert_device({"mac": "a4:91:b1:0c:0d:0e", "ip": "192.168.1.1", "status": "online",
                                        "role": "gateway", "network": "192.168.1.0/24"}, now_ms())
        status, data, _ = self.get("/api/devices")
        self.assertEqual(status, 200)
        device = data["items"][0]
        self.assertEqual(device["display_name"], "Roteador")
        self.assertEqual(device["vendor_note"], "Base de fabricantes não instalada")
        self.assertIsNone(device["vendor"])
        status, _, _ = self.request("PUT", "/api/devices/%d" % device["id"], body={"label": "Modem da sala"}, headers=MARK)
        self.assertEqual(status, 200)
        self.assertEqual(self.get("/api/devices")[1]["items"][0]["display_name"], "Modem da sala")
        self.assertEqual(self.request("DELETE", "/api/devices/%d" % device["id"], headers=MARK)[0], 200)
        self.assertEqual(self.request("DELETE", "/api/devices/%d" % device["id"], headers=MARK)[0], 404)

    def test_notification_test_uses_the_notifier(self):
        self.assertEqual(self.request("POST", "/api/notifications/test", headers=MARK)[0], 200)

    def test_shutdown_request_stops_the_app(self):
        self.assertFalse(self.app.stopping.is_set())
        try:
            status, data, _ = self.request("POST", "/api/shutdown", headers=MARK)
            self.assertEqual((status, data), (200, {"ok": True}))
            deadline = time.monotonic() + 3
            while not self.app.stopping.is_set() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(self.app.stopping.is_set())
        finally:
            self.app.stopping.clear()


if __name__ == "__main__":
    unittest.main()

"""Teste de velocidade: o motor mede contra um servidor local de vazão conhecida.

O servidor de mentira entrega e recebe dados a uma taxa fixa por conexão. Se o
motor informar um número diferente dessa taxa, a medição está errada — é assim
que se confere que o resultado não é estimado nem inventado.
"""

import json
import socket
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from netmon.monitor.alerts import AlertManager
from netmon.speedtest import runner as runner_module
from netmon.speedtest.apple import AppleSpeedTest, InterfaceMeter, PhaseTracker
from netmon.speedtest.cloudflare import (UP_BURST_S, Cancelled, CloudflareSpeedTest, RateLimited, SpeedTestError,
                                         steady_rate_mbps)
from netmon.speedtest.runner import SpeedTestRunner
from netmon.storage import now_ms

from .helpers import TempDbCase

CHUNK = 16384


class FakeSpeedServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, rate_bytes_s=1_250_000, mode="ok"):
        self.rate = rate_bytes_s          # por conexão; 1 250 000 B/s = 10 Mbps
        self.mode = mode
        super().__init__(("127.0.0.1", 0), FakeSpeedHandler)
        self.thread = threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def server_bind(self):
        # Buffers pequenos: o que o cliente "envia" tem de ser lido de fato, no ritmo do servidor.
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 65536)
        super().server_bind()

    def handle_error(self, request, client_address):
        pass                               # o cliente fecha as conexões no fim de cada fase

    @property
    def port(self):
        return self.server_address[1]

    def stop(self):
        self.shutdown()
        self.server_close()


class FakeSpeedHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _empty(self, status, headers=()):
        self.send_response(status)
        for key, value in headers:
            self.send_header(key, value)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if self.path.startswith("/cdn-cgi/trace"):
            body = b"ip=127.0.0.1\ncolo=GRU\nloc=BR\n"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        mode = self.server.mode
        if mode == "limited":
            self._empty(429, [("Retry-After", "1800")])
            return
        if mode == "broken":
            self._empty(500)
            return
        total = int(parse_qs(urlsplit(self.path).query)["bytes"][0])
        self.send_response(200)
        self.send_header("Content-Length", str(total))
        self.end_headers()
        block = b"\x00" * CHUNK
        step = CHUNK / float(self.server.rate)
        next_at = time.perf_counter()
        sent = 0
        while sent < total:
            self.wfile.write(block)
            sent += CHUNK
            next_at += step
            delay = next_at - time.perf_counter()
            if delay > 0:
                time.sleep(delay)

    def do_POST(self):
        remaining = int(self.headers.get("Content-Length") or 0)
        step = CHUNK / float(self.server.rate)
        next_at = time.perf_counter()
        while remaining > 0:
            data = self.rfile.read(min(CHUNK, remaining))
            if not data:
                return
            remaining -= len(data)
            next_at += step
            delay = next_at - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
        self._empty(200)


def closed_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class SteadyRate(unittest.TestCase):
    def test_rate_between_warmup_and_end(self):
        samples = [(0.0, 0), (1.0, 1_000_000), (2.0, 2_000_000), (3.0, 3_000_000)]
        self.assertEqual(steady_rate_mbps(samples, warmup_s=1.0), 8.0)

    def test_startup_burst_is_discarded(self):
        # 5 MB "entregues" de uma vez no início (buffers) não podem inflar a taxa.
        samples = [(0.2, 5_000_000), (1.0, 5_500_000), (2.0, 6_500_000), (3.0, 7_500_000)]
        self.assertEqual(steady_rate_mbps(samples, warmup_s=1.0), 8.0)

    def test_too_few_samples(self):
        self.assertIsNone(steady_rate_mbps([], 1.0))
        self.assertIsNone(steady_rate_mbps([(0.2, 100)], 1.0))

    def test_short_run_falls_back_to_the_whole_curve(self):
        self.assertEqual(steady_rate_mbps([(0.0, 0), (0.5, 500_000)], warmup_s=1.0), 8.0)


class EngineAgainstLocalServer(unittest.TestCase):
    def tearDown(self):
        if getattr(self, "server", None):
            self.server.stop()

    def engine(self, mode="ok", **kw):
        self.server = FakeSpeedServer(mode=mode)
        return CloudflareSpeedTest(host="127.0.0.1", port=self.server.port, use_tls=False, **kw)

    def test_measures_the_rate_the_server_really_delivers(self):
        updates = []
        result = self.engine(duration_s=1.6, connections=2, on_progress=updates.append).run()
        # 2 conexões × 10 Mbps = 20 Mbps em cada sentido.
        self.assertAlmostEqual(result["download_mbps"], 20.0, delta=4.0)
        self.assertAlmostEqual(result["upload_mbps"], 20.0, delta=7.0)
        self.assertEqual(result["engine"], "cloudflare")
        self.assertEqual(result["server"], "Cloudflare — São Paulo (GRU)")
        self.assertLess(result["ping_ms"], 50)
        self.assertIsNotNone(result["jitter_ms"])
        self.assertGreater(result["bytes_down"], 1_000_000)
        self.assertGreater(result["bytes_up"], 1_000_000)
        self.assertEqual(result["warnings"], [])
        for phase in ("download", "upload"):
            start, end = result["phases"][phase]
            self.assertLess(start, end)
            # Um ponto a cada 0,2 s; o upload só começa a contar após 0,5 s. Em máquina lenta
            # (CI) o sono do laço atrasa e cabem menos pontos: o que importa é haver curva.
            self.assertGreaterEqual(len(result["series"][phase]), 3)
        phases = [u["phase"] for u in updates]
        order = [p for i, p in enumerate(phases) if i == 0 or phases[i - 1] != p]
        self.assertEqual(order, ["preparing", "latency", "download", "upload"])
        live = [u for u in updates if u["phase"] == "download"]
        self.assertTrue(all("mbps" in u and "t" in u and 0 <= u["progress"] <= 1 for u in live))
        # Com uma única amostra ainda não existe vazão: o motor informa "sem valor", não zero.
        self.assertIsNone(live[0]["mbps"])
        self.assertTrue(all(u["mbps"] is not None for u in live[1:]))
        # No upload, o enchimento inicial dos buffers de envio não vira ponto da curva.
        up = [u for u in updates if u["phase"] == "upload"]
        self.assertTrue(all(u["mbps"] is None for u in up if u["t"] < UP_BURST_S))
        self.assertTrue(all(t >= UP_BURST_S for t, _ in result["series"]["upload"]))

    def test_rate_limit_is_reported_with_the_wait_time(self):
        with self.assertRaises(RateLimited) as ctx:
            self.engine(mode="limited", duration_s=1.0, connections=2).run()
        self.assertEqual(ctx.exception.retry_after_s, 1800)
        self.assertIn("30 min", str(ctx.exception))

    def test_failed_phase_is_an_error_not_a_zero(self):
        with self.assertRaises(SpeedTestError) as ctx:
            self.engine(mode="broken", duration_s=1.0, connections=2).run()
        self.assertIn("download falhou", str(ctx.exception))
        self.assertIn("HTTP 500", str(ctx.exception))

    def test_unreachable_server(self):
        test = CloudflareSpeedTest(host="127.0.0.1", port=closed_port(), use_tls=False, duration_s=1.0)
        with self.assertRaises(SpeedTestError) as ctx:
            test.run()
        self.assertIn("alcançar o servidor", str(ctx.exception))

    def test_cancel_stops_in_the_middle_of_a_phase(self):
        cancel = threading.Event()

        def on_progress(update):
            if update["phase"] == "download" and update.get("t", 0) >= 0.4:
                cancel.set()

        test = self.engine(duration_s=5.0, connections=2, on_progress=on_progress, cancel=cancel)
        started = time.monotonic()
        with self.assertRaises(Cancelled):
            test.run()
        self.assertLess(time.monotonic() - started, 4.0)


OK_RESULT = {"engine": "cloudflare", "server": "Cloudflare — São Paulo (GRU)", "meta": {"colo": "GRU"},
             "ping_ms": 18.0, "jitter_ms": 1.5, "download_mbps": 480.0, "upload_mbps": 350.0,
             "bytes_down": 300_000_000, "bytes_up": 200_000_000, "phases": {},
             "series": {"download": [[0.2, 470.0]], "upload": [[0.2, 340.0]]}, "warnings": [],
             "method": "4 conexões, 6 s por fase"}
APPLE_RESULT = dict(OK_RESULT, engine="apple", server="Apple — sao1.aaplimg.com", jitter_ms=None,
                    series={"download": [], "upload": []}, method="modo sequencial (download e depois upload)")


def fake_test(result=None, error=None, calls=None):
    class Fake:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def run(self):
            if calls is not None:
                calls.append(self.kwargs)
            self.kwargs["on_progress"]({"phase": "download", "progress": 0.5, "mbps": 100.0, "t": 1.0})
            if error is not None:
                raise error
            return dict(result)
    return Fake


NQ_JSON = {"dl_throughput": 461_460_000, "ul_throughput": 352_960_000, "base_rtt": 23.8,
           "dl_bytes_transferred": 375_233_901, "ul_bytes_transferred": 606_076_928,
           "test_endpoint": "brsao4-edge-bx-021.aaplimg.com", "responsiveness": 1500, "interface_name": "en0"}


class FakeCounters:
    """Contadores de bytes de uma interface que primeiro recebe e depois envia, a taxas conhecidas."""

    def __init__(self, down_mbps, up_mbps, switch_s, idle_s=0.3):
        self.start = time.monotonic()
        self.down, self.up, self.switch, self.idle = down_mbps * 1e6 / 8, up_mbps * 1e6 / 8, switch_s, idle_s

    def __call__(self, iface):
        t = time.monotonic() - self.start
        down_t = min(max(t - self.idle, 0.0), self.switch - self.idle)
        up_t = max(t - self.switch, 0.0)
        rx = int(down_t * self.down + up_t * self.up * 0.02)   # ACKs do upload
        tx = int(up_t * self.up + down_t * self.down * 0.02)   # ACKs do download
        return rx, tx


class AppleLiveProgress(unittest.TestCase):
    def test_meter_reads_the_rate_from_counter_deltas(self):
        readings = iter([(0, 0), (12_500_000, 250_000), (25_000_000, 500_000)])
        meter = InterfaceMeter("en0", lambda _i: next(readings))
        self.assertIsNone(meter.sample(10.0))            # uma leitura ainda não é vazão
        down, up = meter.sample(11.0)
        self.assertAlmostEqual(down, 100.0)              # 12,5 MB em 1 s = 100 Mbps
        self.assertAlmostEqual(up, 2.0)
        down, _ = meter.sample(12.0)
        self.assertAlmostEqual(down, 100.0)

    def test_meter_restarts_when_the_counter_resets(self):
        readings = iter([(5_000_000_000_000, 0), (1000, 0), (1000 + 12_500_000, 0)])
        meter = InterfaceMeter("en0", lambda _i: next(readings))
        meter.sample(0.0)
        self.assertIsNone(meter.sample(1.0))
        self.assertAlmostEqual(meter.sample(2.0)[0], 100.0)

    def test_meter_without_counters_reports_nothing(self):
        self.assertIsNone(InterfaceMeter("en0", lambda _i: None).sample(1.0))

    def test_phases_follow_download_then_upload(self):
        tracker = PhaseTracker()
        self.assertIsNone(tracker.update(0.4, 1.0, 0.2))                   # conectando: nada a mostrar
        self.assertEqual(tracker.update(0.8, 300.0, 6.0)["phase"], "download")
        self.assertEqual(tracker.update(1.2, 420.0, 8.0)["mbps"], 420.0)
        up = tracker.update(5.0, 9.0, 200.0)
        self.assertEqual((up["phase"], up["t"], up["mbps"]), ("upload", 0.0, 200.0))
        # Um pico de recepção durante o upload não volta a fase para download.
        self.assertEqual(tracker.update(5.4, 500.0, 210.0)["phase"], "upload")
        self.assertEqual([t for t, _ in tracker.series["download"]], [0.0, 0.4])

    def test_live_progress_and_final_result_come_from_their_sources(self):
        script = "import json, time; time.sleep(4.0); print(json.dumps(%r))" % (NQ_JSON,)
        updates = []
        test = AppleSpeedTest(on_progress=updates.append, iface="en0", command=[sys.executable, "-c", script],
                              counters=FakeCounters(down_mbps=400, up_mbps=200, switch_s=2.0))
        result = test.run()
        # O resultado final é o do networkQuality, não o dos contadores.
        self.assertEqual((result["download_mbps"], result["upload_mbps"]), (461.46, 352.96))
        self.assertEqual(result["series_source"], "interface")
        live = [u for u in updates if u.get("mbps") is not None]
        self.assertEqual([u["phase"] for u in live][0], "download")
        self.assertEqual([u["phase"] for u in live][-1], "upload")
        downs = [u["mbps"] for u in live if u["phase"] == "download"]
        ups = [u["mbps"] for u in live if u["phase"] == "upload"]
        self.assertAlmostEqual(max(downs), 400, delta=60)
        self.assertAlmostEqual(max(ups), 200, delta=40)
        self.assertTrue(result["series"]["download"] and result["series"]["upload"])

    def test_without_an_interface_the_test_still_runs(self):
        script = "import json; print(json.dumps(%r))" % (NQ_JSON,)
        result = AppleSpeedTest(command=[sys.executable, "-c", script]).run()
        self.assertEqual(result["download_mbps"], 461.46)
        self.assertNotIn("series_source", result)

    def test_cancel_stops_the_system_tool(self):
        cancel = threading.Event()
        test = AppleSpeedTest(cancel=cancel, command=[sys.executable, "-c", "import time; time.sleep(30)"])
        threading.Timer(0.5, cancel.set).start()
        started = time.monotonic()
        with self.assertRaises(Cancelled):
            test.run()
        self.assertLess(time.monotonic() - started, 3)

    def test_a_hung_tool_is_stopped_and_reported(self):
        test = AppleSpeedTest(command=[sys.executable, "-c", "import time; time.sleep(30)"], timeout_s=1)
        with self.assertRaises(SpeedTestError) as ctx:
            test.run()
        self.assertIn("não terminou", str(ctx.exception))


class RunnerCase(TempDbCase):
    def setUp(self):
        super().setUp()
        self.busy = []
        self.alerts = AlertManager(self.settings, self.storage, self.bus, notifier=None)
        self.engine = SimpleNamespace(
            netinfo={"interface": "en0", "kind": "wifi"},
            wifi={"rssi": -55, "tx_rate": 866.0, "band": "5 GHz", "channel": 44},
            started_at=now_ms(), tracker=SimpleNamespace(state="online"), alerts=self.alerts,
            mark_busy=self.busy.append)
        self.runner = SpeedTestRunner(self.engine, self.settings, self.storage, self.bus)
        self.queue = self.bus.subscribe()

    def run_test(self, cloudflare, apple=None, trigger="manual"):
        engines = {"cloudflare": cloudflare, "apple": apple or fake_test(APPLE_RESULT)}
        with mock.patch.dict(runner_module.ENGINES, engines), \
                mock.patch.object(runner_module, "AppleSpeedTest", engines["apple"]):
            self.assertTrue(self.runner.start(trigger))
            self.runner._thread.join(10)
        self.assertFalse(self.runner.running)
        return self.storage.last_speedtest()

    def published(self):
        out = []
        while not self.queue.empty():
            out.append(self.queue.get_nowait())
        return [data for name, data in out if name == "speedtest"]


class Runner(RunnerCase):
    def test_successful_test_is_saved_with_context(self):
        saved = self.run_test(fake_test(OK_RESULT))
        self.assertEqual((saved["status"], saved["trigger"], saved["engine"]), ("ok", "manual", "cloudflare"))
        self.assertEqual((saved["download_mbps"], saved["upload_mbps"], saved["ping_ms"]), (480.0, 350.0, 18.0))
        self.assertEqual((saved["iface"], saved["iface_kind"]), ("en0", "wifi"))
        self.assertEqual(saved["detail"]["wifi"]["tx_rate"], 866.0)
        self.assertIsNone(saved["detail"]["fallback_from"])
        self.assertIsNotNone(saved["ended_ts"])

    def test_monitor_is_told_the_link_is_busy_only_during_the_test(self):
        self.run_test(fake_test(OK_RESULT))
        self.assertEqual(self.busy, [True, False])

    def test_screens_get_progress_and_the_final_result(self):
        self.run_test(fake_test(OK_RESULT))
        events = self.published()
        self.assertTrue(events[0]["running"])
        self.assertEqual(events[0]["progress"]["engine"], "cloudflare")
        self.assertTrue(any(e.get("progress", {}).get("mbps") == 100.0 for e in events))
        self.assertEqual((events[-1]["running"], events[-1]["status"]), (False, "ok"))
        self.assertEqual(events[-1]["result"]["download_mbps"], 480.0)

    def test_cloudflare_failure_falls_back_to_apple_and_says_so(self):
        saved = self.run_test(fake_test(error=SpeedTestError("Não foi possível alcançar o servidor de teste.")))
        self.assertEqual((saved["status"], saved["engine"]), ("ok", "apple"))
        self.assertEqual(saved["detail"]["fallback_from"]["engine"], "cloudflare")
        self.assertIn("alcançar o servidor", saved["detail"]["fallback_from"]["error"])
        self.assertIsNone(saved["jitter_ms"])
        notes = [e["progress"].get("note") for e in self.published() if e.get("progress")]
        self.assertTrue(any(n and "alcançar o servidor" in n for n in notes))

    def test_engines_receive_the_interface_to_measure(self):
        calls = []
        self.run_test(fake_test(error=SpeedTestError("fora"), calls=calls), fake_test(APPLE_RESULT, calls=calls))
        self.assertEqual([c.get("iface") for c in calls], ["en0", "en0"])

    def test_interface_curve_is_saved_with_its_source(self):
        result = dict(APPLE_RESULT, series={"download": [(0.4, 300.0)], "upload": [(0.4, 200.0)]},
                      series_source="interface")
        saved = self.run_test(fake_test(error=SpeedTestError("fora")), fake_test(result))
        self.assertEqual(saved["detail"]["series_source"], "interface")
        self.assertEqual(saved["detail"]["series"]["download"], [[0.4, 300.0]])

    def test_rate_limit_is_remembered_so_the_next_test_skips_cloudflare(self):
        calls = []
        limited = fake_test(error=RateLimited("A Cloudflare limitou o uso.", 1800), calls=calls)
        self.assertIsNone(self.runner.status()["cloudflare_wait_min"])
        self.run_test(limited)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.runner.status()["cloudflare_wait_min"], 30)
        saved = self.run_test(limited)
        self.assertEqual(len(calls), 1, "a Cloudflare não deveria ser tentada de novo dentro da cota")
        self.assertEqual(saved["engine"], "apple")
        self.assertIn("limitou", saved["detail"]["fallback_from"]["error"])

    def test_rate_limit_survives_reopening_the_monitor(self):
        self.run_test(fake_test(error=RateLimited("A Cloudflare limitou o uso.", 1800)))
        reopened = SpeedTestRunner(self.engine, self.settings, self.storage, self.bus)
        self.assertEqual(reopened.status()["cloudflare_wait_min"], 30)
        self.storage.set_meta(runner_module.BLOCK_META_KEY, str(now_ms() - 1000))   # cota já liberada
        self.assertIsNone(SpeedTestRunner(self.engine, self.settings, self.storage, self.bus).status()["cloudflare_wait_min"])

    def test_when_both_engines_fail_the_failure_is_recorded_without_numbers(self):
        saved = self.run_test(fake_test(error=SpeedTestError("Cloudflare fora.")),
                              fake_test(error=SpeedTestError("networkQuality sem rede.")))
        self.assertEqual(saved["status"], "failed")
        self.assertIsNone(saved["download_mbps"])
        self.assertIsNone(saved["upload_mbps"])
        self.assertIn("Cloudflare fora.", saved["error"])
        self.assertIn("networkQuality sem rede.", saved["error"])
        self.assertEqual(self.published()[-1]["status"], "failed")
        self.assertEqual(self.busy, [True, False])

    def test_unexpected_exception_is_a_recorded_failure(self):
        saved = self.run_test(fake_test(error=RuntimeError("defeito")))
        self.assertEqual(saved["status"], "failed")
        self.assertIn("Erro inesperado", saved["error"])

    def test_partial_result_is_marked_partial(self):
        saved = self.run_test(fake_test(dict(OK_RESULT, upload_mbps=None)))
        self.assertEqual(saved["status"], "partial")
        self.assertIsNone(saved["upload_mbps"])

    def test_cancelled_test_is_not_saved(self):
        saved = self.run_test(fake_test(error=Cancelled()))
        self.assertIsNone(saved)
        self.assertEqual(self.published()[-1]["status"], "cancelled")

    def test_only_one_test_at_a_time(self):
        release = threading.Event()

        class Slow:
            def __init__(self, **kwargs):
                pass

            def run(self):
                release.wait(5)
                return dict(OK_RESULT)

        with mock.patch.dict(runner_module.ENGINES, {"cloudflare": Slow}):
            self.assertTrue(self.runner.start())
            self.assertTrue(self.runner.running)
            self.assertFalse(self.runner.start())
            release.set()
            self.runner._thread.join(5)
        self.assertEqual(len(self.storage.speedtests()), 1)


def without_apple(cls):
    """Motor da Apple como no Windows: a classe existe, mas o networkQuality não."""
    cls.available = staticmethod(lambda: False)
    return cls


class WithoutAppleEngine(RunnerCase):
    """No Windows não há networkQuality: a Cloudflare é o único motor."""

    def test_quota_failure_is_explained_without_pretending_a_fallback(self):
        calls = []
        apple = without_apple(fake_test(APPLE_RESULT, calls=calls))
        saved = self.run_test(fake_test(error=RateLimited("A Cloudflare limitou o uso.", 1800)), apple)
        self.assertEqual((saved["status"], saved["engine"]), ("failed", "cloudflare"))
        self.assertIn("limitou", saved["error"])
        self.assertIn("não há motor alternativo", saved["error"])
        self.assertIsNone(saved["download_mbps"])
        self.assertEqual(calls, [], "o motor da Apple não pode ser chamado onde ele não existe")

    def test_while_blocked_the_test_fails_fast_with_the_waiting_time(self):
        cloudflare_calls = []
        apple = without_apple(fake_test(APPLE_RESULT))
        limited = fake_test(error=RateLimited("A Cloudflare limitou o uso.", 1800), calls=cloudflare_calls)
        self.run_test(limited, apple)
        saved = self.run_test(limited, apple)
        self.assertEqual(len(cloudflare_calls), 1)
        self.assertEqual(saved["status"], "failed")
        self.assertIn("~30 min", saved["error"])

    def test_apple_preference_falls_back_to_cloudflare(self):
        self.settings.update({"speedtest": {"engine": "apple"}})
        apple = without_apple(fake_test(APPLE_RESULT))
        saved = self.run_test(fake_test(OK_RESULT), apple)
        self.assertEqual((saved["status"], saved["engine"]), ("ok", "cloudflare"))
        with mock.patch.object(runner_module, "AppleSpeedTest", apple):
            status = self.runner.status()
        self.assertEqual((status["engine"], status["engines"]), ("cloudflare", ["cloudflare"]))

    def test_status_lists_both_engines_when_apple_exists(self):
        with mock.patch.object(runner_module, "AppleSpeedTest", fake_test(APPLE_RESULT)):
            self.assertEqual(self.runner.status()["engines"], ["cloudflare", "apple"])


class PlanComparison(RunnerCase):
    def test_result_below_the_plan_raises_an_alert_that_mentions_wifi(self):
        self.settings.update({"speedtest": {"plan_download_mbps": 1000, "plan_upload_mbps": 300}})
        self.run_test(fake_test(OK_RESULT))
        events = self.storage.events(kinds=["speed"])
        self.assertEqual(len(events), 1)
        self.assertIn("download de 480,0 Mbps", events[0]["message"])
        self.assertIn("Wi-Fi", events[0]["message"])
        self.assertIn("repita por cabo", events[0]["message"])

    def test_result_within_the_plan_is_silent(self):
        self.settings.update({"speedtest": {"plan_download_mbps": 500}})
        self.run_test(fake_test(OK_RESULT))
        self.assertEqual(self.storage.events(kinds=["speed"]), [])


class AutomaticSchedule(RunnerCase):
    def auto(self, uptime_s):
        started = []
        with mock.patch.object(self.runner, "start", lambda trigger="manual": started.append(trigger) or True):
            self.runner.maybe_run_auto(uptime_s)
        return started

    def test_waits_for_the_monitor_to_settle_after_startup(self):
        self.assertEqual(self.auto(10), [])
        self.assertEqual(self.auto(60), ["auto"])

    def test_respects_the_configured_interval(self):
        self.storage.add_speedtest({"ts": now_ms() - 30 * 60000, "status": "ok", "download_mbps": 1.0, "upload_mbps": 1.0})
        self.assertEqual(self.auto(600), [])                       # padrão: a cada 12 h
        self.settings.update({"speedtest": {"auto_interval_min": 15}})
        self.assertEqual(self.auto(600), ["auto"])

    def test_retries_sooner_after_a_failure(self):
        self.storage.add_speedtest({"ts": now_ms() - 20 * 60000, "status": "failed", "error": "sem rede"})
        self.assertEqual(self.auto(600), ["auto"])

    def test_never_runs_while_offline_or_when_disabled(self):
        self.engine.tracker.state = "offline"
        self.assertEqual(self.auto(600), [])
        self.engine.tracker.state = "online"
        self.settings.update({"speedtest": {"auto_enabled": False}})
        self.assertEqual(self.auto(600), [])

    def test_status_tells_when_the_next_test_is_due(self):
        ts = now_ms() - 60 * 60000
        self.storage.add_speedtest({"ts": ts, "status": "ok", "download_mbps": 1.0, "upload_mbps": 1.0})
        status = self.runner.status()
        self.assertEqual(status["next_auto_ts"], ts + 720 * 60000)
        self.assertFalse(status["running"])


if __name__ == "__main__":
    unittest.main()

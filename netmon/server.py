"""Servidor HTTP local: API JSON, fluxo de eventos (SSE) e arquivos da interface.

Escuta apenas em 127.0.0.1. Duas proteções valem para qualquer requisição:
  * o cabeçalho Host precisa ser o próprio endereço local (bloqueia DNS rebinding);
  * chamadas que alteram algo precisam vir da própria interface (Origin) e em
    JSON — um site aberto em outra aba não consegue acioná-las.
"""

import json
import logging
import mimetypes
import queue
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

from . import APP_NAME, __version__, diagnostics, reports, tools
from .config import ConfigError
from .logging_setup import tail
from .paths import WEB_DIR
from .storage import RANGES, now_ms
from .system import osinfo

log = logging.getLogger(__name__)

MAX_BODY = 1_000_000
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                               "connect-src 'self'; frame-ancestors 'none'",
}
MIME = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
        ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml", ".json": "application/json",
        ".png": "image/png", ".ico": "image/x-icon", ".txt": "text/plain; charset=utf-8"}


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class Api:
    """Implementação dos endpoints. Cada método recebe (query, body, match) e devolve um objeto JSON."""

    def __init__(self, app):
        self.app = app
        self._diag_cache: Dict[str, Tuple[float, dict]] = {}
        self._check_lock = threading.Lock()
        self._oui_lock = threading.Lock()
        self.routes: List[Tuple[str, "re.Pattern", Callable]] = []
        for method, pattern, fn in (
            ("GET", r"/api/state", self.state),
            ("GET", r"/api/live", self.live),
            ("GET", r"/api/history", self.history),
            ("GET", r"/api/outages", self.outages),
            ("GET", r"/api/events", self.events),
            ("DELETE", r"/api/events", self.events_clear),
            ("GET", r"/api/speedtests", self.speedtests),
            ("POST", r"/api/speedtest/start", self.speedtest_start),
            ("POST", r"/api/speedtest/cancel", self.speedtest_cancel),
            ("DELETE", r"/api/speedtests/(\d+)", self.speedtest_delete),
            ("GET", r"/api/devices", self.devices),
            ("POST", r"/api/devices/scan", self.devices_scan),
            ("PUT", r"/api/devices/(\d+)", self.device_update),
            ("DELETE", r"/api/devices/(\d+)", self.device_delete),
            ("POST", r"/api/oui/download", self.oui_download),
            ("GET", r"/api/diagnostics", self.diagnostics),
            ("POST", r"/api/diagnostics/check", self.quick_check),
            ("GET", r"/api/report", self.report),
            ("GET", r"/api/settings", self.settings_get),
            ("PUT", r"/api/settings", self.settings_put),
            ("POST", r"/api/settings/reset", self.settings_reset),
            ("POST", r"/api/monitor", self.monitor),
            ("POST", r"/api/notifications/test", self.notification_test),
            ("GET", r"/api/logs", self.logs),
            ("GET", r"/api/system", self.system),
            ("POST", r"/api/shutdown", self.shutdown),
        ):
            self.routes.append((method, re.compile("^%s$" % pattern), fn))

    # ------------------------------------------------------------------ util
    @staticmethod
    def _range(query: dict, default: str = "1h") -> str:
        value = (query.get("range") or [default])[0]
        if value not in RANGES:
            raise ApiError(400, "Intervalo inválido. Use um de: %s." % ", ".join(RANGES))
        return value

    @staticmethod
    def _int(query: dict, key: str, default: int, lo: int, hi: int) -> int:
        try:
            return max(lo, min(hi, int((query.get(key) or [default])[0])))
        except ValueError:
            raise ApiError(400, "Parâmetro “%s” inválido." % key)

    # ----------------------------------------------------------------- state
    def state(self, query, body, match):
        return self.app.engine.snapshot()

    def live(self, query, body, match):
        seconds = self._int(query, "seconds", 300, 10, 3600)
        data = self.app.storage.recent_samples(seconds)
        data["targets"] = self.app.engine.target_names()
        return data

    def history(self, query, body, match):
        range_key = self._range(query)
        storage = self.app.storage
        now = now_ms()
        frm = now - RANGES[range_key][0] * 1000
        return {
            "range": range_key, "now": now,
            "targets": self.app.engine.target_names(),
            "ping": storage.ping_history(range_key, now),
            "dns": storage.dns_history(range_key, now),
            "http": storage.http_history(range_key, now),
            "traffic": storage.traffic_history(range_key, now),
            "wifi": storage.wifi_history(range_key, now),
            "speedtests": [{k: t[k] for k in ("id", "ts", "status", "download_mbps", "upload_mbps", "ping_ms",
                                              "jitter_ms", "trigger", "engine")}
                           for t in reversed(storage.speedtests(frm, now + 1))],
            "outages": storage.outages(frm, now + 1),
            "outage_buckets": storage.outage_buckets(range_key, now),
            "http_names": {t["url"]: t["name"] for t in self.app.settings.get("monitor.http_targets")},
            "dns_names": {r["host"]: r["name"] for r in self.app.settings.get("monitor.dns_reference_resolvers")},
        }

    def outages(self, query, body, match):
        range_key = self._range(query, "30d")
        now = now_ms()
        return {"range": range_key, "items": self.app.storage.outages(now - RANGES[range_key][0] * 1000, now + 1)}

    def events(self, query, body, match):
        limit = self._int(query, "limit", 100, 1, 1000)
        before = self._int(query, "before", now_ms() + 1, 0, 2 ** 53)
        notified_only = (query.get("alerts") or ["0"])[0] == "1"
        items = self.app.storage.events(0, before, limit=limit * (4 if notified_only else 1))
        if notified_only:
            items = [e for e in items if e["severity"] != "info"][:limit]
        return {"items": items}

    def events_clear(self, query, body, match):
        self.app.storage.clear_events()
        return {"ok": True}

    # ------------------------------------------------------------- speedtest
    def speedtests(self, query, body, match):
        range_key = self._range(query, "30d")
        now = now_ms()
        runner = self.app.speedtest
        return {"range": range_key, "status": runner.status(),
                "items": self.app.storage.speedtests(now - RANGES[range_key][0] * 1000, now + 1),
                "plan": {k: self.app.settings.get("speedtest." + k)
                         for k in ("plan_download_mbps", "plan_upload_mbps", "min_expected_pct")}}

    def speedtest_start(self, query, body, match):
        if not self.app.speedtest.start("manual"):
            raise ApiError(409, "Já existe um teste de velocidade em andamento.")
        return {"ok": True}

    def speedtest_cancel(self, query, body, match):
        return {"ok": self.app.speedtest.cancel()}

    def speedtest_delete(self, query, body, match):
        self.app.storage.delete_speedtest(int(match.group(1)))
        return {"ok": True}

    # --------------------------------------------------------------- devices
    def devices(self, query, body, match):
        scanner = self.app.scanner
        return {"summary": scanner.summary(), "items": scanner.list(), "oui": self.app.oui.status()}

    def devices_scan(self, query, body, match):
        if not self.app.scanner.start():
            raise ApiError(409, "Já existe uma busca de dispositivos em andamento.")
        return {"ok": True}

    def device_update(self, query, body, match):
        label = str((body or {}).get("label") or "").strip()[:60]
        if not self.app.storage.set_device_label(int(match.group(1)), label or None):
            raise ApiError(404, "Dispositivo não encontrado.")
        return {"ok": True}

    def device_delete(self, query, body, match):
        if not self.app.storage.delete_device(int(match.group(1))):
            raise ApiError(404, "Dispositivo não encontrado.")
        return {"ok": True}

    def oui_download(self, query, body, match):
        if not self._oui_lock.acquire(blocking=False):
            raise ApiError(409, "O download da base de fabricantes já está em andamento.")
        try:
            count = self.app.oui.download()
            updated = self.app.storage.set_device_vendors(self.app.oui.lookup)
        except Exception as exc:
            log.warning("Download da base de fabricantes falhou: %s", exc)
            raise ApiError(502, "Não foi possível baixar a base da IEEE: %s" % exc)
        finally:
            self._oui_lock.release()
        return {"ok": True, "entries": count, "devices_updated": updated, "oui": self.app.oui.status()}

    # ----------------------------------------------------------- diagnostics
    def diagnostics(self, query, body, match):
        range_key = self._range(query)
        cached = self._diag_cache.get(range_key)
        if cached and time.monotonic() - cached[0] < 15:
            return cached[1]
        result = diagnostics.diagnose(self.app.storage, self.app.settings, range_key,
                                      target_names=self.app.engine.target_names())
        self._diag_cache[range_key] = (time.monotonic(), result)
        return result

    def quick_check(self, query, body, match):
        if not self._check_lock.acquire(blocking=False):
            raise ApiError(409, "Já existe uma verificação em andamento.")
        try:
            return tools.quick_check(self.app.engine)
        finally:
            self._check_lock.release()

    def report(self, query, body, match):
        return reports.build_report(self.app.storage, self.app.settings, self._range(query, "24h"),
                                    self.app.engine.target_names())

    # -------------------------------------------------------------- settings
    def settings_get(self, query, body, match):
        from .config import DEFAULTS
        return {"settings": self.app.settings.data, "defaults": DEFAULTS}

    def settings_put(self, query, body, match):
        if not isinstance(body, dict):
            raise ApiError(400, "Envie as configurações em JSON.")
        try:
            data = self.app.settings.update(body)
        except ConfigError as exc:
            raise ApiError(422, str(exc))
        self._diag_cache.clear()
        self.app.bus.publish("settings", {"ts": now_ms()})
        log.info("Configurações atualizadas: %s", ", ".join(sorted(_leaf_paths(body))))
        return {"settings": data}

    def settings_reset(self, query, body, match):
        data = self.app.settings.reset()
        self._diag_cache.clear()
        self.app.bus.publish("settings", {"ts": now_ms()})
        log.info("Configurações restauradas para o padrão.")
        return {"settings": data}

    # ---------------------------------------------------------------- system
    def monitor(self, query, body, match):
        active = (body or {}).get("active")
        if not isinstance(active, bool):
            raise ApiError(400, "Informe “active”: true ou false.")
        self.app.engine.set_monitoring(active)
        return {"monitoring": self.app.engine.monitoring}

    def notification_test(self, query, body, match):
        ok = self.app.notifier("Network Monitor", "Notificação de teste: é assim que os alertas aparecem.",
                               self.app.settings.get("alerts.sound"))
        if not ok:
            if osinfo.IS_WINDOWS:
                raise ApiError(500, "O Windows recusou a notificação. Verifique Configurações › Sistema › "
                                    "Notificações (elas aparecem em nome do “Windows PowerShell”).")
            raise ApiError(500, "O macOS recusou a notificação. Verifique Ajustes do Sistema › Notificações "
                                "(as notificações aparecem em nome do “Editor de Scripts”).")
        return {"ok": True}

    def logs(self, query, body, match):
        return {"lines": tail(self.app.log_file, self._int(query, "lines", 200, 10, 2000)),
                "path": str(self.app.log_file)}

    def system(self, query, body, match):
        return {"app": APP_NAME, "version": __version__, "os": osinfo.OS_ID, "os_name": osinfo.OS_NAME,
                "data_dir": str(self.app.data_dir),
                "database": self.app.storage.db_stats(), "log_file": str(self.app.log_file),
                "url": self.app.url, "started_at": self.app.engine.started_at,
                "oui": self.app.oui.status(), "stream_clients": self.app.bus.subscriber_count}

    def shutdown(self, query, body, match):
        log.info("Encerramento solicitado pela interface.")
        threading.Timer(0.3, self.app.request_stop).start()
        return {"ok": True}

    # ---------------------------------------------------------------- export
    def export(self, query) -> Tuple[str, str]:
        kind = (query.get("kind") or ["latency"])[0]
        try:
            return reports.export_csv(self.app.storage, kind, self._range(query, "24h"),
                                      self.app.engine.target_names())
        except ValueError as exc:
            raise ApiError(400, str(exc))


def _leaf_paths(tree: dict, prefix: str = "") -> List[str]:
    out: List[str] = []
    for key, value in tree.items():
        if isinstance(value, dict):
            out += _leaf_paths(value, prefix + key + ".")
        else:
            out.append(prefix + key)
    return out


def make_handler(app, api: Api):
    web_root = WEB_DIR.resolve()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "NetworkMonitor/%s" % __version__
        sys_version = ""

        def log_message(self, fmt, *args):   # o log de acesso só interessa em modo detalhado
            log.debug("HTTP %s", fmt % args)

        # ---------------------------------------------------------- helpers
        def _send(self, status: int, body: bytes, content_type: str, extra: Optional[dict] = None) -> None:
            if not getattr(self, "_body_consumed", True):
                # Respondendo sem ter lido o corpo (requisição recusada): a conexão não pode ser
                # reaproveitada, senão o corpo pendente seria lido como a próxima requisição.
                self.close_connection = True
            self.send_response(status)
            if self.close_connection:
                self.send_header("Connection", "close")
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store" if content_type.startswith("application/json") else "no-cache")
            for key, value in SECURITY_HEADERS.items():
                self.send_header(key, value)
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, obj, status: int = 200) -> None:
            body = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
            self._send(status, body, "application/json; charset=utf-8")

        def _error(self, status: int, message: str) -> None:
            self._json({"error": message}, status)

        def _local_origins(self) -> List[str]:
            port = self.server.server_address[1]
            return ["http://127.0.0.1:%d" % port, "http://localhost:%d" % port]

        def _host_allowed(self) -> bool:
            host = (self.headers.get("Host") or "").lower()
            return ("http://" + host) in self._local_origins()

        def _origin_allowed(self) -> bool:
            origin = self.headers.get("Origin")
            if origin is None:
                # Navegadores sempre enviam Origin em POST/PUT/DELETE entre sites; sem ele,
                # exige o marcador que só a interface (ou um script local) envia.
                return self.headers.get("X-Requested-With") == "netmon"
            return origin.lower() in self._local_origins()

        def _read_body(self):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise ApiError(400, "Cabeçalho Content-Length inválido.")
            if length <= 0:
                self._body_consumed = True
                return None
            if length > MAX_BODY:
                raise ApiError(413, "Corpo da requisição grande demais.")
            if "application/json" not in (self.headers.get("Content-Type") or ""):
                raise ApiError(415, "Envie o corpo como application/json.")
            raw = self.rfile.read(length)
            self._body_consumed = True
            try:
                return json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                raise ApiError(400, "JSON inválido.")

        # --------------------------------------------------------- dispatch
        def _dispatch(self) -> None:
            self._body_consumed = self.command in ("GET", "HEAD") or not self.headers.get("Content-Length")
            try:
                if not self._host_allowed():
                    self._error(403, "Acesso permitido apenas pelo endereço local do monitor.")
                    return
                url = urlsplit(self.path)
                path, query = url.path, parse_qs(url.query)
                method = self.command
                if not path.startswith("/api/"):
                    if method not in ("GET", "HEAD"):
                        self._error(405, "Método não permitido.")
                        return
                    self._static(path)
                    return
                if method != "GET" and not self._origin_allowed():
                    self._error(403, "Requisição recusada: origem não reconhecida.")
                    return
                if method == "GET" and path == "/api/stream":
                    self._stream()
                    return
                if method == "GET" and path == "/api/export":
                    filename, text = api.export(query)
                    self._send(200, text.encode("utf-8"), "text/csv; charset=utf-8",
                               {"Content-Disposition": 'attachment; filename="%s"' % filename})
                    return
                body = self._read_body() if method in ("POST", "PUT", "DELETE") else None
                for route_method, pattern, fn in api.routes:
                    match = pattern.match(path)
                    if match and route_method == method:
                        self._json(fn(query, body, match))
                        return
                self._error(404, "Endpoint não encontrado.")
            except ApiError as exc:
                self._error(exc.status, exc.message)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            except Exception:
                log.exception("Erro ao atender %s %s", self.command, self.path)
                try:
                    self._error(500, "Erro interno. Veja o arquivo de log para detalhes.")
                except OSError:
                    pass

        do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = _dispatch

        # ----------------------------------------------------------- static
        def _static(self, path: str) -> None:
            rel = "index.html" if path in ("", "/") else path.lstrip("/")
            target = (web_root / rel).resolve()
            if web_root not in target.parents and target != web_root:
                self._error(404, "Arquivo não encontrado.")
                return
            if not target.is_file():
                self._error(404, "Arquivo não encontrado.")
                return
            content_type = MIME.get(target.suffix.lower()) or mimetypes.guess_type(str(target))[0] \
                or "application/octet-stream"
            self._send(200, target.read_bytes(), content_type)

        # -------------------------------------------------------------- SSE
        def _write_event(self, event: str, data) -> None:
            payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str)
            self.wfile.write(("event: %s\ndata: %s\n\n" % (event, payload)).encode("utf-8"))

        def _stream(self) -> None:
            q = app.bus.subscribe()
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.send_header("X-Accel-Buffering", "no")
                self.end_headers()
                self.close_connection = True
                self._write_event("hello", {"ts": now_ms(), "version": __version__})
                self.wfile.flush()
                while not app.stopping.is_set():
                    try:
                        event, data = q.get(timeout=15)
                    except queue.Empty:
                        self.wfile.write(b": keep-alive\n\n")
                        self.wfile.flush()
                        continue
                    self._write_event(event, data)
                    for _ in range(50):      # esvazia o que já estiver na fila antes de descarregar
                        try:
                            event, data = q.get_nowait()
                        except queue.Empty:
                            break
                        self._write_event(event, data)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
            finally:
                app.bus.unsubscribe(q)

    return Handler


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # No Windows, SO_REUSEADDR deixaria um segundo processo ocupar a mesma porta em silêncio.
    allow_reuse_address = not osinfo.IS_WINDOWS
    request_queue_size = 32

    def handle_error(self, request, client_address):
        """Conexão encerrada pelo navegador é rotina; o resto vai para o log, não para o terminal."""
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, TimeoutError)):
            log.debug("Conexão HTTP encerrada pelo cliente: %s", exc)
        else:
            log.exception("Erro não tratado ao atender uma conexão HTTP")


def create_server(app, port: int, attempts: int = 20) -> Server:
    """Abre o servidor na porta pedida ou, se ocupada, em uma das seguintes."""
    api = Api(app)
    handler = make_handler(app, api)
    last_error: Optional[OSError] = None
    for candidate in range(port, port + attempts):
        try:
            return Server(("127.0.0.1", candidate), handler)
        except OSError as exc:
            last_error = exc
    raise OSError("Nenhuma porta livre entre %d e %d (%s)." % (port, port + attempts - 1, last_error))

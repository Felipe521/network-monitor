"""Teste de velocidade real contra a rede da Cloudflare (speed.cloudflare.com).

Como mede:
  1. Latência: tempo de vários handshakes TCP com o servidor (mediana = ping,
     variação entre medidas consecutivas = jitter).
  2. Download: N conexões HTTPS persistentes baixam blocos em sequência durante
     um tempo fixo. O resultado é a taxa no regime estável — o primeiro trecho
     (aceleração do TCP) é descartado.
  3. Upload: N conexões enviam dados aleatórios (não compressíveis) pelo mesmo
     tempo, com o mesmo descarte inicial.

O teste é limitado por tempo, não por volume: num link lento ele consome pouco.
Nada aqui é estimado — se uma fase falha, ela é reportada como falha.
"""

import http.client
import logging
import os
import socket
import ssl
import threading
import time
from typing import Callable, List, Optional, Tuple

from .. import USER_AGENT, stats
from ..system.netinfo import parse_trace

log = logging.getLogger(__name__)

HOST = "speed.cloudflare.com"
DOWN_CHUNK = 25_000_000     # a Cloudflare recusa (403) pedidos únicos muito grandes
UP_CHUNK = 25_000_000
WARMUP_S = 1.5
SAMPLE_S = 0.2
BYTE_CAP = 500_000_000      # teto por fase: a Cloudflare tem cota horária de download por IP
MIN_STEADY_S = 2.5          # medição mínima em regime estável para aceitar um resultado parcial
UP_BURST_S = 0.5            # no início do upload os bytes contados enchem os buffers de envio do sistema,
                            # não o link: a vazão instantânea só é calculada depois disso

# Códigos IATA dos pontos de presença mais prováveis para conexões no Brasil.
COLO_NAMES = {
    "GRU": "São Paulo", "GIG": "Rio de Janeiro", "BSB": "Brasília", "CNF": "Belo Horizonte",
    "CWB": "Curitiba", "POA": "Porto Alegre", "FOR": "Fortaleza", "REC": "Recife", "SSA": "Salvador",
    "FLN": "Florianópolis", "VCP": "Campinas", "MAO": "Manaus", "BEL": "Belém", "GYN": "Goiânia",
    "VIX": "Vitória", "NAT": "Natal", "CGB": "Cuiabá", "UDI": "Uberlândia", "RAO": "Ribeirão Preto",
    "EZE": "Buenos Aires", "SCL": "Santiago", "MIA": "Miami", "LIS": "Lisboa",
}


class SpeedTestError(Exception):
    """Falha de medição com mensagem pronta para o usuário."""


class RateLimited(SpeedTestError):
    """O servidor recusou por limite de uso (HTTP 429); ``retry_after_s`` vem do cabeçalho."""

    def __init__(self, message: str, retry_after_s: Optional[int] = None):
        super().__init__(message)
        self.retry_after_s = retry_after_s


class Cancelled(Exception):
    pass


def steady_rate_mbps(samples: List[Tuple[float, int]], warmup_s: float) -> Optional[float]:
    """Taxa em Mbps entre o fim do aquecimento e a última amostra.

    ``samples`` é uma lista de (segundos desde o início, bytes acumulados).
    Usar a diferença entre dois instantes anula o efeito dos buffers do sistema,
    que só deslocam a curva.
    """
    if len(samples) < 2:
        return None
    start = next((s for s in samples if s[0] >= warmup_s), None)
    end = samples[-1]
    if start is None or end[0] - start[0] < 0.5:
        start = samples[0]
    elapsed = end[0] - start[0]
    if elapsed <= 0:
        return None
    return (end[1] - start[1]) * 8 / elapsed / 1e6


class CloudflareSpeedTest:
    name = "cloudflare"

    def __init__(self, duration_s: float = 8.0, connections: int = 4,
                 on_progress: Optional[Callable[[dict], None]] = None,
                 cancel: Optional[threading.Event] = None,
                 host: str = HOST, port: int = 443, use_tls: bool = True, **_ignored):
        self.duration_s = float(duration_s)   # _ignored: opções de outros motores (ex.: iface)
        self.connections = int(connections)
        self.on_progress = on_progress or (lambda _p: None)
        self.cancel = cancel or threading.Event()
        self.host, self.port, self.use_tls = host, port, use_tls
        self._ctx = ssl.create_default_context() if use_tls else None

    # ------------------------------------------------------------------ util
    def _connect(self, timeout: float = 8.0) -> http.client.HTTPConnection:
        if self.use_tls:
            return http.client.HTTPSConnection(self.host, self.port, timeout=timeout, context=self._ctx)
        return http.client.HTTPConnection(self.host, self.port, timeout=timeout)

    def _check_cancel(self) -> None:
        if self.cancel.is_set():
            raise Cancelled()

    # ------------------------------------------------------------------ meta
    def fetch_meta(self) -> dict:
        conn = self._connect(timeout=6.0)
        try:
            conn.request("GET", "/cdn-cgi/trace", headers={"User-Agent": USER_AGENT})
            resp = conn.getresponse()
            body = resp.read(4096).decode("utf-8", "replace")
            if resp.status != 200:
                raise SpeedTestError("O servidor de teste respondeu HTTP %d." % resp.status)
        except (OSError, http.client.HTTPException) as exc:
            raise SpeedTestError("Não foi possível alcançar o servidor de teste (%s)."
                                 % (getattr(exc, "strerror", None) or exc))
        finally:
            conn.close()
        trace = parse_trace(body)
        colo = trace.get("colo")
        city = COLO_NAMES.get(colo or "")
        label = "Cloudflare"
        if colo:
            label += " — %s (%s)" % (city, colo) if city else " — %s" % colo
        return {"colo": colo, "city": city, "country": trace.get("loc"), "ip": trace.get("ip"), "server": label}

    # --------------------------------------------------------------- latency
    def measure_latency(self, count: int = 12) -> dict:
        try:
            family, _, _, _, addr = socket.getaddrinfo(self.host, self.port, 0, socket.SOCK_STREAM)[0]
        except OSError as exc:
            raise SpeedTestError("Não foi possível resolver o servidor de teste (%s)." % (exc.strerror or exc))
        times: List[float] = []
        for i in range(count + 1):
            self._check_cancel()
            sock = socket.socket(family, socket.SOCK_STREAM)
            sock.settimeout(3.0)
            start = time.perf_counter()
            try:
                sock.connect(addr)
                elapsed = (time.perf_counter() - start) * 1000.0
                if i > 0:              # a primeira conexão aquece rota/ARP e é descartada
                    times.append(elapsed)
            except OSError:
                pass
            finally:
                sock.close()
            self.on_progress({"phase": "latency", "progress": (i + 1) / (count + 1.0),
                              "ping_ms": round(stats.median(times), 2) if times else None})
            time.sleep(0.05)
        if len(times) < 3:
            raise SpeedTestError("O servidor de teste não respondeu às medições de latência.")
        return {"ping_ms": round(stats.median(times), 2), "jitter_ms": round(stats.jitter(times) or 0.0, 2),
                "min_ms": round(min(times), 2), "samples": len(times)}

    # ------------------------------------------------------- download/upload
    def _transfer(self, phase: str) -> dict:
        counts = [0] * self.connections
        errors: List[str] = []
        limit: dict = {}                 # preenchido se o servidor responder 429
        start = time.perf_counter()      # reatribuído logo antes de iniciar as threads
        stop = threading.Event()
        conns: List[Optional[http.client.HTTPConnection]] = [None] * self.connections

        def downloader(i: int) -> None:
            buf = bytearray(262144)
            conn = None
            while not stop.is_set():
                try:
                    if conn is None:
                        conn = conns[i] = self._connect()
                    conn.request("GET", "/__down?bytes=%d" % DOWN_CHUNK, headers={"User-Agent": USER_AGENT})
                    resp = conn.getresponse()
                    if resp.status != 200:
                        errors.append("HTTP %d" % resp.status)
                        if resp.status == 429 and "at" not in limit:
                            limit["at"] = time.perf_counter() - start
                            try:
                                limit["retry_after"] = int(resp.getheader("Retry-After") or 0) or None
                            except ValueError:
                                limit["retry_after"] = None
                        return
                    while not stop.is_set():
                        n = resp.readinto(buf)
                        if not n:
                            break
                        counts[i] += n
                except (OSError, http.client.HTTPException) as exc:
                    if stop.is_set():
                        return
                    errors.append(str(getattr(exc, "strerror", None) or exc))
                    try:
                        if conn is not None:
                            conn.close()
                    except OSError:
                        pass
                    conn = None
                    if len(errors) > self.connections * 3:
                        return
                    time.sleep(0.2)

        def uploader(i: int) -> None:
            block = os.urandom(65536)
            conn = None
            while not stop.is_set():
                try:
                    if conn is None:
                        conn = conns[i] = self._connect()
                    conn.putrequest("POST", "/__up")
                    conn.putheader("User-Agent", USER_AGENT)
                    conn.putheader("Content-Type", "application/octet-stream")
                    conn.putheader("Content-Length", str(UP_CHUNK))
                    conn.endheaders()
                    sent = 0
                    while sent < UP_CHUNK and not stop.is_set():
                        piece = block if UP_CHUNK - sent >= len(block) else block[:UP_CHUNK - sent]
                        conn.send(piece)
                        sent += len(piece)
                        counts[i] += len(piece)
                    if stop.is_set():
                        return
                    resp = conn.getresponse()
                    resp.read()
                    if resp.status >= 400:
                        errors.append("HTTP %d" % resp.status)
                        if resp.status == 429 and "at" not in limit:
                            limit["at"] = time.perf_counter() - start
                        return
                except (OSError, http.client.HTTPException) as exc:
                    if stop.is_set():
                        return
                    errors.append(str(getattr(exc, "strerror", None) or exc))
                    try:
                        if conn is not None:
                            conn.close()
                    except OSError:
                        pass
                    conn = None
                    if len(errors) > self.connections * 3:
                        return
                    time.sleep(0.2)

        worker = downloader if phase == "download" else uploader
        threads = [threading.Thread(target=worker, args=(i,), daemon=True, name="speed-%s-%d" % (phase, i))
                   for i in range(self.connections)]
        samples: List[Tuple[float, int]] = []
        series: List[Tuple[float, float]] = []
        started_wall = int(time.time() * 1000)
        start = time.perf_counter()
        capped = False
        for t in threads:
            t.start()
        cancelled = False
        try:
            while True:
                time.sleep(SAMPLE_S)
                elapsed = time.perf_counter() - start
                total = sum(counts)
                samples.append((elapsed, total))
                floor = UP_BURST_S if phase == "upload" else 0.0
                window = [s for s in samples if s[0] >= max(elapsed - 1.0, floor)]
                live: Optional[float] = None    # sem duas amostras válidas ainda não há vazão a informar
                if len(window) >= 2 and window[-1][0] > window[0][0]:
                    live = round((window[-1][1] - window[0][1]) * 8 / (window[-1][0] - window[0][0]) / 1e6, 2)
                    series.append((round(elapsed, 2), live))
                self.on_progress({"phase": phase, "progress": min(1.0, elapsed / self.duration_s),
                                  "mbps": live, "t": round(elapsed, 2), "bytes": total})
                if self.cancel.is_set():
                    cancelled = True
                    break
                if elapsed >= self.duration_s:
                    break
                if total >= BYTE_CAP and elapsed >= WARMUP_S + MIN_STEADY_S:
                    capped = True
                    break
                if "at" in limit or not any(t.is_alive() for t in threads):
                    break
        finally:
            stop.set()
            for conn in conns:          # fecha os sockets para liberar threads presas em leitura/escrita
                try:
                    if conn is not None and conn.sock is not None:
                        conn.sock.close()
                except OSError:
                    pass
            for t in threads:
                t.join(2.0)
        if cancelled:
            raise Cancelled()
        total = sum(counts)
        warmup = min(WARMUP_S, self.duration_s * 0.25)
        notes: List[str] = []
        if "at" in limit:
            # Só vale o que foi medido antes da recusa; depois dela as conexões vão parando.
            samples = [s for s in samples if s[0] <= limit["at"]]
            steady = (samples[-1][0] - warmup) if samples else 0.0
            if total == 0 or steady < MIN_STEADY_S:
                wait = limit.get("retry_after")
                raise RateLimited(
                    "A Cloudflare limitou o uso do teste de %s para este endereço%s."
                    % (phase, " (libera em cerca de %d min)" % max(1, round(wait / 60.0)) if wait else ""),
                    wait)
            notes.append("A Cloudflare atingiu a cota de uso durante o %s; o resultado usa os %.1f s "
                         "medidos antes disso." % (phase, steady))
        elif total == 0:
            reason = errors[0] if errors else "nenhum dado trafegou"
            raise SpeedTestError("A fase de %s falhou: %s." % (phase, reason))
        if capped:
            notes.append("Fase de %s encerrada ao atingir %d MB, para poupar dados." % (phase, BYTE_CAP // 1_000_000))
        rate = steady_rate_mbps(samples, warmup)
        return {"mbps": round(rate, 2) if rate is not None else None, "bytes": total,
                "series": series, "errors": notes, "started": started_wall,
                "ended": int(time.time() * 1000), "retry_after": limit.get("retry_after")}

    # ------------------------------------------------------------------- run
    def run(self) -> dict:
        self.on_progress({"phase": "preparing", "progress": 0.0})
        meta = self.fetch_meta()
        self._check_cancel()
        latency = self.measure_latency()
        self._check_cancel()
        download = self._transfer("download")
        self._check_cancel()
        time.sleep(0.5)
        upload = self._transfer("upload")
        return {
            "engine": self.name, "server": meta["server"], "meta": meta,
            "ping_ms": latency["ping_ms"], "jitter_ms": latency["jitter_ms"],
            "download_mbps": download["mbps"], "upload_mbps": upload["mbps"],
            "bytes_down": download["bytes"], "bytes_up": upload["bytes"],
            "phases": {"download": (download["started"], download["ended"]),
                       "upload": (upload["started"], upload["ended"])},
            "series": {"download": download["series"], "upload": upload["series"]},
            "warnings": (download["errors"] + upload["errors"])[:5],
            "retry_after_s": download.get("retry_after"),
            "method": "%d conexões, %.0f s por fase" % (self.connections, self.duration_s),
        }

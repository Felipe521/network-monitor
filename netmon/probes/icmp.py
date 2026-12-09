"""Ping ICMP.

No Windows o eco é enviado pela API ICMP do sistema (``icmp_win``). No macOS um processo comum pode abrir um socket ICMP do tipo datagrama
(``SOCK_DGRAM`` + ``IPPROTO_ICMP``) sem privilégios de root. Isso permite medir
latência sem criar um processo ``ping`` a cada ciclo. Se o socket não puder ser
aberto, ``make_pinger`` devolve uma implementação que usa ``/sbin/ping``.

O instante de chegada de cada resposta é o registrado pelo kernel
(``SO_TIMESTAMP``), não o momento em que este processo consegue ler o pacote.
Assim a latência medida não aumenta quando o próprio monitor está ocupado — ao
iniciar, ao responder à interface ou durante um teste de velocidade.
"""

import errno
import logging
import os
import re
import select
import socket
import struct
import subprocess
import sys
import threading
import time
from typing import Dict, List, Optional

log = logging.getLogger(__name__)

ICMP_ECHO_REQUEST = 8
ICMP_ECHO_REPLY = 0
_HEADER = struct.Struct("!BBHHH")

# Valores do macOS (o módulo ``socket`` do Python não os expõe nesta plataforma).
SO_TIMESTAMP = 0x0400
SCM_TIMESTAMP = 0x02
_TIMEVAL = struct.Struct("=qi")          # struct timeval do macOS em 64 bits: segundos, microssegundos
_KERNEL_SLACK_MS = 1.0


def kernel_rtt_ms(ancdata, wall_sent: float, user_rtt_ms: float) -> Optional[float]:
    """Latência pelo horário de chegada que o kernel anexou ao pacote.

    Devolve ``None`` quando o horário não veio ou não é plausível: a chegada não
    pode ser anterior ao envio nem posterior à leitura. Isso cobre um ajuste do
    relógio do sistema entre o envio e a resposta; nesse caso vale a medição
    feita pelo relógio do processo.
    """
    for level, kind, data in ancdata or ():
        if level == socket.SOL_SOCKET and kind == SCM_TIMESTAMP and len(data) >= _TIMEVAL.size:
            sec, usec = _TIMEVAL.unpack(data[:_TIMEVAL.size])
            rtt = (sec + usec / 1e6 - wall_sent) * 1000.0
            if 0.0 <= rtt <= user_rtt_ms + _KERNEL_SLACK_MS:
                return rtt
            return None
    return None


def checksum(data: bytes) -> int:
    """Checksum de 16 bits em complemento de um (RFC 1071)."""
    if len(data) % 2:
        data += b"\x00"
    total = sum(struct.unpack("!%dH" % (len(data) // 2), data))
    total = (total >> 16) + (total & 0xFFFF)
    total += total >> 16
    return (~total) & 0xFFFF


def build_echo_request(ident: int, seq: int, payload: bytes = b"") -> bytes:
    header = _HEADER.pack(ICMP_ECHO_REQUEST, 0, 0, ident & 0xFFFF, seq & 0xFFFF)
    csum = checksum(header + payload)
    return _HEADER.pack(ICMP_ECHO_REQUEST, 0, csum, ident & 0xFFFF, seq & 0xFFFF) + payload


def parse_echo_reply(packet: bytes) -> Optional[dict]:
    """Extrai tipo, id e sequência. Aceita pacote com ou sem cabeçalho IP."""
    if len(packet) >= 20 and (packet[0] >> 4) == 4:
        ihl = (packet[0] & 0x0F) * 4
        packet = packet[ihl:]
    if len(packet) < _HEADER.size:
        return None
    kind, code, _csum, ident, seq = _HEADER.unpack(packet[:_HEADER.size])
    return {"type": kind, "code": code, "id": ident, "seq": seq}


class IcmpPinger:
    """Envia ecos ICMP para vários destinos IPv4 pelo mesmo socket."""

    native = True
    label = "ICMP nativo"

    def __init__(self) -> None:
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP)
        self._sock.setblocking(False)
        try:
            self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 262144)
        except OSError:
            pass
        self.kernel_timestamps = False
        if sys.platform == "darwin":
            try:
                self._sock.setsockopt(socket.SOL_SOCKET, SO_TIMESTAMP, 1)
                self.kernel_timestamps = True
            except OSError:
                log.debug("ICMP: SO_TIMESTAMP indisponível; usando o relógio do processo.")
        self._ident = struct.unpack("!H", os.urandom(2))[0]
        self._seq = 0
        self._lock = threading.Lock()
        self._payload = b"netmon-" + b"\x55" * 25  # 32 bytes de carga

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass

    def _drain(self) -> None:
        while True:
            try:
                self._sock.recvfrom(2048)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                return

    def ping_many(self, hosts: List[str], timeout: float = 1.0, pace: float = 0.0) -> Dict[str, Optional[float]]:
        """Devolve {host: rtt_ms ou None}. ``hosts`` são IPv4 literais.

        ``pace`` espaça os envios (usado na varredura de dispositivos para não
        disparar centenas de pacotes no mesmo instante).
        """
        results: Dict[str, Optional[float]] = {h: None for h in hosts}
        if not hosts:
            return results
        with self._lock:
            self._drain()
            pending: Dict[tuple, tuple] = {}     # (host, seq) → (relógio do processo, relógio do sistema)
            queue = list(dict.fromkeys(hosts))
            deadline = None
            next_send = time.perf_counter()
            while True:
                now = time.perf_counter()
                while queue and now >= next_send:
                    host = queue.pop(0)
                    self._seq = (self._seq + 1) & 0xFFFF
                    packet = build_echo_request(self._ident, self._seq, self._payload)
                    try:
                        stamp = (time.perf_counter(), time.time())
                        self._sock.sendto(packet, (host, 0))
                        pending[(host, self._seq)] = stamp
                    except OSError as exc:
                        if exc.errno not in (errno.EHOSTUNREACH, errno.ENETUNREACH, errno.ENETDOWN,
                                             errno.EHOSTDOWN, errno.EADDRNOTAVAIL, errno.ENOBUFS):
                            log.debug("ICMP: falha ao enviar para %s: %s", host, exc)
                    next_send = time.perf_counter() + pace
                    now = time.perf_counter()
                    if pace:
                        break
                if not queue and deadline is None:
                    deadline = time.perf_counter() + timeout
                if not queue and not pending:
                    break
                if deadline is not None:
                    wait = deadline - time.perf_counter()
                    if wait <= 0:
                        break
                else:
                    wait = max(0.0, next_send - time.perf_counter())
                try:
                    readable, _, _ = select.select([self._sock], [], [], min(wait, 0.25))
                except (OSError, ValueError):
                    break
                if not readable:
                    continue
                while True:
                    try:
                        if self.kernel_timestamps:
                            data, ancdata, _flags, addr = self._sock.recvmsg(2048, 64)
                        else:
                            (data, addr), ancdata = self._sock.recvfrom(2048), ()
                    except (BlockingIOError, InterruptedError):
                        break
                    except OSError:
                        break
                    received = time.perf_counter()
                    reply = parse_echo_reply(data)
                    if not reply or reply["type"] != ICMP_ECHO_REPLY or reply["id"] != self._ident:
                        continue
                    sent = pending.pop((addr[0], reply["seq"]), None)
                    if sent is not None:
                        rtt = (received - sent[0]) * 1000.0
                        kernel = kernel_rtt_ms(ancdata, sent[1], rtt)
                        results[addr[0]] = round(rtt if kernel is None else kernel, 3)
        return results

    def ping(self, host: str, timeout: float = 1.0) -> Optional[float]:
        return self.ping_many([host], timeout).get(host)


_TIME_RE = re.compile(r"time[=<]([\d.]+)\s*ms")


def parse_ping_output(text: str) -> Optional[float]:
    match = _TIME_RE.search(text or "")
    return float(match.group(1)) if match else None


class SubprocessPinger:
    """Reserva: usa ``/sbin/ping`` (um processo por destino, em paralelo)."""

    native = False
    label = "/sbin/ping"

    def close(self) -> None:
        pass

    def _one(self, host: str, timeout: float, results: dict) -> None:
        try:
            proc = subprocess.run(
                ["/sbin/ping", "-n", "-c", "1", "-W", str(int(timeout * 1000)), host],
                capture_output=True, text=True, timeout=timeout + 2.0)
            results[host] = parse_ping_output(proc.stdout) if proc.returncode == 0 else None
        except (OSError, subprocess.SubprocessError):
            results[host] = None

    def ping_many(self, hosts: List[str], timeout: float = 1.0, pace: float = 0.0) -> Dict[str, Optional[float]]:
        results: Dict[str, Optional[float]] = {h: None for h in hosts}
        threads = []
        for host in dict.fromkeys(hosts):
            t = threading.Thread(target=self._one, args=(host, timeout, results), daemon=True)
            t.start()
            threads.append(t)
            if pace:
                time.sleep(pace)
        for t in threads:
            t.join(timeout + 3.0)
        return results

    def ping(self, host: str, timeout: float = 1.0) -> Optional[float]:
        return self.ping_many([host], timeout).get(host)


def make_pinger():
    """Pinger nativo quando possível; senão, o ``ping`` do sistema."""
    if sys.platform == "win32":
        from .icmp_win import WindowsPinger
        return WindowsPinger()
    try:
        return IcmpPinger()
    except (OSError, AttributeError) as exc:
        log.warning("ICMP nativo indisponível (%s); usando /sbin/ping.", exc)
        return SubprocessPinger()

"""Sondas TCP: tempo de conexão (handshake), usado como reserva quando o ICMP é bloqueado."""

import errno
import select
import socket
import time
from typing import List, Optional, Tuple


def tcp_connect_ms(host: str, port: int, timeout: float = 1.0) -> Optional[float]:
    """Tempo do handshake TCP em ms, ou None se não conectar no prazo."""
    start = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return round((time.perf_counter() - start) * 1000.0, 3)
    except OSError:
        return None


def tcp_connect_any(targets: List[Tuple[str, int]], timeout: float = 1.0) -> Optional[float]:
    """Conecta a vários destinos IPv4 em paralelo e devolve o tempo do primeiro que responder.

    Serve para responder "há conectividade?" sem depender de ICMP e sem somar
    os tempos limite de cada destino.
    """
    socks = {}
    start = time.perf_counter()
    try:
        for host, port in targets:
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s.setblocking(False)
                err = s.connect_ex((host, port))
                if err not in (0, errno.EINPROGRESS, errno.EWOULDBLOCK):
                    s.close()
                    continue
                socks[s] = (host, port)
            except OSError:
                continue
        deadline = start + timeout
        while socks:
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                return None
            try:
                _, writable, _ = select.select([], list(socks), [], remaining)
            except (OSError, ValueError):
                return None
            for s in writable:
                if s.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR) == 0:
                    return round((time.perf_counter() - start) * 1000.0, 3)
                socks.pop(s, None)
                s.close()
        return None
    finally:
        for s in socks:
            try:
                s.close()
            except OSError:
                pass

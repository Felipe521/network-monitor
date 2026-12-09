"""Ping e traceroute no Windows pela API ICMP do sistema (``IcmpSendEcho``).

No Windows um processo comum não pode abrir socket ICMP; quem envia o eco é o
próprio sistema, pela biblioteca ``iphlpapi`` — a mesma que o comando ``ping``
usa. Funciona sem privilégio de administrador e não depende do idioma do
Windows (nada de ler a saída traduzida do ``ping`` ou do ``tracert``).

Precisão: o Windows informa a latência em milissegundos inteiros, truncados (o
``ping`` mostra "<1ms" quando o valor é 0). O valor real está, portanto, entre
``n`` e ``n + 1`` ms. O relógio de alta resolução deste processo mede a mesma
chamada com mais detalhe, mas inclui o tempo da própria chamada; o resultado
usa essa medida quando ela cabe no intervalo informado pelo sistema e, se não
couber, fica no limite do intervalo. Assim o número nunca sai do que o Windows
mediu.
"""

import ctypes
import logging
import socket
import threading
import time
from ctypes import wintypes
from typing import Callable, Dict, List, Optional, Tuple

log = logging.getLogger(__name__)

IP_SUCCESS = 0
IP_DEST_NET_UNREACHABLE = 11002
IP_DEST_HOST_UNREACHABLE = 11003
IP_DEST_PROT_UNREACHABLE = 11004
IP_DEST_PORT_UNREACHABLE = 11005
IP_REQ_TIMED_OUT = 11010
IP_TTL_EXPIRED_TRANSIT = 11013
IP_TTL_EXPIRED_REASSEM = 11014
UNREACHABLE = {IP_DEST_NET_UNREACHABLE, IP_DEST_HOST_UNREACHABLE, IP_DEST_PROT_UNREACHABLE,
               IP_DEST_PORT_UNREACHABLE}

MAX_PARALLEL = 64          # ecos simultâneos (cada um ocupa uma thread enquanto espera)
PAYLOAD = b"netmon-" + b"\x55" * 25   # 32 bytes, como o ping do Windows


class IP_OPTION_INFORMATION(ctypes.Structure):
    _fields_ = [("Ttl", ctypes.c_ubyte), ("Tos", ctypes.c_ubyte), ("Flags", ctypes.c_ubyte),
                ("OptionsSize", ctypes.c_ubyte), ("OptionsData", ctypes.c_void_p)]


class ICMP_ECHO_REPLY(ctypes.Structure):
    _fields_ = [("Address", wintypes.ULONG), ("Status", wintypes.ULONG), ("RoundTripTime", wintypes.ULONG),
                ("DataSize", wintypes.USHORT), ("Reserved", wintypes.USHORT), ("Data", ctypes.c_void_p),
                ("Options", IP_OPTION_INFORMATION)]


def ip_to_addr(ip: str) -> int:
    """IPv4 em texto → ``IPAddr`` (o valor de 32 bits na ordem de bytes da rede, como em ``in_addr``)."""
    return int.from_bytes(socket.inet_aton(ip), "little")


def addr_to_ip(addr: int) -> str:
    return socket.inet_ntoa(int(addr).to_bytes(4, "little"))


def refine_rtt(reported_ms: int, elapsed_ms: float) -> float:
    """Latência dentro do intervalo [n, n + 1) informado pelo Windows (ver o topo do módulo)."""
    low = float(reported_ms)
    return round(min(max(elapsed_ms, low), low + 0.999), 3)


def reply_status(returned: int, reply: ICMP_ECHO_REPLY, last_error: int) -> int:
    """Situação do eco: a da resposta no buffer, ou o erro da chamada quando não veio resposta."""
    if returned > 0 or reply.Address:
        return int(reply.Status)
    return int(last_error or IP_REQ_TIMED_OUT)


class _Api:
    """Funções da ``iphlpapi`` com tipos declarados (carregadas uma vez)."""

    def __init__(self) -> None:
        dll = ctypes.WinDLL("iphlpapi", use_last_error=True)
        self.create = dll.IcmpCreateFile
        self.create.argtypes = []
        self.create.restype = wintypes.HANDLE
        self.close = dll.IcmpCloseHandle
        self.close.argtypes = [wintypes.HANDLE]
        self.close.restype = wintypes.BOOL
        self.send = dll.IcmpSendEcho
        self.send.argtypes = [wintypes.HANDLE, wintypes.ULONG, ctypes.c_void_p, wintypes.WORD,
                              ctypes.POINTER(IP_OPTION_INFORMATION), ctypes.c_void_p, wintypes.DWORD,
                              wintypes.DWORD]
        self.send.restype = wintypes.DWORD


_api: Optional[_Api] = None
_api_lock = threading.Lock()
INVALID_HANDLE = ctypes.c_void_p(-1).value


def api() -> _Api:
    global _api
    with _api_lock:
        if _api is None:
            _api = _Api()
        return _api


def echo(ip: str, timeout: float, ttl: Optional[int] = None) -> Tuple[int, Optional[str], Optional[float]]:
    """Um eco ICMP. Devolve (situação, endereço que respondeu, latência em ms)."""
    a = api()
    handle = a.create()
    if not handle or handle == INVALID_HANDLE:
        raise OSError(ctypes.get_last_error(), "IcmpCreateFile falhou")
    try:
        options = IP_OPTION_INFORMATION(Ttl=ttl or 128)
        size = ctypes.sizeof(ICMP_ECHO_REPLY) + len(PAYLOAD) + 8 + 64
        buffer = ctypes.create_string_buffer(size)
        request = ctypes.create_string_buffer(PAYLOAD, len(PAYLOAD))
        wait_ms = max(1, int(timeout * 1000))
        start = time.perf_counter()
        returned = a.send(handle, ip_to_addr(ip), request, len(PAYLOAD), ctypes.byref(options),
                          buffer, size, wait_ms)
        elapsed = (time.perf_counter() - start) * 1000.0
        error = ctypes.get_last_error() if returned == 0 else 0
    finally:
        a.close(handle)
    reply = ICMP_ECHO_REPLY.from_buffer_copy(buffer.raw[:ctypes.sizeof(ICMP_ECHO_REPLY)])
    status = reply_status(returned, reply, error)
    responder = addr_to_ip(reply.Address) if reply.Address else None
    rtt = refine_rtt(reply.RoundTripTime, elapsed) if responder else None
    return status, responder, rtt


class WindowsPinger:
    """Mesma interface do pinger do macOS: ``ping_many`` devolve {host: ms ou None}."""

    native = True
    label = "ICMP nativo (Windows)"

    def __init__(self, send: Optional[Callable] = None) -> None:
        self._send = send or echo
        if send is None:
            api()   # falha já na criação se a biblioteca não existir

    def close(self) -> None:
        pass

    def _one(self, host: str, timeout: float, results: dict) -> None:
        try:
            status, responder, rtt = self._send(host, timeout)
        except OSError as exc:
            log.debug("ICMP: falha ao enviar para %s: %s", host, exc)
            return
        if status == IP_SUCCESS and responder == host:
            results[host] = rtt

    def ping_many(self, hosts: List[str], timeout: float = 1.0, pace: float = 0.0) -> Dict[str, Optional[float]]:
        """``pace`` espaça os envios (usado na varredura de dispositivos)."""
        results: Dict[str, Optional[float]] = {h: None for h in hosts}
        slots = threading.Semaphore(MAX_PARALLEL)
        threads = []

        def work(host: str) -> None:
            try:
                self._one(host, timeout, results)
            finally:
                slots.release()

        for host in dict.fromkeys(hosts):
            slots.acquire()
            thread = threading.Thread(target=work, args=(host,), daemon=True, name="netmon-icmp")
            thread.start()
            threads.append(thread)
            if pace:
                time.sleep(pace)
        for thread in threads:
            thread.join(timeout + 2.0)
        return results

    def ping(self, host: str, timeout: float = 1.0) -> Optional[float]:
        return self.ping_many([host], timeout).get(host)


def trace(host: str, max_hops: int = 15, timeout: float = 1.0, send: Optional[Callable] = None) -> dict:
    """Traceroute com um eco por salto, aumentando o TTL até chegar ao destino."""
    send = send or echo
    hops: List[dict] = []
    reached = False
    for ttl in range(1, max_hops + 1):
        try:
            status, responder, rtt = send(host, timeout, ttl)
        except OSError as exc:
            return {"target": host, "hops": hops, "reached": False,
                    "error": "O Windows recusou o envio do eco ICMP: %s" % exc}
        if status == IP_SUCCESS and responder == host:
            hops.append({"hop": ttl, "ip": host, "ms": rtt})
            reached = True
            break
        if status in (IP_TTL_EXPIRED_TRANSIT, IP_TTL_EXPIRED_REASSEM) or status in UNREACHABLE:
            hops.append({"hop": ttl, "ip": responder, "ms": rtt})
            if status in UNREACHABLE:
                break
        else:
            hops.append({"hop": ttl, "ip": None, "ms": None})
    return {"target": host, "hops": hops, "reached": reached, "error": None}

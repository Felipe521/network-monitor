"""Consultas DNS diretas (UDP), montadas à mão.

Perguntar direto ao resolvedor — em vez de usar ``getaddrinfo`` — mede o tempo
real de resposta de cada servidor e ignora o cache do sistema, que responderia em
0 ms e esconderia um DNS lento ou fora do ar.
"""

import ipaddress
import os
import socket
import struct
import time
from typing import List, Optional, Tuple

QTYPES = {"A": 1, "PTR": 12, "AAAA": 28}
RCODES = {0: "NOERROR", 1: "FORMERR", 2: "SERVFAIL", 3: "NXDOMAIN", 4: "NOTIMP", 5: "REFUSED"}


def encode_name(name: str) -> bytes:
    out = b""
    for label in name.strip(".").split("."):
        raw = label.encode("idna") if not label.isascii() else label.encode("ascii")
        if not 0 < len(raw) < 64:
            raise ValueError("rótulo DNS inválido: %r" % label)
        out += bytes([len(raw)]) + raw
    return out + b"\x00"


def build_query(name: str, qtype: str = "A", tid: Optional[int] = None, qclass: int = 1) -> Tuple[int, bytes]:
    if tid is None:
        tid = struct.unpack("!H", os.urandom(2))[0]
    header = struct.pack("!HHHHHH", tid, 0x0100, 1, 0, 0, 0)  # RD=1, uma pergunta
    return tid, header + encode_name(name) + struct.pack("!HH", QTYPES[qtype], qclass)


def _read_name(data: bytes, offset: int, depth: int = 0) -> Tuple[str, int]:
    labels: List[str] = []
    jumped_to = None
    while True:
        if offset >= len(data) or depth > 12:
            raise ValueError("nome DNS truncado")
        length = data[offset]
        if length == 0:
            offset += 1
            break
        if length & 0xC0 == 0xC0:  # ponteiro de compressão
            if offset + 1 >= len(data):
                raise ValueError("ponteiro DNS truncado")
            pointer = ((length & 0x3F) << 8) | data[offset + 1]
            if jumped_to is None:
                jumped_to = offset + 2
            offset = pointer
            depth += 1
            continue
        offset += 1
        labels.append(data[offset:offset + length].decode("ascii", "replace"))
        offset += length
    return ".".join(labels), (jumped_to if jumped_to is not None else offset)


def parse_response(data: bytes) -> dict:
    """Decodifica o essencial de uma resposta: id, rcode e registros A/AAAA/PTR."""
    if len(data) < 12:
        raise ValueError("resposta DNS curta demais")
    tid, flags, qd, an, _ns, _ar = struct.unpack("!HHHHHH", data[:12])
    offset = 12
    for _ in range(qd):
        _, offset = _read_name(data, offset)
        offset += 4
    answers = []
    for _ in range(an):
        try:
            _, offset = _read_name(data, offset)
            rtype, _rclass, _ttl, rdlen = struct.unpack("!HHIH", data[offset:offset + 10])
            offset += 10
            rdata = data[offset:offset + rdlen]
            if rtype == 1 and rdlen == 4:
                answers.append(("A", socket.inet_ntoa(rdata)))
            elif rtype == 28 and rdlen == 16:
                answers.append(("AAAA", socket.inet_ntop(socket.AF_INET6, rdata)))
            elif rtype == 12:
                answers.append(("PTR", _read_name(data, offset)[0]))
            offset += rdlen
        except (struct.error, ValueError, OSError):
            break
    rcode = flags & 0x0F
    return {"id": tid, "rcode": rcode, "rcode_name": RCODES.get(rcode, str(rcode)),
            "is_response": bool(flags & 0x8000), "answers": answers}


def reverse_name(ip: str) -> str:
    return ipaddress.ip_address(ip).reverse_pointer


def query(server: str, name: str, qtype: str = "A", timeout: float = 2.0, port: int = 53) -> dict:
    """Consulta ``name`` em ``server``. Devolve dict com ok, ms, rcode, answers e error."""
    result = {"ok": False, "ms": None, "rcode": None, "answers": [], "error": None}
    try:
        family = socket.AF_INET6 if ":" in server else socket.AF_INET
        addr = socket.getaddrinfo(server, port, family, socket.SOCK_DGRAM)[0][4]
        tid, packet = build_query(name, qtype)
    except (OSError, ValueError, UnicodeError) as exc:
        result["error"] = "endereço inválido: %s" % exc
        return result
    sock = socket.socket(family, socket.SOCK_DGRAM)
    try:
        start = time.perf_counter()
        deadline = start + timeout
        sock.sendto(packet, addr)
        while True:
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                result["error"] = "sem resposta em %.0f ms" % (timeout * 1000)
                return result
            sock.settimeout(remaining)
            data, _ = sock.recvfrom(4096)
            elapsed = (time.perf_counter() - start) * 1000.0
            try:
                parsed = parse_response(data)
            except ValueError:
                continue
            if parsed["id"] != tid or not parsed["is_response"]:
                continue  # resposta de outra consulta
            result["ms"] = round(elapsed, 2)
            result["rcode"] = parsed["rcode_name"]
            result["answers"] = parsed["answers"]
            # NXDOMAIN também prova que o servidor está respondendo.
            result["ok"] = parsed["rcode"] in (0, 3)
            if not result["ok"]:
                result["error"] = "servidor respondeu %s" % parsed["rcode_name"]
            return result
    except socket.timeout:
        result["error"] = "sem resposta em %.0f ms" % (timeout * 1000)
    except OSError as exc:
        result["error"] = "falha de rede: %s" % (exc.strerror or exc)
    finally:
        sock.close()
    return result


def reverse_lookup(server: str, ip: str, timeout: float = 1.0) -> Optional[str]:
    """Nome reverso (PTR) de ``ip`` segundo ``server``, ou None."""
    res = query(server, reverse_name(ip), "PTR", timeout)
    for rtype, value in res["answers"]:
        if rtype == "PTR" and value:
            return value.rstrip(".")
    return None

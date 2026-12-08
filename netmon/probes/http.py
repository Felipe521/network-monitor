"""Verificação de disponibilidade de serviços por HTTP(S)."""

import http.client
import socket
import ssl
import time
from typing import Optional
from urllib.parse import urlsplit

from .. import USER_AGENT

_CTX: Optional[ssl.SSLContext] = None


def ssl_context() -> ssl.SSLContext:
    global _CTX
    if _CTX is None:
        _CTX = ssl.create_default_context()
    return _CTX


def http_check(url: str, timeout: float = 6.0) -> dict:
    """Faz um GET leve e mede o tempo total até o cabeçalho da resposta.

    ``ok`` é verdadeiro para qualquer status < 500: um 403 ou 404 ainda prova
    que o serviço está no ar e alcançável — o que se quer saber aqui.
    """
    result = {"ok": False, "ms": None, "status": None, "error": None}
    parts = urlsplit(url)
    host = parts.hostname
    if not host or parts.scheme not in ("http", "https"):
        result["error"] = "URL inválida"
        return result
    path = (parts.path or "/") + ("?" + parts.query if parts.query else "")
    conn = None
    start = time.perf_counter()
    try:
        if parts.scheme == "https":
            conn = http.client.HTTPSConnection(host, parts.port or 443, timeout=timeout, context=ssl_context())
        else:
            conn = http.client.HTTPConnection(host, parts.port or 80, timeout=timeout)
        conn.request("GET", path, headers={"User-Agent": USER_AGENT, "Accept": "*/*", "Connection": "close"})
        resp = conn.getresponse()
        result["ms"] = round((time.perf_counter() - start) * 1000.0, 1)
        result["status"] = resp.status
        result["ok"] = resp.status < 500
        if not result["ok"]:
            result["error"] = "HTTP %d" % resp.status
        resp.read(256)
    except socket.gaierror:
        result["error"] = "nome não resolvido (DNS)"
    except socket.timeout:
        result["error"] = "tempo esgotado (%.0f s)" % timeout
    except ssl.SSLError as exc:
        result["error"] = "erro TLS: %s" % (getattr(exc, "reason", None) or exc)
    except (OSError, http.client.HTTPException) as exc:
        result["error"] = "falha de conexão: %s" % (getattr(exc, "strerror", None) or exc)
    finally:
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass
    return result


def https_get_text(host: str, path: str, timeout: float = 5.0, family: int = socket.AF_INET,
                   connect_host: Optional[str] = None) -> Optional[str]:
    """GET HTTPS forçando a família de endereços (IPv4 ou IPv6).

    Usado para descobrir o IP público de cada família. ``connect_host`` permite
    conectar a um IP literal mantendo ``host`` como nome do certificado.
    """
    sock = None
    try:
        infos = socket.getaddrinfo(connect_host or host, 443, family, socket.SOCK_STREAM)
        sock = socket.socket(family, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        sock.connect(infos[0][4])
        tls = ssl_context().wrap_socket(sock, server_hostname=host)
        sock = tls
        request = ("GET %s HTTP/1.1\r\nHost: %s\r\nUser-Agent: %s\r\nAccept: */*\r\nConnection: close\r\n\r\n"
                   % (path, host, USER_AGENT))
        tls.sendall(request.encode("ascii"))
        chunks = []
        total = 0
        while total < 65536:
            data = tls.recv(4096)
            if not data:
                break
            chunks.append(data)
            total += len(data)
        raw = b"".join(chunks)
        head, _, body = raw.partition(b"\r\n\r\n")
        if not head.startswith(b"HTTP/1.") or b" 200 " not in head.split(b"\r\n", 1)[0]:
            return None
        if b"transfer-encoding: chunked" in head.lower():
            body = _dechunk(body)
        return body.decode("utf-8", "replace")
    except (OSError, ssl.SSLError, ValueError, IndexError):
        return None
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


def _dechunk(body: bytes) -> bytes:
    out = b""
    while body:
        line, _, rest = body.partition(b"\r\n")
        try:
            size = int(line.split(b";")[0].strip() or b"0", 16)
        except ValueError:
            break
        if size == 0:
            break
        out += rest[:size]
        body = rest[size + 2:]
    return out

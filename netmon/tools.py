"""Verificações sob demanda: rajada de pings, DNS, serviços e rota (traceroute).

Complementam o monitoramento contínuo quando o usuário quer um retrato
imediato, por exemplo no meio de um problema.
"""

import re
import threading
import time
from typing import Dict, List, Optional

from . import stats
from .config import is_ipv4
from .probes import dns as dns_probe
from .probes import icmp
from .probes.http import http_check
from .storage import GATEWAY, now_ms
from .system import osinfo
from .system.cmd import run

_HOP_RE = re.compile(r"^\s*(\d+)\s+(.*)$")
_RTT_RE = re.compile(r"([\d.]+)\s*ms")
_IP_RE = re.compile(r"(\d+\.\d+\.\d+\.\d+)")


def parse_traceroute(text: Optional[str]) -> List[dict]:
    """Saída do ``traceroute -n -q 1`` → lista de saltos {hop, ip, ms}."""
    hops: List[dict] = []
    for line in (text or "").splitlines():
        m = _HOP_RE.match(line)
        if not m:
            continue
        rest = m.group(2)
        ip = _IP_RE.search(rest)
        rtt = _RTT_RE.search(rest)
        hops.append({"hop": int(m.group(1)), "ip": ip.group(1) if ip else None,
                     "ms": float(rtt.group(1)) if rtt else None})
    return hops


def traceroute(host: str, max_hops: int = 15) -> dict:
    if not is_ipv4(host):
        return {"target": host, "hops": [], "error": "O destino precisa ser um endereço IPv4."}
    if osinfo.IS_WINDOWS:
        from .probes import icmp_win
        return icmp_win.trace(host, max_hops)
    out = run(["/usr/sbin/traceroute", "-n", "-q", "1", "-w", "1", "-m", str(max_hops), host], timeout=max_hops * 2 + 6)
    if out is None:
        return {"target": host, "hops": [], "error": "O traceroute não respondeu a tempo."}
    hops = parse_traceroute(out)
    return {"target": host, "hops": hops, "reached": any(h["ip"] == host for h in hops), "error": None}


def ping_burst(targets: Dict[str, str], count: int = 10, gap_s: float = 0.2) -> Dict[str, dict]:
    """``count`` ecos para cada destino. ``targets`` mapeia chave → IPv4."""
    series: Dict[str, List[Optional[float]]] = {key: [] for key in targets}
    pinger = icmp.make_pinger()
    try:
        # Eco de aquecimento, descartado: acorda o rádio Wi-Fi para a primeira medida não sair inflada.
        pinger.ping_many(list(targets.values())[:1], timeout=0.3)
        for _ in range(count):
            replies = pinger.ping_many(list(targets.values()), timeout=1.0)
            for key, ip in targets.items():
                series[key].append(replies.get(ip))
            time.sleep(gap_s)
    finally:
        pinger.close()
    out = {}
    for key, rtts in series.items():
        ok = [r for r in rtts if r is not None]
        out[key] = {"ip": targets[key], "sent": len(rtts), "recv": len(ok),
                    "avg": round(stats.mean(ok), 2) if ok else None,
                    "min": round(min(ok), 2) if ok else None, "max": round(max(ok), 2) if ok else None,
                    "jitter": round(stats.jitter(rtts), 2) if stats.jitter(rtts) is not None else None,
                    "loss": stats.loss_pct(len(rtts), len(ok))}
    return out


def quick_check(engine) -> dict:
    """Retrato imediato da conexão, medido agora (não usa o histórico)."""
    settings = engine.settings
    info = dict(engine.netinfo)
    names = engine.target_names()
    targets: Dict[str, str] = {}
    for key, meta in names.items():
        host = meta.get("host")
        if host and is_ipv4(host):
            targets[key] = host
    result: dict = {"ts": now_ms(), "ping": {}, "dns": [], "http": [], "route": None, "names": names}

    def do_ping() -> None:
        if targets:
            result["ping"] = ping_burst(targets)

    def do_dns() -> None:
        hostname = settings.get("monitor.dns_hostnames")[0]
        resolvers = [("system", s, "DNS do sistema") for s in (info.get("dns") or [])[:3]]
        resolvers += [("reference", r["host"], r["name"])
                      for r in settings.get("monitor.dns_reference_resolvers") if r["enabled"]]
        for kind, server, name in resolvers:
            res = dns_probe.query(server, hostname, "A", timeout=2.0)
            result["dns"].append({"resolver": server, "name": name, "kind": kind, "hostname": hostname,
                                  "ms": res["ms"], "ok": res["ok"], "error": res["error"]})

    def do_http() -> None:
        for t in settings.get("monitor.http_targets"):
            if t["enabled"]:
                res = http_check(t["url"], timeout=6.0)
                result["http"].append({"name": t["name"], "target": t["url"], "ms": res["ms"],
                                       "status": res["status"], "ok": res["ok"], "error": res["error"]})

    def do_route() -> None:
        external = [ip for key, ip in targets.items() if key != GATEWAY]
        result["route"] = traceroute(external[0] if external else "1.1.1.1")

    # A rajada de pings roda sozinha: medir latência enquanto outras sondas abrem conexões
    # e processos no mesmo instante contamina o resultado com atrasos do próprio monitor.
    do_ping()
    threads = [threading.Thread(target=fn, daemon=True) for fn in (do_dns, do_http, do_route)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(45.0)
    result["duration_s"] = round((now_ms() - result["ts"]) / 1000.0, 1)
    return result

"""Relatórios do período e exportação em CSV."""

import csv
import io
import time
from typing import Dict, List, Optional, Tuple

from . import stats
from .storage import GATEWAY, INTERNET, RANGES, now_ms

RANGE_LABELS = {"15m": "Últimos 15 minutos", "1h": "Última hora", "24h": "Últimas 24 horas",
                "7d": "Últimos 7 dias", "30d": "Últimos 30 dias"}


def _iso(ts: Optional[int]) -> str:
    return "" if ts is None else time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts / 1000.0))


def build_report(storage, settings, range_key: str, target_names: Optional[Dict[str, dict]] = None,
                 now: Optional[int] = None) -> dict:
    if range_key not in RANGES:
        raise ValueError("Intervalo desconhecido: %s" % range_key)
    now = now_ms() if now is None else now
    seconds = RANGES[range_key][0]
    frm, to = now - seconds * 1000, now + 1
    names = target_names or {}
    busy = storage.speedtest_windows(frm, to)
    raw = storage.ping_summary(frm, to)
    clean = storage.ping_summary(frm, to, exclude=busy)
    inet_all = raw.get(INTERNET)
    inet = clean.get(INTERNET)

    outages = storage.outages(frm, to, limit=5000)
    downtime = sum(o["duration_s"] for o in outages)
    if inet_all and inet_all["sent"]:
        if inet_all.get("source") == "amostras":
            span = storage.query("SELECT MIN(ts) AS a, MAX(ts) AS b FROM ping_samples WHERE ts >= ? AND ts < ?",
                                 (frm, to))[0]
            monitored_s = ((span["b"] - span["a"]) / 1000.0) if span["a"] is not None else 0.0
        else:
            minutes = storage.query("SELECT COUNT(*) AS n FROM ping_minute WHERE target = ? AND ts >= ? AND ts < ?",
                                    (INTERNET, frm, to))[0]["n"]
            monitored_s = minutes * 60.0
        availability = 100.0 * inet_all["recv"] / inet_all["sent"]
    else:
        monitored_s, availability = 0.0, None

    targets = []
    for key, s in clean.items():
        if key == INTERNET:
            continue
        meta = names.get(key) or {}
        targets.append({"key": key, "name": meta.get("name") or ("Roteador" if key == GATEWAY else key),
                        "host": meta.get("host") or (None if key == GATEWAY else key),
                        "role": "gateway" if key == GATEWAY else "external", **s})
    targets.sort(key=lambda t: (t["role"] != "gateway", t["name"]))

    tests = storage.speedtests(frm, to)
    ok_tests = [t for t in tests if t["status"] == "ok"]
    down = [t["download_mbps"] for t in ok_tests]
    up = [t["upload_mbps"] for t in ok_tests]
    traffic = storage.traffic_history(range_key, now)
    externals = [t for t in targets if t["role"] == "external" and t["recv"] > 0]
    jitters = [t["jitter"] for t in externals if t["jitter"] is not None]
    losses = [t["loss"] for t in externals if t["loss"] is not None]

    events = storage.events(frm, to, limit=5000)
    by_kind: Dict[str, int] = {}
    for e in events:
        if e["notified"]:
            by_kind[e["kind"]] = by_kind.get(e["kind"], 0) + 1

    return {
        "range": range_key, "label": RANGE_LABELS[range_key], "from": frm, "to": now, "generated_ts": now_ms(),
        "monitored_s": round(monitored_s), "coverage_pct": round(min(100.0, 100.0 * monitored_s / seconds), 1),
        "availability_pct": None if availability is None else round(availability, 3),
        "outages": {"count": len(outages), "downtime_s": round(downtime),
                    "longest_s": round(max((o["duration_s"] for o in outages), default=0)),
                    "items": outages[:200]},
        "latency": {"avg": inet["avg"] if inet else None, "min": inet["min"] if inet else None,
                    "max": inet["max"] if inet else None, "p95": inet["p95"] if inet else None,
                    "p95_basis": inet.get("source") if inet else None},
        "jitter_ms": None if not jitters else round(stats.mean(jitters), 2),
        "loss_pct": None if not losses else round(stats.mean(losses), 3),
        "targets": targets,
        "dns": storage.dns_summary(frm, to),
        "http": storage.http_summary(frm, to),
        "speedtests": {"count": len(tests), "ok": len(ok_tests),
                       "download": _spread(down), "upload": _spread(up), "items": tests[:200]},
        "traffic": {"rx_bytes": traffic["total_rx_bytes"], "tx_bytes": traffic["total_tx_bytes"]},
        "wifi": storage.wifi_summary(frm, to),
        "alerts": by_kind,
        "excluded_speedtest_windows": len(busy),
    }


def _spread(values: List[float]) -> Optional[dict]:
    if not values:
        return None
    return {"avg": round(stats.mean(values), 2), "min": round(min(values), 2), "max": round(max(values), 2)}


def _csv(header: List[str], rows: List[list]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";", lineterminator="\r\n")   # ";" abre direto no Excel/Numbers em pt-BR
    writer.writerow(header)
    for row in rows:
        writer.writerow(["" if v is None else (("%.3f" % v).replace(".", ",") if isinstance(v, float) else v)
                         for v in row])
    return "﻿" + buf.getvalue()


def export_csv(storage, kind: str, range_key: str, target_names: Optional[Dict[str, dict]] = None,
               now: Optional[int] = None) -> Tuple[str, str]:
    """Devolve (nome do arquivo, conteúdo CSV) para o tipo pedido."""
    if range_key not in RANGES:
        raise ValueError("Intervalo desconhecido: %s" % range_key)
    now = now_ms() if now is None else now
    frm, to = now - RANGES[range_key][0] * 1000, now + 1
    names = target_names or {}
    stamp = time.strftime("%Y%m%d-%H%M", time.localtime(now / 1000.0))
    filename = "network-monitor-%s-%s-%s.csv" % (kind, range_key, stamp)

    if kind == "latency":
        hist = storage.ping_history(range_key, now)
        keys = sorted(hist["targets"], key=lambda k: (k != INTERNET, k != GATEWAY, k))
        header = ["horario"]
        for key in keys:
            label = "internet" if key == INTERNET else (names.get(key) or {}).get("name") or key
            header += ["%s_latencia_ms" % label, "%s_perda_pct" % label, "%s_jitter_ms" % label]
        rows = []
        for i, ts in enumerate(hist["t"]):
            row: list = [_iso(ts)]
            has_data = False
            for key in keys:
                s = hist["targets"][key]
                row += [s["avg"][i], s["loss"][i], s["jitter"][i]]
                has_data = has_data or s["sent"][i] is not None
            if has_data:
                rows.append(row)
        return filename, _csv(header, rows)
    if kind == "speedtests":
        rows = [[_iso(t["ts"]), t["status"], t["trigger"], t["engine"], t["server"], t["download_mbps"],
                 t["upload_mbps"], t["ping_ms"], t["jitter_ms"], t["loaded_ping_down_ms"], t["loaded_ping_up_ms"],
                 t["bytes_down"], t["bytes_up"], t["iface_kind"], t["error"]]
                for t in reversed(storage.speedtests(frm, to, limit=5000))]
        return filename, _csv(["horario", "situacao", "origem", "motor", "servidor", "download_mbps", "upload_mbps",
                               "ping_ms", "jitter_ms", "latencia_durante_download_ms", "latencia_durante_upload_ms",
                               "bytes_download", "bytes_upload", "interface", "erro"], rows)
    if kind == "outages":
        rows = [[_iso(o["start_ts"]), _iso(o["end_ts"]), float(o["duration_s"]), o["scope"], o["detail"]]
                for o in reversed(storage.outages(frm, to, limit=5000))]
        return filename, _csv(["inicio", "fim", "duracao_s", "local_da_falha", "detalhe"], rows)
    if kind == "events":
        rows = [[_iso(e["ts"]), e["severity"], e["kind"], e["title"], e["message"], "sim" if e["notified"] else "nao"]
                for e in reversed(storage.events(frm, to, limit=20000))]
        return filename, _csv(["horario", "severidade", "tipo", "titulo", "mensagem", "notificado"], rows)
    if kind == "dns":
        rows = [[_iso(r["ts"]), r["resolver"], r["kind"], r["hostname"], r["ms"], "sim" if r["ok"] else "nao", r["error"]]
                for r in storage.query("SELECT * FROM dns_samples WHERE ts >= ? AND ts < ? ORDER BY ts", (frm, to))]
        return filename, _csv(["horario", "resolvedor", "tipo", "nome_consultado", "tempo_ms", "respondeu", "erro"], rows)
    if kind == "services":
        rows = [[_iso(r["ts"]), r["target"], r["ms"], r["status"], "sim" if r["ok"] else "nao", r["error"]]
                for r in storage.query("SELECT * FROM http_samples WHERE ts >= ? AND ts < ? ORDER BY ts", (frm, to))]
        return filename, _csv(["horario", "servico", "tempo_ms", "status_http", "respondeu", "erro"], rows)
    raise ValueError("Tipo de exportação desconhecido: %s" % kind)

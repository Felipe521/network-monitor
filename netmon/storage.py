"""Persistência local em SQLite (modo WAL).

Desenho:
  * ``ping_samples`` guarda cada sonda (retenção curta, padrão 48 h);
  * ``ping_minute`` guarda agregados por minuto (retenção longa, padrão 30 dias);
  * as demais tabelas têm volume baixo e seguem a retenção longa.

Todos os horários são epoch em milissegundos (UTC). Há uma conexão de escrita e
uma de leitura, cada uma com sua trava, para que consultas de histórico não
atrasem a gravação das amostras.
"""

import json
import logging
import sqlite3
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from . import stats

log = logging.getLogger(__name__)

INTERNET = "@internet"   # alvo sintético: "a internet respondeu neste ciclo?"
GATEWAY = "gw"           # chave estável do roteador (o IP muda de rede para rede)

# intervalo → (duração em s, tamanho do bucket em s)
RANGES: Dict[str, Tuple[int, int]] = {
    "15m": (15 * 60, 5),
    "1h": (60 * 60, 15),
    "24h": (24 * 3600, 300),
    "7d": (7 * 86400, 1800),
    "30d": (30 * 86400, 7200),
}
RAW_MAX_RANGE_S = 3600  # até 1 h lê amostras brutas; acima disso, agregados por minuto

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS ping_samples (
    ts INTEGER NOT NULL, target TEXT NOT NULL, rtt REAL, flag INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_ping_samples_ts ON ping_samples (ts);

CREATE TABLE IF NOT EXISTS ping_minute (
    ts INTEGER NOT NULL, target TEXT NOT NULL, sent INTEGER NOT NULL, recv INTEGER NOT NULL,
    avg REAL, min REAL, max REAL, jitter REAL,
    PRIMARY KEY (ts, target)) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS dns_samples (
    ts INTEGER NOT NULL, resolver TEXT NOT NULL, kind TEXT NOT NULL, hostname TEXT,
    ms REAL, ok INTEGER NOT NULL, error TEXT);
CREATE INDEX IF NOT EXISTS ix_dns_samples_ts ON dns_samples (ts);

CREATE TABLE IF NOT EXISTS http_samples (
    ts INTEGER NOT NULL, target TEXT NOT NULL, ms REAL, status INTEGER, ok INTEGER NOT NULL, error TEXT);
CREATE INDEX IF NOT EXISTS ix_http_samples_ts ON http_samples (ts);

CREATE TABLE IF NOT EXISTS traffic_minute (
    ts INTEGER PRIMARY KEY, iface TEXT, rx_bytes INTEGER, tx_bytes INTEGER, seconds REAL);

CREATE TABLE IF NOT EXISTS wifi_samples (
    ts INTEGER PRIMARY KEY, rssi INTEGER, noise INTEGER, tx_rate REAL, channel INTEGER);

CREATE TABLE IF NOT EXISTS speedtests (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, ended_ts INTEGER,
    engine TEXT, server TEXT, trigger TEXT, status TEXT NOT NULL,
    download_mbps REAL, upload_mbps REAL, ping_ms REAL, jitter_ms REAL,
    loaded_ping_down_ms REAL, loaded_ping_up_ms REAL,
    bytes_down INTEGER, bytes_up INTEGER, iface TEXT, iface_kind TEXT,
    error TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS ix_speedtests_ts ON speedtests (ts);

CREATE TABLE IF NOT EXISTS outages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, start_ts INTEGER NOT NULL, end_ts INTEGER,
    scope TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS ix_outages_start ON outages (start_ts);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, kind TEXT NOT NULL,
    severity TEXT NOT NULL, title TEXT NOT NULL, message TEXT, data TEXT,
    notified INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_events_ts ON events (ts);

CREATE TABLE IF NOT EXISTS devices (
    id INTEGER PRIMARY KEY AUTOINCREMENT, mac TEXT, ip TEXT, hostname TEXT, vendor TEXT,
    label TEXT, role TEXT, status TEXT, rtt REAL, private_mac INTEGER NOT NULL DEFAULT 0,
    first_seen INTEGER, last_seen INTEGER, network TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS ix_devices_mac ON devices (mac) WHERE mac IS NOT NULL;
"""


def now_ms() -> int:
    return int(time.time() * 1000)


def range_window(range_key: str, now: Optional[int] = None) -> Tuple[int, int, int]:
    """Devolve (from_ms, to_ms, bucket_ms) alinhados ao tamanho do bucket."""
    if range_key not in RANGES:
        raise ValueError("Intervalo desconhecido: %s" % range_key)
    seconds, bucket_s = RANGES[range_key]
    bucket = bucket_s * 1000
    now = now_ms() if now is None else now
    to_ms = (now // bucket + 1) * bucket
    return to_ms - seconds * 1000, to_ms, bucket


class Storage:
    def __init__(self, path: str):
        self.path = str(path)
        self._wlock = threading.RLock()
        self._rlock = threading.RLock()
        self._w = self._connect()
        with self._wlock:
            self._w.executescript(SCHEMA)
            self._w.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', '1')")
        self._r = self._connect()
        self._r.execute("PRAGMA query_only = 1")
        self._closed = False

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=15, check_same_thread=False, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.execute("PRAGMA busy_timeout = 15000")
        return conn

    # ------------------------------------------------------------------ base
    def execute(self, sql: str, params: Sequence = ()) -> sqlite3.Cursor:
        with self._wlock:
            return self._w.execute(sql, params)

    def executemany(self, sql: str, rows: Iterable[Sequence]) -> None:
        with self._wlock:
            self._w.execute("BEGIN")
            try:
                self._w.executemany(sql, rows)
                self._w.execute("COMMIT")
            except Exception:
                self._w.execute("ROLLBACK")
                raise

    def query(self, sql: str, params: Sequence = ()) -> List[sqlite3.Row]:
        with self._rlock:
            return self._r.execute(sql, params).fetchall()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        # A conexão de leitura fecha primeiro: a última a fechar precisa poder gravar para
        # incorporar o WAL ao arquivo principal e não deixar arquivos auxiliares para trás.
        with self._rlock:
            self._r.close()
        with self._wlock:
            try:
                self._w.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass
            self._w.close()

    # -------------------------------------------------------------- settings
    def get_setting(self, key: str) -> Optional[str]:
        rows = self.query("SELECT value FROM settings WHERE key = ?", (key,))
        return rows[0]["value"] if rows else None

    def set_setting(self, key: str, value: str) -> None:
        self.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))

    def get_meta(self, key: str, default: Optional[str] = None) -> Optional[str]:
        rows = self.query("SELECT value FROM meta WHERE key = ?", (key,))
        return rows[0]["value"] if rows else default

    def set_meta(self, key: str, value: str) -> None:
        self.execute("INSERT INTO meta (key, value) VALUES (?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, str(value)))

    # ------------------------------------------------------------------ ping
    def add_ping_cycle(self, ts: int, results: Dict[str, Optional[float]], flag: int = 0) -> None:
        self.executemany(
            "INSERT INTO ping_samples (ts, target, rtt, flag) VALUES (?, ?, ?, ?)",
            [(ts, target, rtt, flag) for target, rtt in results.items()],
        )

    def last_ping_ts(self) -> Optional[int]:
        rows = self.query("SELECT MAX(ts) AS ts FROM ping_samples")
        return rows[0]["ts"] if rows and rows[0]["ts"] is not None else None

    def aggregate_minutes(self, now: Optional[int] = None) -> int:
        """Consolida minutos completos de ``ping_samples`` em ``ping_minute``.

        É idempotente: guarda em ``meta`` o último minuto consolidado e retoma
        dali, inclusive após reinício do aplicativo. Devolve quantos minutos fez.
        """
        now = now_ms() if now is None else now
        current_minute = now // 60000 * 60000
        last = self.get_meta("agg_minute")
        if last is None:
            rows = self.query("SELECT MIN(ts) AS ts FROM ping_samples")
            if not rows or rows[0]["ts"] is None:
                return 0
            start = rows[0]["ts"] // 60000 * 60000
        else:
            start = int(last) + 60000
        if start >= current_minute:
            return 0
        rows = self.query(
            "SELECT ts, target, rtt FROM ping_samples WHERE ts >= ? AND ts < ? ORDER BY target, ts",
            (start, current_minute),
        )
        groups: Dict[Tuple[int, str], List[Optional[float]]] = {}
        for row in rows:
            groups.setdefault((row["ts"] // 60000 * 60000, row["target"]), []).append(row["rtt"])
        out = []
        for (minute, target), rtts in groups.items():
            ok = [r for r in rtts if r is not None]
            out.append((minute, target, len(rtts), len(ok), stats.mean(ok),
                        min(ok) if ok else None, max(ok) if ok else None, stats.jitter(rtts)))
        with self._wlock:
            self._w.execute("BEGIN")
            try:
                self._w.executemany(
                    "INSERT OR REPLACE INTO ping_minute (ts, target, sent, recv, avg, min, max, jitter) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", out)
                self._w.execute(
                    "INSERT INTO meta (key, value) VALUES ('agg_minute', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (str(current_minute - 60000),))
                self._w.execute("COMMIT")
            except Exception:
                self._w.execute("ROLLBACK")
                raise
        return len({m for m, _ in groups})

    def ping_history(self, range_key: str, now: Optional[int] = None) -> dict:
        """Séries de latência/perda/jitter por alvo, em buckets regulares.

        Buckets sem monitoramento ficam ``None`` (lacuna no gráfico), nunca zero.
        """
        frm, to, bucket = range_window(range_key, now)
        n = (to - frm) // bucket
        if RANGES[range_key][0] <= RAW_MAX_RANGE_S:
            rows = self.query(
                """SELECT (ts - ?) / ? AS b, target, AVG(rtt) AS avg, MIN(rtt) AS min, MAX(rtt) AS max,
                          COUNT(*) AS sent, COUNT(rtt) AS recv, AVG(ABS(d)) AS jitter
                   FROM (SELECT ts, target, rtt,
                                rtt - LAG(rtt) OVER (PARTITION BY target ORDER BY ts) AS d
                         FROM ping_samples WHERE ts >= ? AND ts < ?)
                   GROUP BY b, target""",
                (frm, bucket, frm, to),
            )
        else:
            rows = self.query(
                """SELECT (ts - ?) / ? AS b, target,
                          SUM(avg * recv) / NULLIF(SUM(CASE WHEN avg IS NOT NULL THEN recv END), 0) AS avg,
                          MIN(min) AS min, MAX(max) AS max,
                          SUM(sent) AS sent, SUM(recv) AS recv, AVG(jitter) AS jitter
                   FROM ping_minute WHERE ts >= ? AND ts < ?
                   GROUP BY b, target""",
                (frm, bucket, frm, to),
            )
        targets: Dict[str, Dict[str, list]] = {}
        for row in rows:
            b = int(row["b"])
            if not 0 <= b < n:
                continue
            series = targets.get(row["target"])
            if series is None:
                series = {k: [None] * n for k in ("avg", "min", "max", "loss", "jitter", "sent", "recv")}
                targets[row["target"]] = series
            sent, recv = row["sent"] or 0, row["recv"] or 0
            series["avg"][b] = _r(row["avg"])
            series["min"][b] = _r(row["min"])
            series["max"][b] = _r(row["max"])
            series["jitter"][b] = _r(row["jitter"])
            series["sent"][b] = sent
            series["recv"][b] = recv
            series["loss"][b] = _r(stats.loss_pct(sent, recv))
        return {
            "range": range_key, "from": frm, "to": to, "bucket_ms": bucket,
            "t": [frm + i * bucket for i in range(n)], "targets": targets,
        }

    def ping_summary(self, frm: int, to: int, exclude: Sequence[Tuple[int, int]] = ()) -> Dict[str, dict]:
        """Resumo por alvo no período: média, mín, máx, p95, perda e jitter.

        ``exclude`` são janelas (início, fim) ignoradas — usadas para tirar da
        conta os instantes em que o próprio teste de velocidade ocupava o link.
        """
        raw = (to - frm) <= RAW_MAX_RANGE_S * 1000 + 60000
        out: Dict[str, dict] = {}
        if raw:
            rows = self.query(
                "SELECT ts, target, rtt FROM ping_samples WHERE ts >= ? AND ts < ? AND flag = 0 "
                "ORDER BY target, ts", (frm, to))
            groups: Dict[str, List[Optional[float]]] = {}
            for row in rows:
                if exclude and any(a <= row["ts"] <= b for a, b in exclude):
                    continue
                groups.setdefault(row["target"], []).append(row["rtt"])
            for target, rtts in groups.items():
                ok = [r for r in rtts if r is not None]
                out[target] = {
                    "sent": len(rtts), "recv": len(ok), "avg": _r(stats.mean(ok)),
                    "min": _r(min(ok)) if ok else None, "max": _r(max(ok)) if ok else None,
                    "p95": _r(stats.percentile(ok, 95)), "jitter": _r(stats.jitter(rtts)),
                    "loss": _r(stats.loss_pct(len(rtts), len(ok))), "source": "amostras",
                }
            return out
        rows = self.query(
            "SELECT ts, target, sent, recv, avg, min, max, jitter FROM ping_minute "
            "WHERE ts >= ? AND ts < ? ORDER BY target, ts", (frm, to))
        acc: Dict[str, dict] = {}
        for row in rows:
            ts = row["ts"]
            if any(a - 60000 <= ts <= b for a, b in exclude):
                continue
            a = acc.setdefault(row["target"], {"sent": 0, "recv": 0, "wsum": 0.0, "mins": [], "maxs": [],
                                               "avgs": [], "jit": []})
            a["sent"] += row["sent"]
            a["recv"] += row["recv"]
            if row["avg"] is not None:
                a["wsum"] += row["avg"] * row["recv"]
                a["avgs"].append(row["avg"])
                a["mins"].append(row["min"])
                a["maxs"].append(row["max"])
            if row["jitter"] is not None:
                a["jit"].append(row["jitter"])
        for target, a in acc.items():
            out[target] = {
                "sent": a["sent"], "recv": a["recv"],
                "avg": _r(a["wsum"] / a["recv"]) if a["recv"] else None,
                "min": _r(min(a["mins"])) if a["mins"] else None,
                "max": _r(max(a["maxs"])) if a["maxs"] else None,
                "p95": _r(stats.percentile(a["avgs"], 95)),
                "jitter": _r(stats.mean(a["jit"])),
                "loss": _r(stats.loss_pct(a["sent"], a["recv"])), "source": "minutos",
            }
        return out

    def ping_points(self, target: str, frm: int, to: int) -> List[Tuple[int, Optional[float], Optional[float], Optional[float]]]:
        """Pontos (ts, média, perda %, jitter) de um alvo, por minuto ou por amostra."""
        if (to - frm) <= RAW_MAX_RANGE_S * 1000 + 60000:
            rows = self.query(
                "SELECT ts / 15000 * 15000 AS t, AVG(rtt) AS avg, COUNT(*) AS sent, COUNT(rtt) AS recv, "
                "AVG(ABS(d)) AS jitter FROM (SELECT ts, rtt, rtt - LAG(rtt) OVER (ORDER BY ts) AS d "
                "FROM ping_samples WHERE target = ? AND ts >= ? AND ts < ? AND flag = 0) GROUP BY t ORDER BY t",
                (target, frm, to))
        else:
            rows = self.query(
                "SELECT ts AS t, avg, sent, recv, jitter FROM ping_minute "
                "WHERE target = ? AND ts >= ? AND ts < ? ORDER BY ts", (target, frm, to))
        return [(row["t"], row["avg"], stats.loss_pct(row["sent"], row["recv"]), row["jitter"]) for row in rows]

    def recent_samples(self, seconds: int, now: Optional[int] = None) -> dict:
        """Amostras brutas recentes, para preencher o gráfico ao vivo ao abrir a tela."""
        now = now_ms() if now is None else now
        rows = self.query(
            "SELECT ts, target, rtt, flag FROM ping_samples WHERE ts >= ? ORDER BY ts", (now - seconds * 1000,))
        cycles: Dict[int, Dict[str, Optional[float]]] = {}
        flagged = set()
        for row in rows:
            cycles.setdefault(row["ts"], {})[row["target"]] = _r(row["rtt"])
            if row["flag"]:
                flagged.add(row["ts"])
        return {"cycles": [{"ts": ts, "rtt": values, "flagged": ts in flagged}
                           for ts, values in sorted(cycles.items())]}

    def loaded_latency(self, frm: int, to: int) -> Optional[float]:
        rows = self.query(
            "SELECT AVG(rtt) AS avg FROM ping_samples WHERE target = ? AND ts >= ? AND ts <= ? AND rtt IS NOT NULL",
            (INTERNET, frm, to))
        return _r(rows[0]["avg"]) if rows else None

    # ------------------------------------------------------- dns / http / etc
    def add_dns(self, ts: int, rows: Iterable[dict]) -> None:
        self.executemany(
            "INSERT INTO dns_samples (ts, resolver, kind, hostname, ms, ok, error) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(ts, r["resolver"], r["kind"], r.get("hostname"), r.get("ms"), 1 if r["ok"] else 0, r.get("error"))
             for r in rows])

    def add_http(self, ts: int, rows: Iterable[dict]) -> None:
        self.executemany(
            "INSERT INTO http_samples (ts, target, ms, status, ok, error) VALUES (?, ?, ?, ?, ?, ?)",
            [(ts, r["target"], r.get("ms"), r.get("status"), 1 if r["ok"] else 0, r.get("error")) for r in rows])

    def dns_history(self, range_key: str, now: Optional[int] = None) -> dict:
        frm, to, bucket = range_window(range_key, now)
        bucket = max(bucket, 60000)
        n = (to - frm) // bucket
        rows = self.query(
            "SELECT (ts - ?) / ? AS b, resolver, MAX(kind) AS kind, AVG(ms) AS ms, COUNT(*) AS total, SUM(ok) AS ok "
            "FROM dns_samples WHERE ts >= ? AND ts < ? GROUP BY b, resolver", (frm, bucket, frm, to))
        series: Dict[str, dict] = {}
        for row in rows:
            b = int(row["b"])
            if not 0 <= b < n:
                continue
            s = series.setdefault(row["resolver"], {"kind": row["kind"], "ms": [None] * n, "fail": [None] * n})
            s["ms"][b] = _r(row["ms"])
            s["fail"][b] = _r(100.0 * (row["total"] - row["ok"]) / row["total"]) if row["total"] else None
        return {"range": range_key, "from": frm, "to": to, "bucket_ms": bucket,
                "t": [frm + i * bucket for i in range(n)], "resolvers": series}

    def dns_summary(self, frm: int, to: int) -> Dict[str, dict]:
        rows = self.query(
            "SELECT resolver, MAX(kind) AS kind, AVG(ms) AS ms, MAX(ms) AS max, COUNT(*) AS total, SUM(ok) AS ok "
            "FROM dns_samples WHERE ts >= ? AND ts < ? GROUP BY resolver", (frm, to))
        return {row["resolver"]: {"kind": row["kind"], "avg": _r(row["ms"]), "max": _r(row["max"]),
                                  "total": row["total"], "ok": row["ok"],
                                  "fail_pct": _r(100.0 * (row["total"] - row["ok"]) / row["total"])}
                for row in rows}

    def dns_points(self, kind: str, frm: int, to: int) -> List[sqlite3.Row]:
        return self.query(
            "SELECT ts, resolver, ms, ok, error FROM dns_samples WHERE kind = ? AND ts >= ? AND ts < ? ORDER BY ts",
            (kind, frm, to))

    def http_history(self, range_key: str, now: Optional[int] = None) -> dict:
        frm, to, bucket = range_window(range_key, now)
        bucket = max(bucket, 60000)
        n = (to - frm) // bucket
        rows = self.query(
            "SELECT (ts - ?) / ? AS b, target, AVG(ms) AS ms, COUNT(*) AS total, SUM(ok) AS ok "
            "FROM http_samples WHERE ts >= ? AND ts < ? GROUP BY b, target", (frm, bucket, frm, to))
        series: Dict[str, dict] = {}
        for row in rows:
            b = int(row["b"])
            if not 0 <= b < n:
                continue
            s = series.setdefault(row["target"], {"ms": [None] * n, "up": [None] * n})
            s["ms"][b] = _r(row["ms"])
            s["up"][b] = _r(100.0 * row["ok"] / row["total"]) if row["total"] else None
        return {"range": range_key, "from": frm, "to": to, "bucket_ms": bucket,
                "t": [frm + i * bucket for i in range(n)], "targets": series}

    def http_summary(self, frm: int, to: int) -> Dict[str, dict]:
        rows = self.query(
            "SELECT target, AVG(ms) AS ms, COUNT(*) AS total, SUM(ok) AS ok, MAX(CASE WHEN ok = 0 THEN ts END) AS last_fail "
            "FROM http_samples WHERE ts >= ? AND ts < ? GROUP BY target", (frm, to))
        return {row["target"]: {"avg": _r(row["ms"]), "total": row["total"], "ok": row["ok"],
                                "fail_pct": _r(100.0 * (row["total"] - row["ok"]) / row["total"]),
                                "last_fail": row["last_fail"]} for row in rows}

    def add_traffic_minute(self, ts: int, iface: str, rx: int, tx: int, seconds: float) -> None:
        self.execute("INSERT OR REPLACE INTO traffic_minute (ts, iface, rx_bytes, tx_bytes, seconds) "
                     "VALUES (?, ?, ?, ?, ?)", (ts, iface, rx, tx, seconds))

    def traffic_history(self, range_key: str, now: Optional[int] = None) -> dict:
        frm, to, bucket = range_window(range_key, now)
        bucket = max(bucket, 60000)
        n = (to - frm) // bucket
        rows = self.query(
            "SELECT (ts - ?) / ? AS b, SUM(rx_bytes) AS rx, SUM(tx_bytes) AS tx, SUM(seconds) AS s "
            "FROM traffic_minute WHERE ts >= ? AND ts < ? GROUP BY b", (frm, bucket, frm, to))
        rx, tx = [None] * n, [None] * n
        total_rx = total_tx = 0
        for row in rows:
            b = int(row["b"])
            if 0 <= b < n and row["s"]:
                rx[b] = _r(row["rx"] * 8 / row["s"] / 1e6, 3)
                tx[b] = _r(row["tx"] * 8 / row["s"] / 1e6, 3)
                total_rx += row["rx"]
                total_tx += row["tx"]
        return {"range": range_key, "from": frm, "to": to, "bucket_ms": bucket,
                "t": [frm + i * bucket for i in range(n)], "rx_mbps": rx, "tx_mbps": tx,
                "total_rx_bytes": total_rx, "total_tx_bytes": total_tx}

    def add_wifi(self, ts: int, rssi: Optional[int], noise: Optional[int], tx_rate: Optional[float],
                 channel: Optional[int]) -> None:
        self.execute("INSERT OR REPLACE INTO wifi_samples (ts, rssi, noise, tx_rate, channel) VALUES (?, ?, ?, ?, ?)",
                     (ts, rssi, noise, tx_rate, channel))

    def wifi_history(self, range_key: str, now: Optional[int] = None) -> dict:
        frm, to, bucket = range_window(range_key, now)
        bucket = max(bucket, 60000)
        n = (to - frm) // bucket
        rows = self.query(
            "SELECT (ts - ?) / ? AS b, AVG(rssi) AS rssi, AVG(noise) AS noise, AVG(tx_rate) AS rate "
            "FROM wifi_samples WHERE ts >= ? AND ts < ? GROUP BY b", (frm, bucket, frm, to))
        rssi, noise, rate = [None] * n, [None] * n, [None] * n
        for row in rows:
            b = int(row["b"])
            if 0 <= b < n:
                rssi[b], noise[b], rate[b] = _r(row["rssi"]), _r(row["noise"]), _r(row["rate"])
        return {"range": range_key, "from": frm, "to": to, "bucket_ms": bucket,
                "t": [frm + i * bucket for i in range(n)], "rssi": rssi, "noise": noise, "tx_rate": rate}

    def wifi_summary(self, frm: int, to: int) -> Optional[dict]:
        rows = self.query(
            "SELECT AVG(rssi) AS rssi, MIN(rssi) AS min_rssi, AVG(noise) AS noise, AVG(tx_rate) AS rate, "
            "MIN(tx_rate) AS min_rate, COUNT(*) AS n FROM wifi_samples WHERE ts >= ? AND ts < ? AND rssi IS NOT NULL",
            (frm, to))
        if not rows or not rows[0]["n"]:
            return None
        row = rows[0]
        return {"rssi": _r(row["rssi"]), "min_rssi": row["min_rssi"], "noise": _r(row["noise"]),
                "tx_rate": _r(row["rate"]), "min_tx_rate": _r(row["min_rate"]), "samples": row["n"]}

    # ------------------------------------------------------------ speedtests
    def add_speedtest(self, row: dict) -> int:
        cols = ("ts", "ended_ts", "engine", "server", "trigger", "status", "download_mbps", "upload_mbps",
                "ping_ms", "jitter_ms", "loaded_ping_down_ms", "loaded_ping_up_ms", "bytes_down", "bytes_up",
                "iface", "iface_kind", "error", "detail")
        values = [row.get(c) for c in cols]
        if isinstance(values[-1], (dict, list)):
            values[-1] = json.dumps(values[-1], ensure_ascii=False)
        cur = self.execute("INSERT INTO speedtests (%s) VALUES (%s)" % (", ".join(cols), ", ".join("?" * len(cols))),
                           values)
        return int(cur.lastrowid)

    def speedtests(self, frm: int = 0, to: Optional[int] = None, limit: int = 500) -> List[dict]:
        to = now_ms() + 1 if to is None else to
        rows = self.query("SELECT * FROM speedtests WHERE ts >= ? AND ts < ? ORDER BY ts DESC LIMIT ?",
                          (frm, to, limit))
        out = []
        for row in rows:
            d = dict(row)
            if d.get("detail"):
                try:
                    d["detail"] = json.loads(d["detail"])
                except ValueError:
                    pass
            out.append(d)
        return out

    def last_speedtest(self, only_ok: bool = False) -> Optional[dict]:
        rows = self.query("SELECT * FROM speedtests %s ORDER BY ts DESC LIMIT 1"
                          % ("WHERE status = 'ok'" if only_ok else ""))
        if not rows:
            return None
        d = dict(rows[0])
        if d.get("detail"):
            try:
                d["detail"] = json.loads(d["detail"])
            except ValueError:
                pass
        return d

    def delete_speedtest(self, test_id: int) -> None:
        self.execute("DELETE FROM speedtests WHERE id = ?", (test_id,))

    def speedtest_windows(self, frm: int, to: int) -> List[Tuple[int, int]]:
        rows = self.query(
            "SELECT ts, COALESCE(ended_ts, ts + 60000) AS e FROM speedtests "
            "WHERE ts < ? AND COALESCE(ended_ts, ts + 60000) >= ?", (to, frm))
        return [(row["ts"], row["e"]) for row in rows]

    # --------------------------------------------------------------- outages
    def open_outage(self, start_ts: int, scope: str, detail: str = "") -> int:
        cur = self.execute("INSERT INTO outages (start_ts, scope, detail) VALUES (?, ?, ?)",
                           (start_ts, scope, detail))
        return int(cur.lastrowid)

    def close_outage(self, outage_id: int, end_ts: int, scope: Optional[str] = None,
                     detail: Optional[str] = None) -> None:
        self.execute("UPDATE outages SET end_ts = ?, scope = COALESCE(?, scope), detail = COALESCE(?, detail) "
                     "WHERE id = ?", (end_ts, scope, detail, outage_id))

    def close_dangling_outages(self) -> int:
        """Fecha quedas que ficaram abertas porque o monitor foi encerrado no meio.

        O fim passa a ser o último instante em que houve monitoramento; depois
        disso não há dados, então não se afirma que a queda continuou.
        """
        rows = self.query("SELECT id, start_ts FROM outages WHERE end_ts IS NULL")
        if not rows:
            return 0
        last = self.last_ping_ts()
        for row in rows:
            end = max(row["start_ts"], last or row["start_ts"])
            self.close_outage(row["id"], end, detail="Monitoramento encerrado durante a queda; fim estimado.")
        return len(rows)

    def outages(self, frm: int = 0, to: Optional[int] = None, limit: int = 500) -> List[dict]:
        to = now_ms() + 1 if to is None else to
        rows = self.query(
            "SELECT * FROM outages WHERE start_ts < ? AND COALESCE(end_ts, ?) >= ? ORDER BY start_ts DESC LIMIT ?",
            (to, to, frm, limit))
        out = []
        for row in rows:
            d = dict(row)
            end = d["end_ts"]
            d["ongoing"] = end is None
            d["duration_s"] = _r(((end if end is not None else now_ms()) - d["start_ts"]) / 1000.0)
            out.append(d)
        return out

    def last_outage(self) -> Optional[dict]:
        rows = self.query("SELECT * FROM outages ORDER BY start_ts DESC LIMIT 1")
        return dict(rows[0]) if rows else None

    def outage_buckets(self, range_key: str, now: Optional[int] = None) -> dict:
        """Quantidade e duração total de quedas por bucket (para o gráfico de quedas)."""
        frm, to, _ = range_window(range_key, now)
        seconds = RANGES[range_key][0]
        bucket = {900: 60, 3600: 300, 86400: 3600, 604800: 21600, 2592000: 86400}[seconds] * 1000
        frm = frm // bucket * bucket
        n = max(1, -(-(to - frm) // bucket))
        count, duration = [0] * n, [0.0] * n
        current = now_ms() if now is None else now
        for o in self.outages(frm, to, limit=5000):
            b = (o["start_ts"] - frm) // bucket
            if 0 <= b < n:
                count[b] += 1
                duration[b] += ((o["end_ts"] or current) - o["start_ts"]) / 1000.0
        return {"range": range_key, "from": frm, "to": to, "bucket_ms": bucket,
                "t": [frm + i * bucket for i in range(n)], "count": count,
                "duration_s": [_r(d) for d in duration]}

    # ---------------------------------------------------------------- events
    def add_event(self, ts: int, kind: str, severity: str, title: str, message: str = "",
                  data: Optional[dict] = None, notified: bool = False) -> int:
        cur = self.execute(
            "INSERT INTO events (ts, kind, severity, title, message, data, notified) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (ts, kind, severity, title, message, json.dumps(data, ensure_ascii=False) if data else None,
             1 if notified else 0))
        return int(cur.lastrowid)

    def events(self, frm: int = 0, to: Optional[int] = None, limit: int = 200,
               kinds: Optional[Sequence[str]] = None) -> List[dict]:
        to = now_ms() + 1 if to is None else to
        sql = "SELECT * FROM events WHERE ts >= ? AND ts < ?"
        params: List[Any] = [frm, to]
        if kinds:
            sql += " AND kind IN (%s)" % ", ".join("?" * len(kinds))
            params.extend(kinds)
        sql += " ORDER BY ts DESC, id DESC LIMIT ?"
        params.append(limit)
        out = []
        for row in self.query(sql, params):
            d = dict(row)
            if d.get("data"):
                try:
                    d["data"] = json.loads(d["data"])
                except ValueError:
                    d["data"] = None
            d["notified"] = bool(d["notified"])
            out.append(d)
        return out

    def clear_events(self) -> None:
        self.execute("DELETE FROM events")

    # --------------------------------------------------------------- devices
    def devices(self) -> List[dict]:
        rows = self.query("SELECT * FROM devices ORDER BY last_seen DESC")
        return [dict(r) for r in rows]

    def upsert_device(self, dev: dict, ts: int) -> None:
        mac, ip = dev.get("mac"), dev.get("ip")
        rows = []
        if mac:
            rows = self.query("SELECT id FROM devices WHERE mac = ?", (mac,))
        if not rows and not mac and ip:
            rows = self.query("SELECT id FROM devices WHERE mac IS NULL AND ip = ?", (ip,))
        if not rows and mac and ip:
            # O mesmo aparelho pode ter sido registrado antes só pelo IP (sem MAC conhecido).
            rows = self.query("SELECT id FROM devices WHERE mac IS NULL AND ip = ? AND network IS ?",
                              (ip, dev.get("network")))
            if rows:
                self.execute("UPDATE devices SET mac = ? WHERE id = ?", (mac, rows[0]["id"]))
        if rows:
            self.execute(
                "UPDATE devices SET ip = ?, hostname = COALESCE(?, hostname), vendor = COALESCE(?, vendor), "
                "role = ?, status = ?, rtt = ?, private_mac = ?, last_seen = ?, network = ? WHERE id = ?",
                (ip, dev.get("hostname"), dev.get("vendor"), dev.get("role"), dev.get("status"), dev.get("rtt"),
                 1 if dev.get("private_mac") else 0, ts, dev.get("network"), rows[0]["id"]))
        else:
            self.execute(
                "INSERT INTO devices (mac, ip, hostname, vendor, role, status, rtt, private_mac, first_seen, "
                "last_seen, network) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (mac, ip, dev.get("hostname"), dev.get("vendor"), dev.get("role"), dev.get("status"),
                 dev.get("rtt"), 1 if dev.get("private_mac") else 0, ts, ts, dev.get("network")))

    def mark_devices_offline(self, network: str, seen_before: int) -> None:
        self.execute("UPDATE devices SET status = 'offline', rtt = NULL WHERE network = ? AND last_seen < ?",
                     (network, seen_before))

    def set_device_label(self, device_id: int, label: Optional[str]) -> bool:
        cur = self.execute("UPDATE devices SET label = ? WHERE id = ?", (label or None, device_id))
        return cur.rowcount > 0

    def set_device_vendors(self, lookup) -> int:
        """Preenche fabricantes após instalar a base OUI."""
        n = 0
        for row in self.query("SELECT id, mac FROM devices WHERE mac IS NOT NULL"):
            vendor = lookup(row["mac"])
            if vendor:
                self.execute("UPDATE devices SET vendor = ? WHERE id = ?", (vendor, row["id"]))
                n += 1
        return n

    def delete_device(self, device_id: int) -> bool:
        cur = self.execute("DELETE FROM devices WHERE id = ?", (device_id,))
        return cur.rowcount > 0

    # ------------------------------------------------------------- retention
    def purge(self, raw_hours: int, history_days: int, now: Optional[int] = None) -> Dict[str, int]:
        now = now_ms() if now is None else now
        raw_cut = now - raw_hours * 3600 * 1000
        hist_cut = now - history_days * 86400 * 1000
        removed: Dict[str, int] = {}
        removed["ping_samples"] = self.execute("DELETE FROM ping_samples WHERE ts < ?", (raw_cut,)).rowcount
        for table in ("ping_minute", "dns_samples", "http_samples", "traffic_minute", "wifi_samples",
                      "speedtests", "events"):
            removed[table] = self.execute("DELETE FROM %s WHERE ts < ?" % table, (hist_cut,)).rowcount
        removed["outages"] = self.execute(
            "DELETE FROM outages WHERE COALESCE(end_ts, ?) < ?", (now, hist_cut)).rowcount
        return removed

    def db_stats(self) -> dict:
        counts = {}
        for table in ("ping_samples", "ping_minute", "dns_samples", "http_samples", "speedtests",
                      "outages", "events", "devices"):
            counts[table] = self.query("SELECT COUNT(*) AS n FROM %s" % table)[0]["n"]
        first = self.query("SELECT MIN(ts) AS ts FROM ping_minute")[0]["ts"]
        first_raw = self.query("SELECT MIN(ts) AS ts FROM ping_samples")[0]["ts"]
        candidates = [t for t in (first, first_raw) if t is not None]
        import os
        size = 0
        for suffix in ("", "-wal"):
            try:
                size += os.path.getsize(self.path + suffix)
            except OSError:
                pass
        return {"rows": counts, "size_bytes": size, "first_ts": min(candidates) if candidates else None}


def _r(value: Optional[float], digits: int = 2) -> Optional[float]:
    return None if value is None else round(float(value), digits)

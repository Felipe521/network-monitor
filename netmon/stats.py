"""Estatísticas usadas pelo monitor: jitter, perda, percentis e nota de qualidade."""

from typing import Iterable, List, Optional, Sequence, Tuple


def br(value: float, digits: int = 1) -> str:
    """Número com vírgula decimal, como no restante da interface (pt-BR)."""
    return ("%.*f" % (digits, value)).replace(".", ",")


def br_g(value: float) -> str:
    """Como ``%g`` (sem zeros à direita), com vírgula decimal."""
    return ("%g" % value).replace(".", ",")


def mean(values: Sequence[float]) -> Optional[float]:
    return sum(values) / len(values) if values else None


def median(values: Sequence[float]) -> Optional[float]:
    if not values:
        return None
    s = sorted(values)
    n = len(s)
    mid = n // 2
    return s[mid] if n % 2 else (s[mid - 1] + s[mid]) / 2.0


def percentile(values: Sequence[float], p: float) -> Optional[float]:
    """Percentil por interpolação linear (p em 0..100)."""
    if not values:
        return None
    s = sorted(values)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * (p / 100.0)
    lo = int(k)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def jitter(rtts: Iterable[Optional[float]]) -> Optional[float]:
    """Jitter = média das diferenças absolutas entre respostas consecutivas.

    Pares em que uma das amostras se perdeu não entram na conta (uma perda
    não é variação de atraso). Precisa de pelo menos duas respostas seguidas.
    """
    diffs: List[float] = []
    prev: Optional[float] = None
    for r in rtts:
        if r is not None and prev is not None:
            diffs.append(abs(r - prev))
        prev = r
    return mean(diffs)


def loss_pct(sent: int, received: int) -> Optional[float]:
    if sent <= 0:
        return None
    return max(0.0, min(100.0, 100.0 * (sent - received) / sent))


def _ramp(value: float, good: float, bad: float, weight: float) -> float:
    """Penalidade linear: 0 até ``good``, ``weight`` a partir de ``bad``."""
    if value <= good:
        return 0.0
    if value >= bad:
        return weight
    return weight * (value - good) / (bad - good)


QUALITY_LABELS = (
    (90, "excelente", "Excelente"),
    (75, "boa", "Boa"),
    (50, "regular", "Regular"),
    (25, "ruim", "Ruim"),
    (0, "critica", "Crítica"),
)


def quality_score(
    latency_ms: Optional[float],
    jitter_ms: Optional[float],
    loss: Optional[float],
    online: bool = True,
) -> Tuple[Optional[int], str, str]:
    """Nota de 0 a 100 para a conexão, com rótulo.

    Fórmula transparente (documentada em docs/FUNCIONALIDADES.md):
      100 − perda (até 50 pts) − latência (até 30 pts) − jitter (até 20 pts)
        perda:    0 pt até 0 %, 50 pts a partir de 5 %
        latência: 0 pt até 30 ms, 30 pts a partir de 300 ms
        jitter:   0 pt até 5 ms, 20 pts a partir de 50 ms
    Sem dados suficientes devolve ``None`` — nunca inventa uma nota.
    """
    if not online:
        return 0, "offline", "Sem conexão"
    if latency_ms is None:
        return None, "indisponivel", "Sem dados"
    score = 100.0
    score -= _ramp(loss or 0.0, 0.0, 5.0, 50.0)
    score -= _ramp(latency_ms, 30.0, 300.0, 30.0)
    score -= _ramp(jitter_ms or 0.0, 5.0, 50.0, 20.0)
    value = int(round(max(0.0, min(100.0, score))))
    for floor, key, label in QUALITY_LABELS:
        if value >= floor:
            return value, key, label
    return value, "critica", "Crítica"


def episodes(points: Sequence[Tuple[int, Optional[float]]], predicate, max_gap_ms: int) -> List[dict]:
    """Agrupa pontos consecutivos que satisfazem ``predicate`` em episódios.

    ``points`` é uma lista ordenada de (ts_ms, valor). Pontos separados por mais
    de ``max_gap_ms`` iniciam um novo episódio. Devolve dicts com início, fim,
    quantidade de pontos, pior valor e quando ele ocorreu.
    """
    out: List[dict] = []
    cur: Optional[dict] = None
    for ts, value in points:
        hit = value is not None and predicate(value)
        if hit:
            if cur is not None and ts - cur["end"] <= max_gap_ms:
                cur["end"] = ts
                cur["count"] += 1
                if value > cur["worst"]:
                    cur["worst"], cur["worst_ts"] = value, ts
            else:
                if cur is not None:
                    out.append(cur)
                cur = {"start": ts, "end": ts, "count": 1, "worst": value, "worst_ts": ts}
        elif cur is not None and ts - cur["end"] > max_gap_ms:
            out.append(cur)
            cur = None
    if cur is not None:
        out.append(cur)
    return out

"""Diagnóstico: transforma o histórico em achados com causa provável e sugestão.

Princípio central — localizar antes de culpar. O monitor mede dois trechos:

    este computador ──(rede local)── roteador ──(modem, link, operadora, internet)── servidores

Se a perda ou a latência já aparece até o roteador, o problema é local (Wi-Fi,
cabo, roteador). Se o roteador responde bem e só os servidores externos pioram,
o problema está depois do roteador — o que inclui modem, cabeamento externo, a
rede da operadora e a própria internet. Com medições feitas de dentro de casa
não dá para separar esses itens, e o texto diz isso em vez de apontar a
operadora. Sem o roteador monitorado, a localização fica "indeterminada".
"""

import time
from typing import Dict, List, Optional, Sequence, Tuple

from . import stats
from .monitor.alerts import format_duration
from .storage import GATEWAY, INTERNET, RANGES, now_ms
from .system import osinfo

DEVICE = osinfo.DEVICE
if osinfo.IS_WINDOWS:
    DNS_SETTINGS = "Configurações › Rede e Internet › propriedades da conexão › Atribuição de servidor DNS"
    KNOWN_NETWORKS = "em Configurações › Rede e Internet › Wi-Fi › Gerenciar redes conhecidas"
else:
    DNS_SETTINGS = "Ajustes do Sistema › Rede › Detalhes › DNS"
    KNOWN_NETWORKS = "das preferências de Wi-Fi"

SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2}

SCOPES = {
    "local": ("Rede local", "O sintoma já aparece entre este %s e o roteador." % DEVICE),
    "upstream": ("Depois do roteador",
                 "O roteador responde normalmente; o sintoma aparece dali em diante — modem, cabeamento "
                 "externo, rede da operadora ou a própria internet. Estas medições não distinguem entre eles."),
    "service": ("Serviço ou rota específica", "Só um destino é afetado; os demais estão normais."),
    "dns": ("Resolução de nomes (DNS)", "A conectividade funciona; a falha está na tradução de nomes."),
    "device": ("Este " + DEVICE, "O sintoma está na conexão deste computador com a rede."),
    "undetermined": ("Indeterminado",
                     "Os dados não permitem dizer se a origem é a rede local ou algo depois do roteador."),
}

LOCAL_CAUSES = [
    "Sinal Wi-Fi fraco ou instável (distância, paredes, interferência de redes vizinhas)",
    "Canal Wi-Fi congestionado, principalmente em 2,4 GHz",
    "Roteador sobrecarregado ou precisando ser reiniciado",
    "Cabo de rede ou conector com mau contato (em conexões por cabo)",
]
LOCAL_FIXES = [
    "Aproxime o %s do roteador ou teste por cabo para confirmar" % DEVICE,
    "Prefira a rede de 5 GHz e, se possível, troque o canal no roteador",
    "Reinicie o roteador e veja se o sintoma some",
]
UPSTREAM_CAUSES = [
    "Link de internet saturado por uso intenso na casa (downloads, backups, streaming)",
    "Instabilidade no modem/ONU ou no cabeamento externo",
    "Congestionamento ou falha na rede da operadora",
    "Problema de rota na internet, fora da rede da operadora",
]
UPSTREAM_FIXES = [
    "Verifique se algum aparelho está usando muita banda no momento do sintoma",
    "Reinicie o modem/ONU e o roteador",
    "Se persistir, guarde este relatório (horários e medições) e contate a operadora — "
    "ela consegue testar o trecho que este monitor não enxerga",
]


def _fmt_ms(v: Optional[float]) -> str:
    return "—" if v is None else ("%.0f ms" % v if v >= 10 else stats.br(v) + " ms")


def _fmt_pct(v: Optional[float]) -> str:
    return "—" if v is None else stats.br(v) + "%"


def _clock(ts: int, with_date: bool) -> str:
    return time.strftime("%d/%m %H:%M" if with_date else "%H:%M", time.localtime(ts / 1000.0))


def _when(eps: Sequence[dict], step_ms: int, with_date: bool, unit: str = "ms") -> dict:
    """Resumo temporal de uma lista de episódios."""
    total_s = sum((e["end"] - e["start"] + step_ms) for e in eps) / 1000.0
    worst = max(eps, key=lambda e: e["worst"])
    first, last = eps[0]["start"], eps[-1]["end"] + step_ms
    if len(eps) == 1:
        text = "Entre %s e %s (%s)." % (_clock(first, with_date), _clock(last, with_date),
                                        format_duration(total_s))
    else:
        text = "%d episódios entre %s e %s, somando %s. O pior foi às %s." % (
            len(eps), _clock(first, with_date), _clock(last, with_date), format_duration(total_s),
            _clock(worst["worst_ts"], with_date))
    return {"first": first, "last": last, "episodes": len(eps), "total_s": round(total_s),
            "worst": round(worst["worst"], 1), "worst_ts": worst["worst_ts"], "worst_unit": unit, "text": text}


def _finding(fid: str, severity: str, title: str, indicator: str, detected: str, when: Optional[dict],
             scope: str, causes: List[str], suggestions: List[str], evidence: List[Tuple[str, str]],
             scope_note: Optional[str] = None) -> dict:
    label, explanation = SCOPES[scope]
    return {
        "id": fid, "severity": severity, "title": title, "indicator": indicator, "detected": detected,
        "when": when, "scope": {"key": scope, "label": label, "explanation": scope_note or explanation},
        "causes": causes, "suggestions": suggestions,
        "evidence": [{"label": k, "value": v} for k, v in evidence],
    }


def _locate(metric: str, inet_value: Optional[float], gw: Optional[dict], gw_floor: float) -> str:
    """Decide onde o sintoma aparece comparando o roteador com a internet."""
    if gw is None or not gw.get("sent"):
        return "undetermined"
    gw_value = gw.get(metric)
    if gw_value is None:
        return "undetermined"
    if gw_value >= gw_floor and (inet_value is None or gw_value >= 0.5 * inet_value):
        return "local"
    return "upstream"


def _filter(points: Sequence[tuple], windows: Sequence[Tuple[int, int]], pad_ms: int) -> List[tuple]:
    if not windows:
        return list(points)
    return [p for p in points if not any(a - pad_ms <= p[0] <= b + pad_ms for a, b in windows)]


def diagnose(storage, settings, range_key: str = "1h", now: Optional[int] = None,
             target_names: Optional[Dict[str, dict]] = None) -> dict:
    if range_key not in RANGES:
        raise ValueError("Intervalo desconhecido: %s" % range_key)
    now = now_ms() if now is None else now
    seconds = RANGES[range_key][0]
    frm, to = now - seconds * 1000, now + 1
    with_date = seconds > 86400
    th = settings.get("thresholds")
    plan = settings.get("speedtest")
    names = target_names or {}

    def name_of(key: str) -> str:
        return (names.get(key) or {}).get("name") or key

    outages = list(reversed(storage.outages(frm, to, limit=5000)))
    outage_windows = [(o["start_ts"], o["end_ts"] or now) for o in outages]
    busy_windows = storage.speedtest_windows(frm, to)
    excluded = busy_windows + outage_windows

    summary = storage.ping_summary(frm, to, exclude=excluded)
    inet = summary.get(INTERNET)
    gw = summary.get(GATEWAY)
    externals = {k: v for k, v in summary.items() if k not in (INTERNET, GATEWAY)}
    step_ms = 15000 if seconds <= 3600 else 60000
    pad = 0 if seconds <= 3600 else 60000
    points = _filter(storage.ping_points(INTERNET, frm, to), excluded, pad)

    findings: List[dict] = []
    checks: List[dict] = []
    result = {"range": range_key, "from": frm, "to": now, "generated_ts": now_ms(), "findings": findings,
              "checks": checks, "notes": []}

    monitored = storage.ping_summary(frm, to).get(INTERNET)
    if not monitored or monitored["sent"] < 20:
        result.update(status="insufficient",
                      headline="Ainda não há medições suficientes neste período para um diagnóstico.")
        result["notes"].append("O diagnóstico precisa de pelo menos alguns minutos de monitoramento. "
                               "Deixe o monitor aberto e volte em instantes, ou escolha um período maior.")
        return result

    # ------------------------------------------------------------- quedas
    if outages:
        total_s = sum(o["duration_s"] for o in outages)
        longest = max(outages, key=lambda o: o["duration_s"])
        scopes = [o["scope"] for o in outages]
        main = max(set(scopes), key=scopes.count)
        scope = {"lan": "local", "wan": "upstream", "link": "device"}.get(main, "undetermined")
        severity = "critical" if len(outages) >= 3 or total_s >= 300 else "warning"
        causes, fixes = {
            "local": (["Roteador travado, reiniciando ou sem energia", "Wi-Fi caindo (sinal no limite ou interferência)"]
                      + LOCAL_CAUSES[3:], LOCAL_FIXES),
            "upstream": (UPSTREAM_CAUSES[1:], UPSTREAM_FIXES[1:]),
            "device": (["Wi-Fi do %s desligado ou fora de alcance" % DEVICE, "Cabo de rede desconectado",
                        "Troca de rede (o %s saiu de uma rede e entrou em outra)" % DEVICE],
                       ["Confira se o Wi-Fi está ligado e conectado à rede certa",
                        "Se o %s muda de rede sozinho, remova redes antigas %s" % (DEVICE, KNOWN_NETWORKS)]),
            "undetermined": (LOCAL_CAUSES[:1] + UPSTREAM_CAUSES[1:3], ["Ative o monitoramento do roteador nas "
                             "Configurações para que a próxima queda indique onde foi a falha"] + UPSTREAM_FIXES[1:2]),
        }[scope]
        detected = "%d queda%s de conexão, somando %s sem internet. A mais longa durou %s." % (
            len(outages), "s" if len(outages) > 1 else "", format_duration(total_s),
            format_duration(longest["duration_s"]))
        pattern = _hour_pattern(outages)
        if pattern:
            detected += " " + pattern
        scope_note = None
        mixed = len(set(scopes)) > 1
        if mixed:
            scope_note = SCOPES[scope][1] + " (Vale para a maioria das quedas; houve quedas de outro tipo — veja a lista.)"
        when = {"first": outages[0]["start_ts"], "last": outages[-1]["end_ts"] or now, "episodes": len(outages),
                "total_s": round(total_s), "worst": round(longest["duration_s"]), "worst_ts": longest["start_ts"],
                "worst_unit": "s",
                "text": "Primeira às %s, última às %s." % (_clock(outages[0]["start_ts"], with_date),
                                                           _clock(outages[-1]["start_ts"], with_date))
                if len(outages) > 1 else "Às %s." % _clock(outages[0]["start_ts"], with_date)}
        findings.append(_finding(
            "outages", severity, "Quedas de conexão" if len(outages) > 1 else "Queda de conexão",
            "Disponibilidade", detected, when, scope, causes, fixes,
            [("Quedas no período", str(len(outages))), ("Tempo total fora do ar", format_duration(total_s)),
             ("Queda mais longa", format_duration(longest["duration_s"])),
             ("Disponibilidade", _fmt_pct(100.0 * monitored["recv"] / monitored["sent"]))], scope_note))
    availability = 100.0 * monitored["recv"] / monitored["sent"]
    checks.append({"name": "Disponibilidade", "value": stats.br(availability, 2) + "%",
                   "status": "crit" if len(outages) >= 3 else "warn" if outages else "ok",
                   "detail": "%d queda(s)" % len(outages) if outages else "sem quedas"})

    # -------------------------------------------------------------- perda
    loss = inet["loss"] if inet else None
    responsive = {k: v for k, v in externals.items() if v["recv"] > 0}
    if responsive:
        loss = stats.mean([v["loss"] for v in responsive.values() if v["loss"] is not None])
    loss_eps = stats.episodes([(p[0], p[2]) for p in points],
                              lambda v: v >= max(th["loss_warn_pct"], 5.0), 3 * step_ms)
    loss_flag = loss is not None and (loss >= th["loss_warn_pct"] or len(loss_eps) >= 3)
    if loss_flag:
        lossy = {k: v for k, v in responsive.items() if (v["loss"] or 0) >= max(th["loss_warn_pct"], 2 * loss)}
        only_one = len(responsive) >= 2 and len(lossy) == 1 and all(
            (v["loss"] or 0) < th["loss_warn_pct"] / 2.0 for k, v in responsive.items() if k not in lossy)
        if only_one:
            key = next(iter(lossy))
            findings.append(_finding(
                "loss_single", "info", "Perda de pacotes em um único servidor", "Perda de pacotes",
                "Só %s apresenta perda (%s); os demais servidores estão normais." % (name_of(key), _fmt_pct(lossy[key]["loss"])),
                _when(loss_eps, step_ms, with_date, "%") if loss_eps else None, "service",
                ["O servidor limita respostas a ping (comum)", "Problema na rota até esse servidor específico"],
                ["Nenhuma ação necessária se os demais estão normais",
                 "Se preferir, troque esse servidor por outro nas Configurações"],
                [(name_of(k), _fmt_pct(v["loss"])) for k, v in responsive.items()]))
        else:
            scope = _locate("loss", loss, gw, 1.0)
            severity = "critical" if loss >= th["loss_crit_pct"] else "warning"
            causes, fixes = (LOCAL_CAUSES, LOCAL_FIXES) if scope == "local" else (
                (UPSTREAM_CAUSES, UPSTREAM_FIXES) if scope == "upstream" else
                (LOCAL_CAUSES[:2] + UPSTREAM_CAUSES[1:3],
                 ["Ative o monitoramento do roteador nas Configurações para localizar a origem"] + LOCAL_FIXES[:1]))
            evidence = [("Perda média (fora das quedas)", _fmt_pct(loss)), ("Limite configurado", stats.br_g(th["loss_warn_pct"]) + "%")]
            if gw:
                evidence.append(("Perda até o roteador", _fmt_pct(gw["loss"])))
            evidence += [(name_of(k), _fmt_pct(v["loss"])) for k, v in responsive.items()]
            findings.append(_finding(
                "loss", severity, "Perda de pacotes frequente", "Perda de pacotes",
                "Em média %s dos pacotes enviados aos servidores externos não tiveram resposta "
                "(limite: %s%%)." % (_fmt_pct(loss), stats.br_g(th["loss_warn_pct"])),
                _when(loss_eps, step_ms, with_date, "%") if loss_eps else None, scope, causes, fixes, evidence))
    checks.append({"name": "Perda de pacotes", "value": _fmt_pct(loss),
                   "status": "na" if loss is None else "crit" if loss >= th["loss_crit_pct"] else
                   "warn" if loss_flag else "ok",
                   "detail": "roteador: %s" % _fmt_pct(gw["loss"]) if gw else "roteador não monitorado"})

    # ----------------------------------------------------------- latência
    avg = inet["avg"] if inet else None
    lat_eps = stats.episodes([(p[0], p[1]) for p in points], lambda v: v >= th["latency_warn_ms"], 3 * step_ms)
    lat_time = sum(e["end"] - e["start"] + step_ms for e in lat_eps) / 1000.0
    lat_flag = avg is not None and (avg >= th["latency_warn_ms"] or len(lat_eps) >= 3 or lat_time >= 120)
    # Um único servidor lento não é problema da conexão: a mediana dos demais segue normal.
    slow = {k: v for k, v in responsive.items() if v["avg"] is not None and v["avg"] >= th["latency_warn_ms"]}
    if len(responsive) >= 2 and len(slow) == 1 and avg is not None and avg < th["latency_warn_ms"]:
        key = next(iter(slow))
        findings.append(_finding(
            "latency_single", "info", "Latência alta para um único servidor", "Latência",
            "Só %s responde devagar (%s em média); os demais estão normais." % (name_of(key), _fmt_ms(slow[key]["avg"])),
            None, "service", ["Servidor distante ou rota mais longa até ele"],
            ["Nenhuma ação necessária", "Se preferir, troque esse servidor nas Configurações"],
            [(name_of(k), _fmt_ms(v["avg"])) for k, v in responsive.items()]))
    if lat_flag:
        scope = _locate("avg", avg, gw, 30.0)
        severity = "critical" if avg >= th["latency_crit_ms"] else "warning"
        causes, fixes = (LOCAL_CAUSES, LOCAL_FIXES) if scope == "local" else (
            (UPSTREAM_CAUSES, UPSTREAM_FIXES) if scope == "upstream" else
            (LOCAL_CAUSES[:2] + UPSTREAM_CAUSES[:2],
             ["Ative o monitoramento do roteador nas Configurações para localizar a origem"] + UPSTREAM_FIXES[:1]))
        evidence = [("Latência média", _fmt_ms(avg)), ("Pico registrado", _fmt_ms(inet["max"])),
                    ("Limite configurado", "%d ms" % th["latency_warn_ms"])]
        if gw:
            evidence.append(("Latência até o roteador", _fmt_ms(gw["avg"])))
        when = _when(lat_eps, step_ms, with_date) if lat_eps else None
        if when:
            usage = _traffic_at(storage, when["worst_ts"])
            if usage:
                evidence.append(("Tráfego deste %s no pior momento" % DEVICE, usage))
        detected = ("A latência média até a internet foi de %s (limite: %d ms)." % (_fmt_ms(avg), th["latency_warn_ms"])
                    if avg >= th["latency_warn_ms"] else
                    "A média do período (%s) está dentro do limite, mas houve %d episódios acima de %d ms."
                    % (_fmt_ms(avg), len(lat_eps), th["latency_warn_ms"]))
        findings.append(_finding("latency", severity, "Latência acima do normal", "Latência", detected, when,
                                 scope, causes, fixes, evidence))
    checks.append({"name": "Latência", "value": _fmt_ms(avg),
                   "status": "na" if avg is None else "crit" if avg >= th["latency_crit_ms"] else
                   "warn" if lat_flag else "ok",
                   "detail": "roteador: %s" % _fmt_ms(gw["avg"]) if gw else "roteador não monitorado"})

    # -------------------------------------------------------------- jitter
    jitters = [v["jitter"] for v in responsive.values() if v["jitter"] is not None]
    jit = stats.mean(jitters) if jitters else None
    jit_eps = stats.episodes([(p[0], p[3]) for p in points], lambda v: v >= th["jitter_warn_ms"], 3 * step_ms)
    jit_flag = jit is not None and (jit >= th["jitter_warn_ms"] or len(jit_eps) >= 3)
    if jit_flag:
        scope = _locate("jitter", jit, gw, 10.0)
        causes = (["Wi-Fi com interferência ou sinal oscilando"] + LOCAL_CAUSES[1:3]) if scope == "local" else (
            ["Link compartilhado com tráfego pesado (uploads, chamadas, jogos ao mesmo tempo)"] + UPSTREAM_CAUSES[1:3])
        fixes = LOCAL_FIXES if scope == "local" else (
            ["Ative QoS/SQM no roteador, se disponível, para priorizar chamadas e jogos"] + UPSTREAM_FIXES[:2])
        evidence = [("Jitter médio", _fmt_ms(jit)), ("Limite configurado", "%d ms" % th["jitter_warn_ms"])]
        if gw:
            evidence.append(("Jitter até o roteador", _fmt_ms(gw["jitter"])))
        findings.append(_finding(
            "jitter", "warning", "Oscilação na latência (jitter)", "Jitter",
            "O tempo de resposta varia %s entre medições seguidas (limite: %d ms). Isso afeta "
            "chamadas de vídeo, voz e jogos mesmo com boa velocidade." % (_fmt_ms(jit), th["jitter_warn_ms"]),
            _when(jit_eps, step_ms, with_date) if jit_eps else None, scope, causes, fixes, evidence))
    checks.append({"name": "Jitter", "value": _fmt_ms(jit),
                   "status": "na" if jit is None else "warn" if jit_flag else "ok", "detail": None})

    # ----------------------------------------------- rede local (roteador)
    if gw and gw["sent"] >= 20 and not any(f["scope"]["key"] == "local" for f in findings):
        if (gw["loss"] or 0) >= 2.0 or (gw["avg"] or 0) >= 30.0:
            findings.append(_finding(
                "gateway", "info", "Rede local com resposta irregular", "Roteador",
                "O roteador respondeu em %s em média, com %s de perda. A internet não chegou a ser afetada "
                "acima dos limites, mas é o trecho a observar." % (_fmt_ms(gw["avg"]), _fmt_pct(gw["loss"])),
                None, "local", LOCAL_CAUSES[:3], LOCAL_FIXES,
                [("Latência até o roteador", _fmt_ms(gw["avg"])), ("Perda até o roteador", _fmt_pct(gw["loss"]))]))
    if gw:
        checks.append({"name": "Roteador", "value": _fmt_ms(gw["avg"]),
                       "status": "warn" if (gw["loss"] or 0) >= 2.0 or (gw["avg"] or 0) >= 30.0 else "ok",
                       "detail": "perda: %s" % _fmt_pct(gw["loss"])})
    else:
        result["notes"].append("O roteador não está sendo monitorado; sem ele o diagnóstico não consegue "
                               "separar problemas da rede local dos que vêm de fora.")

    # ------------------------------------------- servidor que não responde
    for key, v in externals.items():
        if v["recv"] == 0 and v["sent"] >= 20 and responsive:
            findings.append(_finding(
                "target_silent_" + key, "info", "%s não responde a ping" % name_of(key), "Servidores de teste",
                "Nenhuma das %d sondas enviadas a %s teve resposta, enquanto os outros servidores responderam. "
                "Ele foi desconsiderado nas médias." % (v["sent"], name_of(key)),
                None, "service", ["O servidor (ou algo no caminho) bloqueia ICMP"],
                ["Troque esse servidor por outro nas Configurações"], [("Sondas sem resposta", str(v["sent"]))]))

    _dns_findings(storage, th, frm, to, findings, checks)
    _service_findings(storage, settings, frm, to, findings, checks)
    _speed_findings(storage, plan, frm, to, findings, checks, result["notes"], with_date)
    _wifi_findings(storage, frm, to, findings, checks)

    findings.sort(key=lambda f: SEVERITY_ORDER[f["severity"]])
    worst = findings[0]["severity"] if findings else None
    if worst == "critical":
        result.update(status="problem", headline="%d problema%s exige%s atenção." % (
            sum(1 for f in findings if f["severity"] == "critical"),
            "s" if sum(1 for f in findings if f["severity"] == "critical") > 1 else "",
            "m" if sum(1 for f in findings if f["severity"] == "critical") > 1 else ""))
    elif worst == "warning":
        result.update(status="attention", headline="A conexão funcionou, mas com pontos de atenção.")
    elif worst == "info":
        result.update(status="ok", headline="Nenhum problema relevante; há observações informativas.")
    else:
        result.update(status="ok", headline="Nenhum problema detectado neste período.")
    result["summary"] = {
        "availability_pct": round(availability, 3), "latency_ms": avg, "jitter_ms": jit, "loss_pct": loss,
        "outages": len(outages), "samples": monitored["sent"],
        "excluded_speedtests": len(busy_windows),
    }
    if busy_windows:
        result["notes"].append("%d teste(s) de velocidade ocorreram no período; as medições feitas durante "
                               "eles foram desconsideradas, pois o próprio teste ocupa o link." % len(busy_windows))
    return result


def _hour_pattern(outages: Sequence[dict]) -> Optional[str]:
    """Aponta concentração de quedas numa mesma faixa de 3 horas do dia."""
    if len(outages) < 4:
        return None
    hours = [time.localtime(o["start_ts"] / 1000.0).tm_hour for o in outages]
    best_start, best = 0, 0
    for start in range(24):
        n = sum(1 for h in hours if (h - start) % 24 < 3)
        if n > best:
            best_start, best = start, n
    if best >= 0.6 * len(hours):
        return "%d das %d quedas começaram entre %02dh e %02dh." % (best, len(hours), best_start, (best_start + 3) % 24)
    return None


def _traffic_at(storage, ts: int) -> Optional[str]:
    minute = ts // 60000 * 60000
    rows = storage.query("SELECT rx_bytes, tx_bytes, seconds FROM traffic_minute WHERE ts = ?", (minute,))
    if not rows or not rows[0]["seconds"]:
        return None
    r = rows[0]
    return "↓ %s Mbps, ↑ %s Mbps" % (stats.br(r["rx_bytes"] * 8 / r["seconds"] / 1e6),
                                     stats.br(r["tx_bytes"] * 8 / r["seconds"] / 1e6))


def _dns_findings(storage, th: dict, frm: int, to: int, findings: List[dict], checks: List[dict]) -> None:
    summary = storage.dns_summary(frm, to)
    system = {k: v for k, v in summary.items() if v["kind"] == "system"}
    reference = {k: v for k, v in summary.items() if v["kind"] == "reference"}
    if not system:
        checks.append({"name": "DNS", "value": "—", "status": "na", "detail": "sem medições no período"})
        return
    total = sum(v["total"] for v in system.values())
    ok = sum(v["ok"] for v in system.values())
    fail_pct = 100.0 * (total - ok) / total if total else 0.0
    times = [v["avg"] for v in system.values() if v["avg"] is not None]
    avg = min(times) if times else None
    ref_times = [v["avg"] for v in reference.values() if v["avg"] is not None]
    ref_avg = min(ref_times) if ref_times else None
    ref_ok = sum(v["ok"] for v in reference.values())
    ref_total = sum(v["total"] for v in reference.values())
    evidence = [("Consultas ao DNS do sistema", str(total)), ("Falhas", "%d (%s)" % (total - ok, _fmt_pct(fail_pct))),
                ("Tempo médio de resposta", _fmt_ms(avg))]
    if ref_avg is not None:
        evidence.append(("Resolvedores públicos de referência", _fmt_ms(ref_avg)))
    status = "ok"
    if total >= 6 and fail_pct >= 5.0:
        status = "crit" if fail_pct >= 25.0 else "warn"
        ref_healthy = ref_total >= 3 and ref_ok / ref_total >= 0.95
        rows = storage.dns_points("system", frm, to)
        fails = [r for r in rows if not r["ok"]]
        when = None
        if fails:
            when = {"first": fails[0]["ts"], "last": fails[-1]["ts"], "episodes": len(fails), "total_s": None,
                    "worst": None, "worst_ts": fails[-1]["ts"], "worst_unit": None,
                    "text": "%d consultas falharam; a mais recente às %s (%s)." % (
                        len(fails), _clock(fails[-1]["ts"], to - frm > 86400000), fails[-1]["error"] or "sem detalhe")}
        note = SCOPES["dns"][1]
        if ref_healthy:
            note += " Os resolvedores públicos responderam normalmente no mesmo período."
        findings.append(_finding(
            "dns_fail", "critical" if status == "crit" else "warning", "Falhas na resolução de nomes (DNS)", "DNS",
            "%s das consultas ao DNS em uso falharam. Quando o DNS falha, sites não abrem pelo nome "
            "mesmo com a internet funcionando." % _fmt_pct(fail_pct), when, "dns",
            ["Serviço de DNS do roteador instável ou sobrecarregado", "DNS do provedor fora do ar ou lento",
             "Roteador precisando ser reiniciado"],
            ["Troque o DNS do %s (%s) para 1.1.1.1 e 8.8.8.8" % (DEVICE, DNS_SETTINGS),
             "Ou configure esses servidores no roteador, para valer para toda a casa", "Reinicie o roteador"],
            evidence, note))
    elif avg is not None and avg >= th["dns_warn_ms"]:
        status = "warn"
        findings.append(_finding(
            "dns_slow", "warning", "DNS lento", "DNS",
            "O DNS em uso leva %s em média para responder (limite: %d ms). Cada site novo aberto "
            "espera esse tempo antes de começar a carregar." % (_fmt_ms(avg), th["dns_warn_ms"]), None, "dns",
            ["Servidor DNS distante ou sobrecarregado", "Roteador lento para repassar as consultas"],
            ["Troque o DNS para 1.1.1.1 e 8.8.8.8 no %s ou no roteador" % DEVICE], evidence))
    elif avg is not None and ref_avg is not None and avg >= 50.0 and avg >= 3.0 * ref_avg:
        findings.append(_finding(
            "dns_compare", "info", "Há DNS mais rápido disponível", "DNS",
            "O DNS em uso responde em %s; os resolvedores públicos de referência respondem em %s."
            % (_fmt_ms(avg), _fmt_ms(ref_avg)), None, "dns", ["O DNS configurado é mais lento que as alternativas públicas"],
            ["Opcional: troque o DNS para 1.1.1.1 e 8.8.8.8"], evidence))
    checks.append({"name": "DNS", "value": _fmt_ms(avg), "status": status,
                   "detail": "falhas: %s" % _fmt_pct(fail_pct)})


def _service_findings(storage, settings, frm: int, to: int, findings: List[dict], checks: List[dict]) -> None:
    summary = storage.http_summary(frm, to)
    if not summary:
        checks.append({"name": "Serviços externos", "value": "—", "status": "na", "detail": "sem medições no período"})
        return
    labels = {t["url"]: t["name"] for t in settings.get("monitor.http_targets")}
    measured = {k: v for k, v in summary.items() if v["total"] >= 3}
    failing = {k: v for k, v in measured.items() if v["fail_pct"] >= 20.0}
    healthy = {k: v for k, v in measured.items() if v["fail_pct"] < 5.0}
    evidence = [(labels.get(k, k), "%s de falhas em %d verificações" % (_fmt_pct(v["fail_pct"]), v["total"]))
                for k, v in measured.items()]
    status = "ok"
    if failing and healthy:
        status = "warn"
        names = ", ".join(labels.get(k, k) for k in failing)
        findings.append(_finding(
            "service_down", "info", "Serviço externo com falhas: %s" % names, "Serviços externos",
            "%s falhou em parte das verificações, enquanto os outros serviços responderam normalmente." % names,
            None, "service", ["Instabilidade no próprio serviço", "Bloqueio ou problema de rota até esse serviço"],
            ["Consulte a página de status do serviço", "Nenhuma ação na sua rede é necessária se os demais funcionam"],
            evidence))
    elif failing and not healthy and len(measured) >= 2:
        status = "crit"
        findings.append(_finding(
            "services_all", "warning", "Falhas ao acessar vários serviços", "Serviços externos",
            "Todos os serviços monitorados falharam em parte das verificações HTTP no período.", None, "undetermined",
            ["Instabilidade geral da conexão", "Falha de DNS (os serviços são acessados pelo nome)",
             "Firewall, proxy ou VPN interferindo nas conexões HTTPS"],
            ["Compare com os achados de DNS e de perda de pacotes deste relatório",
             "Desative temporariamente VPN ou proxy e observe"], evidence))
    up = [100.0 - v["fail_pct"] for v in measured.values()]
    checks.append({"name": "Serviços externos", "value": stats.br(stats.mean(up)) + "%" if up else "—", "status": status,
                   "detail": "%d serviço(s) verificados" % len(measured)})


def _speed_findings(storage, plan: dict, frm: int, to: int, findings: List[dict], checks: List[dict],
                    notes: List[str], with_date: bool) -> None:
    tests = [t for t in storage.speedtests(frm, to) if t["status"] == "ok"]
    if not tests:
        last = storage.last_speedtest(only_ok=True)
        tests = [last] if last else []
        in_period = False
    else:
        in_period = True
    if not tests:
        checks.append({"name": "Velocidade", "value": "—", "status": "na", "detail": "nenhum teste realizado"})
        return
    down = [t["download_mbps"] for t in tests]
    up = [t["upload_mbps"] for t in tests]
    avg_down, avg_up = stats.mean(down), stats.mean(up)
    latest = tests[0]
    status = "ok"
    pct = plan["min_expected_pct"]
    plan_down, plan_up = plan["plan_download_mbps"], plan["plan_upload_mbps"]
    if not plan_down and not plan_up:
        notes.append("Informe a velocidade contratada em Configurações › Teste de velocidade para que o "
                     "diagnóstico compare os resultados com o seu plano.")
    low = []
    if plan_down and avg_down < plan_down * pct / 100.0:
        low.append(("download", avg_down, plan_down))
    if plan_up and avg_up < plan_up * pct / 100.0:
        low.append(("upload", avg_up, plan_up))
    if low:
        status = "warn"
        wifi_tests = [t for t in tests if t.get("iface_kind") == "wifi"]
        rates = [((t.get("detail") or {}).get("wifi") or {}).get("tx_rate") for t in wifi_tests]
        rates = [r for r in rates if r]
        link = stats.mean(rates) if rates else None
        evidence = [("Testes considerados", "%d%s" % (len(tests), "" if in_period else " (último disponível)")),
                    ("Download médio", stats.br(avg_down) + " Mbps"), ("Upload médio", stats.br(avg_up) + " Mbps")]
        for label, value, contracted in low:
            evidence.append(("%s contratado" % label.capitalize(), "%s Mbps (medido: %.0f%%)" % (stats.br_g(contracted), 100 * value / contracted)))
        if link:
            evidence.append(("Taxa do enlace Wi-Fi durante os testes", "%.0f Mbps" % link))
        if wifi_tests and len(wifi_tests) == len(tests):
            # A vazão real do Wi-Fi fica bem abaixo da taxa do enlace; se o medido já passa de ~45% dela,
            # o próprio Wi-Fi é o gargalo plausível.
            wifi_bound = link is not None and avg_down >= 0.45 * link
            scope = "local"
            note = ("Todos os testes foram feitos por Wi-Fi. " + (
                "A taxa do enlace (%.0f Mbps) é compatível com o resultado: o Wi-Fi é o gargalo provável." % link
                if wifi_bound else
                "Wi-Fi quase sempre entrega menos que o plano; só um teste por cabo mostra o que chega ao roteador."))
            causes = ["Limite do Wi-Fi (padrão, banda, distância, interferência)", "Outros aparelhos usando a rede durante o teste"]
            fixes = ["Repita o teste com o %s ligado por cabo ao roteador" % DEVICE,
                     "Se por cabo também ficar abaixo, aí sim leve os resultados à operadora"]
        else:
            scope, note = "undetermined", None
            causes = ["Outros aparelhos usando a rede durante o teste", "Limitação do roteador ou do cabo de rede (ex.: porta de 100 Mbps)",
                      "Entrega abaixo do contratado pela operadora"]
            fixes = ["Repita o teste em horários diferentes, com os outros aparelhos parados",
                     "Teste com o %s ligado direto ao modem/ONU, se possível" % DEVICE,
                     "Persistindo por cabo, leve o histórico de testes à operadora"]
        findings.append(_finding(
            "speed_low", "warning", "Velocidade abaixo do esperado", "Velocidade",
            "A média dos testes ficou abaixo de %d%% do plano informado: %s." % (
                pct, "; ".join("%s %s de %s Mbps" % (l, stats.br(v), stats.br_g(c)) for l, v, c in low)),
            {"first": tests[-1]["ts"], "last": tests[0]["ts"], "episodes": len(tests), "total_s": None, "worst": None,
             "worst_ts": tests[0]["ts"], "worst_unit": None,
             "text": "Com base em %d teste(s); o mais recente às %s." % (len(tests), _clock(tests[0]["ts"], with_date))},
            scope, causes, fixes, evidence, note))
    if len(down) >= 3 and min(down) > 0 and max(down) / min(down) >= 2.0:
        findings.append(_finding(
            "speed_varies", "info", "Velocidade varia bastante entre os testes", "Velocidade",
            "O download foi de %s a %s Mbps em %d testes." % (stats.br(min(down)), stats.br(max(down)), len(down)), None,
            "undetermined", ["Uso da rede por outros aparelhos em alguns horários", "Wi-Fi oscilando",
                             "Congestionamento em horários de pico"],
            ["Compare os horários dos testes na página de Velocidade para ver se há um padrão"],
            [("Menor download", stats.br(min(down)) + " Mbps"), ("Maior download", stats.br(max(down)) + " Mbps")]))
    idle = latest.get("ping_ms")
    loaded = [v for v in (latest.get("loaded_ping_down_ms"), latest.get("loaded_ping_up_ms")) if v is not None]
    if idle is not None and loaded and max(loaded) - idle >= 100.0:
        findings.append(_finding(
            "bufferbloat", "info", "A latência sobe muito quando o link está em uso", "Latência sob carga",
            "No último teste de velocidade a latência foi de %s em repouso para %s com o link ocupado. "
            "Na prática, chamadas e jogos travam quando alguém faz download ou upload pesado."
            % (_fmt_ms(idle), _fmt_ms(max(loaded))), None, "upstream",
            ["Fila grande no roteador ou no modem (bufferbloat)"],
            ["Ative QoS inteligente/SQM (fq_codel ou CAKE) no roteador, se ele oferecer",
             "Limite a velocidade de backups e uploads em segundo plano"],
            [("Latência em repouso", _fmt_ms(idle)), ("Latência durante download", _fmt_ms(latest.get("loaded_ping_down_ms"))),
             ("Latência durante upload", _fmt_ms(latest.get("loaded_ping_up_ms")))],
            "Efeito medido no caminho após o roteador durante o teste; o ajuste normalmente é feito no roteador."))
    checks.append({"name": "Velocidade", "value": "↓ %.0f / ↑ %.0f Mbps" % (avg_down, avg_up), "status": status,
                   "detail": "%d teste(s)%s" % (len(tests), "" if in_period else ", fora do período")})


def _wifi_findings(storage, frm: int, to: int, findings: List[dict], checks: List[dict]) -> None:
    w = storage.wifi_summary(frm, to)
    if not w:
        return
    snr = (w["rssi"] - w["noise"]) if w["noise"] is not None else None
    weak = w["rssi"] <= -70 or (w["min_rssi"] is not None and w["min_rssi"] <= -80)
    noisy = snr is not None and snr < 20
    if weak or noisy:
        findings.append(_finding(
            "wifi_weak", "warning" if w["rssi"] <= -75 else "info", "Sinal Wi-Fi fraco", "Wi-Fi",
            "O sinal médio foi de %.0f dBm (mínimo de %s dBm). Abaixo de −70 dBm a conexão perde "
            "velocidade e fica sujeita a perdas e oscilações." % (w["rssi"], w["min_rssi"]), None, "local",
            ["Distância ou obstáculos entre o %s e o roteador" % DEVICE, "Interferência de outras redes ou aparelhos"],
            ["Aproxime o %s do roteador ou reposicione o roteador (alto, central, longe de metal)" % DEVICE,
             "Considere um sistema mesh ou repetidor, ou use cabo neste ponto"],
            [("Sinal médio (RSSI)", "%.0f dBm" % w["rssi"]), ("Sinal mínimo", "%s dBm" % w["min_rssi"]),
             ("Relação sinal-ruído", "%.0f dB" % snr if snr is not None else "—"),
             ("Taxa média do enlace", "%.0f Mbps" % w["tx_rate"] if w["tx_rate"] else "—")]))
    checks.append({"name": "Sinal Wi-Fi", "value": "%.0f dBm" % w["rssi"],
                   "status": "warn" if weak or noisy else "ok",
                   "detail": "SNR: %.0f dB" % snr if snr is not None else None})

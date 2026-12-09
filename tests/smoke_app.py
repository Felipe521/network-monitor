"""Teste de ponta a ponta: abre o monitor de verdade, deixa medir, usa a API e encerra.

Uso: ``python tests/smoke_app.py``. Roda no GitHub Actions (Windows e macOS) e
também à mão. Não faz teste de velocidade (gastaria centenas de MB).

O que confere:
  * o monitor sobe e responde em 127.0.0.1;
  * as leituras do sistema funcionam: interface, IP, roteador, DNS, tráfego e ping;
  * verificação rápida (rajada de ping, DNS, serviços e traceroute) e busca de dispositivos;
  * o encerramento por sinal (Ctrl+Break no Windows, SIGTERM no macOS) é limpo:
    código 0, log de encerramento e banco íntegro.
"""

import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IS_WINDOWS = sys.platform == "win32"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def call(base: str, path: str, method: str = "GET", body=None, timeout: float = 90.0):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={"Content-Type": "application/json", "X-Requested-With": "netmon"})
    with OPENER.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def wait_for(predicate, timeout: float, step: float = 0.5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(step)
    return None


def main() -> int:
    data_dir = Path(tempfile.mkdtemp(prefix="netmon-smoke-"))
    port = free_port()
    base = "http://127.0.0.1:%d" % port
    log_path = data_dir / "saida.txt"
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if IS_WINDOWS else 0
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    with open(str(log_path), "w", encoding="utf-8") as out:
        proc = subprocess.Popen([sys.executable, "-m", "netmon", "--no-browser", "--data-dir", str(data_dir),
                                 "--port", str(port)], cwd=str(ROOT), stdout=out, stderr=subprocess.STDOUT,
                                env=env, creationflags=flags)
    problems = []
    report = {}
    try:
        def state():
            try:
                return call(base, "/api/state", timeout=3)
            except OSError:
                return None

        first = wait_for(state, 40)
        if not first:
            problems.append("o monitor não respondeu em 40 s")
            return finish(proc, data_dir, log_path, problems, report)
        report["app"] = first["app"]
        expected_os = "windows" if IS_WINDOWS else "macos"
        if first["app"].get("os") != expected_os:
            problems.append("sistema informado: %r (esperado %r)" % (first["app"].get("os"), expected_os))

        # Deixa os coletores trabalharem: ping a cada 2 s, tráfego a cada 2 s, DNS aos 3 s, serviços aos 5 s.
        s = wait_for(lambda: (lambda st: st if st and st["traffic"].get("rx_bps") is not None
                              and st["http"].get("results") else None)(state()), 45, 1.0) or state()
        net = s["netinfo"]
        report["netinfo"] = net
        report["wifi"] = s["wifi"]
        report["traffic"] = s["traffic"]
        report["connection"] = {k: s["connection"].get(k) for k in ("state", "rtt", "loss", "via", "reasons")}
        report["targets"] = {k: {"rtt": v.get("rtt"), "sent": v.get("sent"), "recv": v.get("recv")}
                             for k, v in (s["connection"].get("targets") or {}).items()}
        report["dns"] = s["dns"].get("results")
        report["http"] = [(r["name"], r["ok"], r["ms"], r["error"]) for r in s["http"].get("results") or []]
        for key in ("interface", "local_ip", "prefix"):
            if not net.get(key):
                problems.append("netinfo.%s vazio" % key)
        if not net.get("dns"):
            problems.append("nenhum servidor DNS lido do sistema")
        if s["traffic"].get("rx_bps") is None:
            problems.append("sem leitura de tráfego da interface")
        sent = sum(v.get("sent") or 0 for v in (s["connection"].get("targets") or {}).values())
        if not sent:
            problems.append("nenhum ping enviado")
        if not any(r[1] for r in report["http"]):
            problems.append("nenhum serviço externo respondeu (HTTP)")

        check = call(base, "/api/diagnostics/check", "POST", {}, timeout=120)
        report["quick_check"] = {"ping": check.get("ping"), "route": check.get("route"),
                                 "duration_s": check.get("duration_s")}
        route = check.get("route") or {}
        if route.get("error") or not route.get("hops"):
            problems.append("traceroute sem saltos: %s" % route.get("error"))

        try:
            call(base, "/api/devices/scan", "POST", {})
        except urllib.error.HTTPError as exc:
            if exc.code != 409:   # 409: a busca automática da abertura já está rodando; basta esperar
                raise
        done = wait_for(lambda: (lambda st: st if st and not st["devices"]["running"]
                                 and st["devices"].get("last_scan_ts") else None)(state()), 90, 1.0)
        report["devices"] = done["devices"] if done else "busca não terminou em 90 s"
        devices = call(base, "/api/devices").get("items") or []
        report["device_list"] = [(d["ip"], d["mac"], d["display_name"], d["status"]) for d in devices][:20]
        if not done:
            problems.append("a busca de dispositivos não terminou")
        elif done["devices"].get("error"):
            problems.append("busca de dispositivos: %s" % done["devices"]["error"])
        elif not any(d["role"] == "self" for d in devices):
            problems.append("a busca não registrou o próprio computador")

        if os.environ.get("CI"):   # fora do CI apareceria uma notificação na tela de quem roda
            try:
                call(base, "/api/notifications/test", "POST", {}, timeout=30)
                report["notification"] = "entregue ao sistema"
            except OSError as exc:   # sem sessão de usuário (servidor de CI) a notificação pode ser recusada
                report["notification"] = "recusada: %s" % exc
    except Exception as exc:
        problems.append("erro no teste: %r" % exc)
    return finish(proc, data_dir, log_path, problems, report)


def finish(proc, data_dir: Path, log_path: Path, problems: list, report: dict) -> int:
    if proc.poll() is None:
        try:   # o mesmo caminho do Ctrl+C / Ctrl+Break na janela do monitor
            proc.send_signal(signal.CTRL_BREAK_EVENT if IS_WINDOWS else signal.SIGTERM)
        except OSError as exc:
            problems.append("não foi possível enviar o sinal de encerramento: %s" % exc)
            proc.terminate()
        try:
            code = proc.wait(20)
        except subprocess.TimeoutExpired:
            proc.kill()
            code = proc.wait()
            problems.append("o monitor não encerrou em 20 s após o sinal")
        report["exit_code"] = code
        if code != 0:
            problems.append("código de saída %s" % code)
    log_file = data_dir / "logs" / "netmon.log"
    log_text = log_file.read_text(encoding="utf-8", errors="replace") if log_file.exists() else ""
    if "Monitoramento encerrado." not in log_text:
        problems.append("o log não registra o encerramento do monitoramento")
    errors = [line for line in log_text.splitlines() if " ERROR " in line or "Traceback" in line]
    if errors:
        problems.append("erros no log: %s" % errors[:5])
    db = data_dir / "netmon.db"
    if db.exists():
        con = sqlite3.connect(str(db))
        report["db_integrity"] = con.execute("PRAGMA integrity_check").fetchone()[0]
        report["ping_cycles"] = con.execute("SELECT COUNT(DISTINCT ts) FROM ping_samples").fetchone()[0]
        con.close()
        if report["db_integrity"] != "ok":
            problems.append("banco com problema: %s" % report["db_integrity"])
        if not report["ping_cycles"]:
            problems.append("nenhum ciclo de ping gravado")
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    print("\n--- saída do monitor ---\n" + log_path.read_text(encoding="utf-8", errors="replace")[-4000:])
    if problems:
        print("\nPROBLEMAS:\n  - " + "\n  - ".join(problems))
        return 1
    print("\nTudo certo: o monitor abriu, mediu e encerrou de forma limpa.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

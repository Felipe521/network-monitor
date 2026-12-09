"""Confere os arquivos .bat do Windows como alguém de fato os usaria. Só no Windows (CI).

Uso: ``python tests/ci_windows_scripts.py``. ATENÇÃO: instala e depois remove o
início automático do usuário atual e usa a porta padrão 8765, por isso é feito
para a máquina descartável do GitHub Actions, não para o seu computador.

O projeto é copiado para uma pasta com espaços, parênteses e acentos, como
"C:\\Users\\João\\Área de Trabalho (cópia)", que costuma quebrar arquivos .bat.
"""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
STARTUP_LINK = (Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
                / "Startup" / "Network Monitor.lnk")
DEFAULT_URL = "http://127.0.0.1:8765"
problems = []


def bat(path: Path, *args: str, timeout: float = 120.0) -> subprocess.CompletedProcess:
    """Roda um .bat como o Explorador de Arquivos: ``cmd /c ""caminho" args"`` (Enter responde às pausas).

    A saída vai para arquivo, não para pipe: o monitor que o .bat deixa rodando herda a
    saída, e um pipe ficaria aberto até ele terminar.
    """
    line = 'cmd.exe /d /s /c ""%s"%s"' % (path, "".join(" " + a for a in args))
    work = Path(tempfile.mkdtemp(prefix="netmon-bat-io-"))
    (work / "in.txt").write_bytes(b"\r\n" * 4)
    with open(str(work / "in.txt"), "rb") as stdin, open(str(work / "out.txt"), "wb") as stdout:
        proc = subprocess.run(line, cwd=str(path.parent), stdin=stdin, stdout=stdout,
                              stderr=subprocess.STDOUT, timeout=timeout)
    out = (work / "out.txt").read_bytes().decode("utf-8", errors="replace")
    print("\n>>> %s %s  (código %s)\n%s" % (path.name, " ".join(args), proc.returncode, out.strip()))
    return subprocess.CompletedProcess(line, proc.returncode, out, "")


def check(condition: bool, message: str) -> None:
    print(("  ok: " if condition else "  FALHOU: ") + message)
    if not condition:
        problems.append(message)


def state(url: str = DEFAULT_URL):
    try:
        with OPENER.open(url + "/api/state", timeout=3) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except OSError:
        return None


def wait_for(predicate, timeout: float):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.5)
    return None


def shortcut_info(link: Path) -> dict:
    script = ("$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:LINK); "
              "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
              "@{target=$s.TargetPath; args=$s.Arguments; dir=$s.WorkingDirectory} | ConvertTo-Json")
    out = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                         env=dict(os.environ, LINK=str(link)), capture_output=True, timeout=60)
    return json.loads(out.stdout.decode("utf-8"))


def main() -> int:
    from netmon import __version__
    if sys.platform != "win32":
        print("Este teste é só para Windows.")
        return 0
    if state():
        print("Já existe algo respondendo em %s; o teste precisa da porta livre." % DEFAULT_URL)
        return 1

    base = Path(tempfile.mkdtemp(prefix="netmon-bat-")) / "Área de Trabalho (cópia)"
    project = base / "network-monitor main"
    shutil.copytree(str(ROOT), str(project), ignore=shutil.ignore_patterns(".git", "data", "backups", "__pycache__"))
    launcher = project / "Iniciar Network Monitor.bat"
    print("Projeto copiado para:", project)

    # 1. Iniciador com argumento: roda na mesma janela e devolve o código do programa.
    result = bat(launcher, "--version")
    check(result.returncode == 0 and __version__ in result.stdout, "iniciador encontra o Python e roda o monitor")

    # 2. Iniciador fora da pasta do projeto (aberto de dentro do ZIP): explica o que fazer.
    lonely = base / "so o iniciador"
    lonely.mkdir()
    shutil.copy2(str(launcher), str(lonely / launcher.name))
    result = bat(lonely / launcher.name)
    check(result.returncode == 1 and "extraia o ZIP" in result.stdout, "iniciador sem o projeto pede para extrair o ZIP")

    # 3. Início automático: cria o atalho e já deixa o monitor rodando em segundo plano.
    result = bat(project / "scripts" / "instalar-inicio-automatico.bat")
    check(result.returncode == 0, "instalar-inicio-automatico.bat termina sem erro")
    check(STARTUP_LINK.is_file(), "atalho criado na pasta Inicializar")
    if STARTUP_LINK.is_file():
        info = shortcut_info(STARTUP_LINK)
        print("  atalho:", info)
        check(info["target"].lower().endswith("pythonw.exe"), "atalho abre o pythonw (sem janela)")
        check(info["args"] == "-m netmon --no-browser", "atalho não abre o navegador")
        check(Path(info["dir"]) == project, "atalho inicia na pasta do projeto")
    running = wait_for(state, 60)
    check(bool(running) and running["app"]["os"] == "windows", "monitor em segundo plano responde em %s" % DEFAULT_URL)
    if running:
        time.sleep(6)   # deixa gravar alguns ciclos antes da cópia de segurança

    # 4. Cópia de segurança com o monitor rodando.
    result = bat(project / "scripts" / "backup.bat")
    copies = sorted((project / "backups").glob("netmon-*.db")) if (project / "backups").is_dir() else []
    check(result.returncode == 0 and len(copies) == 1, "backup.bat grava uma cópia em backups\\")
    if copies:
        con = sqlite3.connect(str(copies[0]))
        integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
        samples = con.execute("SELECT COUNT(*) FROM ping_samples").fetchone()[0]
        con.close()
        check(integrity == "ok" and samples > 0, "cópia íntegra e com medições (%s, %d amostras)" % (integrity, samples))

    # 5. Remover o início automático: encerra o monitor e apaga o atalho.
    result = bat(project / "scripts" / "remover-inicio-automatico.bat")
    check(result.returncode == 0, "remover-inicio-automatico.bat termina sem erro")
    check(not STARTUP_LINK.exists(), "atalho removido")
    stopped = wait_for(lambda: state() is None, 20)
    check(bool(stopped), "monitor em segundo plano encerrado")
    log = project / "data" / "logs" / "netmon.log"

    def log_text() -> str:
        return log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""

    # O servidor HTTP para primeiro; o encerramento das coletas termina logo depois.
    wait_for(lambda: "Network Monitor encerrado." in log_text(), 20)
    text = log_text()
    check("Monitoramento encerrado." in text and "Network Monitor encerrado." in text,
          "o log registra o encerramento limpo")
    print("\n--- fim do log do monitor em segundo plano ---\n" + text[-2500:])

    if STARTUP_LINK.exists():
        STARTUP_LINK.unlink()
    if problems:
        print("\nPROBLEMAS:\n  - " + "\n  - ".join(problems))
        return 1
    print("\nTodos os arquivos .bat funcionaram, inclusive em pasta com espaços, parênteses e acentos.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

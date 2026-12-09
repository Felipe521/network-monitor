"""Montagem do aplicativo e ciclo de vida (iniciar, instância única, encerrar limpo)."""

import json
import logging
import os
import signal
import sys
import threading
import webbrowser
from pathlib import Path
from typing import Optional

from . import APP_NAME, __version__
from .bus import EventBus
from .config import Settings
from .devices.oui import OuiDatabase
from .devices.scanner import DeviceScanner
from .logging_setup import setup_logging
from .monitor.engine import Engine
from .paths import data_dir as default_data_dir
from .server import create_server
from .speedtest.runner import SpeedTestRunner
from .storage import Storage
from .system import osinfo
from .system.notify import notify

if osinfo.IS_WINDOWS:
    import msvcrt
else:
    import fcntl

log = logging.getLogger("netmon")

DEFAULT_PORT = 8765


class AlreadyRunning(Exception):
    def __init__(self, info: dict):
        super().__init__("já em execução")
        self.info = info


# No Windows a trava é de um byte além do conteúdo: assim outra instância ainda
# consegue ler o endereço gravado no começo do arquivo (o bloqueio lá é obrigatório).
_WIN_LOCK_OFFSET = 65536


def _lock(fh) -> None:
    """Trava exclusiva sem espera; ``OSError`` se outra instância já a tem."""
    if osinfo.IS_WINDOWS:
        fh.seek(_WIN_LOCK_OFFSET)
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(fh) -> None:
    if osinfo.IS_WINDOWS:
        fh.seek(_WIN_LOCK_OFFSET)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


class InstanceLock:
    """Garante uma única instância por pasta de dados (duas gravariam o mesmo banco em dobro)."""

    def __init__(self, path: Path):
        self.path = path
        self._fh = None

    def acquire(self) -> None:
        self._fh = open(str(self.path), "a+", encoding="utf-8")
        try:
            _lock(self._fh)
        except OSError:
            self._fh.seek(0)
            try:
                info = json.loads(self._fh.read() or "{}")
            except ValueError:
                info = {}
            self._fh.close()
            self._fh = None
            raise AlreadyRunning(info)

    def write(self, info: dict) -> None:
        if self._fh is not None:
            self._fh.seek(0)
            self._fh.truncate()
            self._fh.write(json.dumps(info))
            self._fh.flush()

    def release(self) -> None:
        if self._fh is not None:
            try:
                self._fh.seek(0)
                self._fh.truncate()
                _unlock(self._fh)
            except OSError:
                pass
            self._fh.close()
            self._fh = None


class App:
    def __init__(self, data_dir: Optional[Path] = None, port: int = DEFAULT_PORT,
                 open_browser: bool = True, verbose: bool = False):
        self.data_dir = Path(data_dir) if data_dir else default_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "logs").mkdir(exist_ok=True)
        self.port = port
        self.open_browser = open_browser
        self.verbose = verbose
        self.stopping = threading.Event()
        self.finished = threading.Event()      # limpeza do encerramento concluída
        self.notifier = notify
        self.url = ""
        self.log_file = self.data_dir / "logs" / "netmon.log"
        self.storage = None
        self.settings = None
        self.bus = None
        self.engine = None
        self.speedtest = None
        self.scanner = None
        self.oui = None
        self.server = None

    def request_stop(self) -> None:
        self.stopping.set()

    def build(self) -> None:
        """Cria os componentes (sem iniciar threads) — também usado pelos testes."""
        self.storage = Storage(str(self.data_dir / "netmon.db"))
        self.settings = Settings(self.storage)
        self.bus = EventBus()
        self.engine = Engine(self.settings, self.storage, self.bus, notifier=lambda *a: self.notifier(*a))
        self.speedtest = SpeedTestRunner(self.engine, self.settings, self.storage, self.bus)
        self.oui = OuiDatabase(self.data_dir)
        self.scanner = DeviceScanner(self.engine, self.storage, self.bus, self.oui)
        self.engine.speedtest = self.speedtest
        self.engine.scanner = self.scanner

    def run(self) -> int:
        self.log_file = setup_logging(self.data_dir / "logs", self.verbose)
        lock = InstanceLock(self.data_dir / "netmon.lock")
        try:
            lock.acquire()
        except AlreadyRunning as running:
            url = running.info.get("url")
            print("O %s já está em execução%s." % (APP_NAME, " em %s" % url if url else ""))
            if url and self.open_browser:
                webbrowser.open(url)
            return 0

        log.info("%s %s iniciando (Python %s, dados em %s).", APP_NAME, __version__,
                 sys.version.split()[0], self.data_dir)
        try:
            self.build()
            self.server = create_server(self, self.port)
        except Exception as exc:
            log.exception("Falha ao iniciar")
            print("\nNão foi possível iniciar: %s\nDetalhes em %s" % (exc, self.log_file), file=sys.stderr)
            lock.release()
            return 1
        actual_port = self.server.server_address[1]
        self.url = "http://127.0.0.1:%d" % actual_port
        lock.write({"pid": os.getpid(), "port": actual_port, "url": self.url})

        def on_signal(signum, _frame):
            log.info("Sinal %s recebido; encerrando.", signal.Signals(signum).name)
            self.stopping.set()

        for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGBREAK"):
            if hasattr(signal, name):
                signal.signal(getattr(signal, name), on_signal)
        if osinfo.IS_WINDOWS:
            # Fechar a janela do console não gera sinal: o Windows avisa e encerra o processo
            # logo depois. O aviso pede o encerramento e espera a limpeza terminar.
            from .system.winconsole import install_close_handler
            # A referência fica no objeto: o Windows pode chamar o aviso até o processo sair.
            self._console_handler = install_close_handler(self._on_console_close)

        server_thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.25},
                                         daemon=True, name="netmon-http")
        try:
            self.engine.start()
            server_thread.start()
            log.info("Interface disponível em %s", self.url)
            print("\n  %s está rodando.\n  Abra: %s\n  Para encerrar: Ctrl+C ou feche esta janela.\n"
                  % (APP_NAME, self.url), flush=True)
            if self.open_browser:
                try:
                    webbrowser.open(self.url)
                except Exception:
                    log.warning("Não foi possível abrir o navegador automaticamente.")
            while not self.stopping.wait(0.5):
                pass
        finally:
            self.stopping.set()
            log.info("Encerrando…")
            try:
                self.server.shutdown()
                self.server.server_close()
            except Exception:
                log.exception("Falha ao fechar o servidor HTTP")
            try:
                self.engine.stop()
            except Exception:
                log.exception("Falha ao parar o monitoramento")
            try:
                self.storage.close()
            except Exception:
                log.exception("Falha ao fechar o banco")
            lock.release()
            log.info("%s encerrado.", APP_NAME)
            self.finished.set()
            try:
                print("\n  Monitor encerrado: medições paradas e histórico gravado. "
                      "Você já pode fechar esta janela.\n", flush=True)
            except (OSError, ValueError):   # a janela do console já pode ter sido fechada
                pass
        return 0

    def _on_console_close(self, event_name: str) -> None:
        log.info("Janela do console fechada (%s); encerrando.", event_name)
        self.stopping.set()
        self.finished.wait(4.5)   # o Windows encerra o processo cerca de 5 s após o aviso

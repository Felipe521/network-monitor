"""Apoio comum aos testes: banco temporário, pinger de mentira e servidores locais.

Nenhum teste depende da internet. O que precisa de rede fala com servidores
criados aqui mesmo, em 127.0.0.1.
"""

import shutil
import tempfile
import unittest
from pathlib import Path

from netmon.bus import EventBus
from netmon.config import Settings
from netmon.storage import Storage


class TempDbCase(unittest.TestCase):
    """Cria um banco SQLite novo em pasta temporária para cada teste."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="netmon-teste-"))
        self.db_path = str(self.tmp / "netmon.db")
        self.storage = Storage(self.db_path)
        self.settings = Settings(self.storage)
        self.bus = EventBus()

    def tearDown(self):
        self.storage.close()
        shutil.rmtree(str(self.tmp), ignore_errors=True)

    def reopen(self):
        self.storage.close()
        self.storage = Storage(self.db_path)
        self.settings = Settings(self.storage)
        return self.storage


class FakePinger:
    """Responde conforme uma tabela {ip: rtt_ms ou None}; registra as chamadas."""

    native = True

    def __init__(self, table=None):
        self.table = dict(table or {})
        self.calls = []
        self.closed = False

    def ping_many(self, hosts, timeout=1.0, pace=0.0):
        self.calls.append(list(hosts))
        return {h: self.table.get(h) for h in hosts}

    def ping(self, host, timeout=1.0):
        return self.table.get(host)

    def close(self):
        self.closed = True


def insert_ping(storage, rows):
    """Insere amostras em lote: ``rows`` = [(ts, alvo, rtt, flag)]."""
    storage.executemany("INSERT INTO ping_samples (ts, target, rtt, flag) VALUES (?, ?, ?, ?)", rows)

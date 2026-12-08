"""Identificação de fabricante pelo prefixo do endereço MAC (base pública da IEEE).

A base não vem embutida: ela é baixada do site da IEEE apenas quando o usuário
pede, pela tela de Dispositivos. Sem a base, o fabricante aparece como
"não identificado" — nunca como um palpite.
"""

import csv
import io
import logging
import os
import ssl
import threading
import time
import urllib.request
from pathlib import Path
from typing import Dict, Optional

from .. import USER_AGENT

log = logging.getLogger(__name__)

IEEE_URL = "https://standards-oui.ieee.org/oui/oui.csv"
MAX_BYTES = 20_000_000
MIN_ENTRIES = 10_000


def normalize_mac(mac: Optional[str]) -> Optional[str]:
    """Normaliza para ``aa:bb:cc:dd:ee:ff`` (o ``arp`` do macOS omite zeros à esquerda)."""
    if not mac:
        return None
    parts = mac.strip().lower().replace("-", ":").split(":")
    if len(parts) != 6:
        return None
    try:
        return ":".join("%02x" % int(p, 16) for p in parts)
    except ValueError:
        return None


def is_private_mac(mac: Optional[str]) -> bool:
    """Endereço administrado localmente (bit 1 do primeiro octeto).

    É o caso dos MACs aleatórios que iPhone, Android, Windows e macOS usam por
    padrão em Wi-Fi: não pertencem a nenhum fabricante.
    """
    mac = normalize_mac(mac)
    if not mac:
        return False
    return bool(int(mac[:2], 16) & 0x02)


def parse_ieee_csv(text: str) -> Dict[str, str]:
    """Lê o ``oui.csv`` da IEEE → {"AABBCC": "Fabricante"}."""
    table: Dict[str, str] = {}
    reader = csv.reader(io.StringIO(text))
    for row in reader:
        if len(row) < 3:
            continue
        prefix = row[1].strip().upper()
        name = row[2].strip()
        if len(prefix) == 6 and all(c in "0123456789ABCDEF" for c in prefix) and name:
            table[prefix] = name
    return table


class OuiDatabase:
    def __init__(self, data_dir: Path):
        self._path = Path(data_dir) / "oui.tsv"
        self._table: Optional[Dict[str, str]] = None
        self._lock = threading.Lock()

    def _load(self) -> Dict[str, str]:
        with self._lock:
            if self._table is None:
                table: Dict[str, str] = {}
                try:
                    with open(str(self._path), "r", encoding="utf-8") as fh:
                        for line in fh:
                            prefix, _, name = line.rstrip("\n").partition("\t")
                            if len(prefix) == 6 and name:
                                table[prefix] = name
                except OSError:
                    pass
                self._table = table
            return self._table

    def status(self) -> dict:
        table = self._load()
        updated = None
        try:
            updated = int(os.path.getmtime(str(self._path)) * 1000)
        except OSError:
            pass
        return {"installed": bool(table), "entries": len(table), "updated_ts": updated if table else None,
                "source": IEEE_URL}

    def lookup(self, mac: Optional[str]) -> Optional[str]:
        mac = normalize_mac(mac)
        if not mac or is_private_mac(mac):
            return None
        return self._load().get(mac.replace(":", "")[:6].upper())

    def install_from_text(self, text: str) -> int:
        table = parse_ieee_csv(text)
        if len(table) < MIN_ENTRIES:
            raise ValueError("A base recebida parece incompleta (%d registros)." % len(table))
        tmp = self._path.with_suffix(".tmp")
        with open(str(tmp), "w", encoding="utf-8") as fh:
            for prefix in sorted(table):
                fh.write("%s\t%s\n" % (prefix, table[prefix].replace("\t", " ")))
        os.replace(str(tmp), str(self._path))
        with self._lock:
            self._table = table
        return len(table)

    def download(self, timeout: float = 45.0) -> int:
        """Baixa a base da IEEE (~4 MB) e instala. Levanta exceção com mensagem clara se falhar."""
        request = urllib.request.Request(IEEE_URL, headers={"User-Agent": USER_AGENT})
        started = time.monotonic()
        with urllib.request.urlopen(request, timeout=timeout, context=ssl.create_default_context()) as resp:
            if resp.status != 200:
                raise ValueError("A IEEE respondeu HTTP %d." % resp.status)
            data = resp.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError("Arquivo maior que o esperado; download recusado.")
        count = self.install_from_text(data.decode("utf-8", "replace"))
        log.info("Base de fabricantes instalada: %d registros (%.1f MB em %.1f s).",
                 count, len(data) / 1e6, time.monotonic() - started)
        return count

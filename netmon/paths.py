"""Localização de pastas do projeto e dos dados locais."""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"


def data_dir() -> Path:
    """Pasta de dados (banco, logs, base de fabricantes).

    Por padrão fica em ``data/`` dentro do projeto, para que tudo viaje junto
    com a pasta. Pode ser trocada com a variável ``NETMON_DATA_DIR``.
    """
    custom = os.environ.get("NETMON_DATA_DIR")
    d = Path(custom).expanduser() if custom else ROOT / "data"
    d.mkdir(parents=True, exist_ok=True)
    (d / "logs").mkdir(exist_ok=True)
    return d

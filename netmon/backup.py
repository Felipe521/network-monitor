"""Cópia de segurança do banco, sem fechar o monitor: ``python -m netmon.backup [pasta]``.

Usa a API de backup do SQLite, que gera uma cópia íntegra mesmo com o monitor
gravando. Funciona igual no macOS e no Windows.
"""

import sqlite3
import sys
import time
from pathlib import Path
from typing import Optional

from .paths import ROOT


def backup(db_path: Path, dest_dir: Path) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    out = dest_dir / ("netmon-%s.db" % time.strftime("%Y%m%d-%H%M%S"))
    source = sqlite3.connect(str(db_path))
    try:
        target = sqlite3.connect(str(out))
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()
    return out


def main(argv: Optional[list] = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    db = ROOT / "data" / "netmon.db"
    dest = Path(args[0]).expanduser() if args else ROOT / "backups"
    if not db.is_file():
        print("Ainda não existe banco de dados em %s (o monitor já foi aberto alguma vez?)." % db, file=sys.stderr)
        return 1
    print("Cópia gravada em: %s" % backup(db, dest))
    return 0


if __name__ == "__main__":
    sys.exit(main())

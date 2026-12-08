#!/bin/bash
# Copia o banco de dados do monitor para um arquivo com data, sem precisar fechar o aplicativo.
# Uso: scripts/backup.sh [pasta de destino]   (padrão: pasta "backups" dentro do projeto)
set -eu

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DB="$ROOT/data/netmon.db"
DEST="${1:-$ROOT/backups}"

if [ ! -f "$DB" ]; then
  echo "Ainda não existe banco de dados em $DB (o monitor já foi aberto alguma vez?)." >&2
  exit 1
fi
mkdir -p "$DEST"
OUT="$DEST/netmon-$(date +%Y%m%d-%H%M%S).db"
# O ".backup" do SQLite produz uma cópia íntegra mesmo com o monitor gravando.
/usr/bin/sqlite3 "$DB" ".backup '$OUT'"
echo "Cópia gravada em: $OUT"

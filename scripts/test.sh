#!/bin/bash
# Roda todos os testes automatizados do Network Monitor.
# Não precisa de internet: o que depende de rede usa servidores locais em 127.0.0.1.
set -u
cd "$(dirname "$0")/.." || exit 1

PYTHON="${PYTHON:-python3}"
status=0

echo "== Backend (Python) =="
"$PYTHON" -m unittest discover -s tests -t . "$@" || status=1

if command -v node >/dev/null 2>&1; then
  echo
  echo "== Interface (JavaScript) =="
  node --test tests/js/ || status=1
  for file in web/js/*.js web/js/pages/*.js; do
    node --input-type=module --check < "$file" || { echo "Erro de sintaxe em $file"; status=1; }
  done
else
  echo
  echo "Node.js não encontrado: testes de formatação da interface pulados (opcionais)."
fi

echo
if [ "$status" -eq 0 ]; then echo "Todos os testes passaram."; else echo "Há testes com falha."; fi
exit "$status"

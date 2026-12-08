#!/bin/bash
# Network Monitor — dê dois cliques neste arquivo no Finder para abrir o monitor.
#
# O que este arquivo faz: procura um Python 3.9 ou mais novo, inicia o monitor
# (que cria o banco de dados local na primeira vez) e abre a interface no navegador.
# Não instala nada e não pede senha. Para encerrar: Ctrl+C ou feche esta janela.

cd "$(dirname "$0")" || exit 1
printf '\033]0;Network Monitor\007'

is_good_python() {
  [ -x "$1" ] && "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1
}

PYTHON=""
CANDIDATES=()
[ -n "${NETMON_PYTHON:-}" ] && CANDIDATES+=("$NETMON_PYTHON")
# O /usr/bin/python3 só é um Python de verdade quando as Ferramentas de Linha de Comando
# da Apple estão instaladas; sem elas, chamá-lo apenas abriria um aviso do sistema.
if /usr/bin/xcode-select -p >/dev/null 2>&1; then
  CANDIDATES+=("/usr/bin/python3")
fi
CANDIDATES+=("/opt/homebrew/bin/python3" "/usr/local/bin/python3"
             "/Library/Frameworks/Python.framework/Versions/Current/bin/python3")
for candidate in "${CANDIDATES[@]}"; do
  if is_good_python "$candidate"; then PYTHON="$candidate"; break; fi
done

if [ -z "$PYTHON" ]; then
  echo "O Network Monitor precisa do Python 3.9 ou mais novo, e ele não foi encontrado neste Mac."
  echo
  echo "A forma mais simples é instalar as Ferramentas de Linha de Comando da Apple (gratuitas):"
  echo "    xcode-select --install"
  echo
  read -r -p "Pressione Enter para abrir o instalador da Apple agora, ou feche esta janela para cancelar. " _
  /usr/bin/xcode-select --install
  echo
  echo "Quando a instalação terminar, abra este arquivo de novo."
  exit 1
fi

echo "Network Monitor — iniciando com $("$PYTHON" --version 2>&1)"
# "exec" troca este shell pelo próprio monitor. Assim Ctrl+C, fechar a janela ou encerrar o
# processo atingem o monitor diretamente, e ele para as medições e fecha o banco antes de sair.
exec "$PYTHON" -m netmon "$@"

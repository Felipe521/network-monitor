#!/bin/bash
# Desfaz o início automático: para o monitor em segundo plano e apaga o agente de inicialização.
# O histórico (pasta data/) não é tocado.
set -u

LABEL="local.networkmonitor"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

launchctl bootout "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || true
if [ -f "$PLIST" ]; then
  rm "$PLIST"
  echo "Início automático removido. O monitor em segundo plano foi encerrado."
else
  echo "O início automático não estava instalado."
fi

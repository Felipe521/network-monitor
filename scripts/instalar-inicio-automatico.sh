#!/bin/bash
# Faz o Network Monitor iniciar sozinho quando você entra na sua conta do Mac.
#
# Cria um "agente de inicialização" do macOS só para o seu usuário (não pede senha):
#   ~/Library/LaunchAgents/local.networkmonitor.plist
# O monitor passa a rodar em segundo plano, sem abrir o navegador. Para ver a
# interface, acesse http://127.0.0.1:8765. Para desfazer: scripts/remover-inicio-automatico.sh
set -eu

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LABEL="local.networkmonitor"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

PYTHON=""
SYSTEM_PYTHON=""
if /usr/bin/xcode-select -p >/dev/null 2>&1; then SYSTEM_PYTHON="/usr/bin/python3"; fi
for candidate in "${NETMON_PYTHON:-}" "$SYSTEM_PYTHON" /opt/homebrew/bin/python3 /usr/local/bin/python3; do
  if [ -n "$candidate" ] && [ -x "$candidate" ] && \
     "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; then
    PYTHON="$candidate"; break
  fi
done
if [ -z "$PYTHON" ]; then
  echo "Python 3.9 ou mais novo não encontrado. Abra antes o “Iniciar Network Monitor.command”." >&2
  exit 1
fi

case "$ROOT" in
  "$HOME/Documents"*|"$HOME/Desktop"*|"$HOME/Downloads"*)
    echo "Atenção: a pasta do monitor está em Documentos, Mesa ou Downloads."
    echo "O macOS costuma bloquear programas em segundo plano nessas pastas."
    echo "Se o monitor não iniciar sozinho, mova a pasta (por exemplo, para ~/Aplicativos) e rode este script de novo."
    echo ;;
esac

xml_escape() { printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'; }

mkdir -p "$HOME/Library/LaunchAgents" "$ROOT/data/logs"
cat > "$PLIST" <<PLIST_EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$(xml_escape "$PYTHON")</string>
    <string>-m</string>
    <string>netmon</string>
    <string>--no-browser</string>
  </array>
  <key>WorkingDirectory</key><string>$(xml_escape "$ROOT")</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>$(xml_escape "$ROOT/data/logs/inicio-automatico.log")</string>
  <key>StandardErrorPath</key><string>$(xml_escape "$ROOT/data/logs/inicio-automatico.log")</string>
</dict>
</plist>
PLIST_EOF

/usr/bin/plutil -lint "$PLIST" >/dev/null
launchctl bootout "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"

echo "Pronto: o Network Monitor inicia sozinho a cada login e já está rodando."
echo "Interface: http://127.0.0.1:8765"
echo "Para desfazer: scripts/remover-inicio-automatico.sh"

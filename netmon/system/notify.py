"""Notificações nativas do macOS via ``osascript``.

Título e mensagem seguem como argumentos do script (``argv``), nunca
concatenados no código AppleScript — assim nenhum texto vindo da rede pode ser
interpretado como comando.
"""

import logging
import subprocess

log = logging.getLogger(__name__)

_SCRIPT = (
    "on run argv\n"
    "  if (item 3 of argv) is \"1\" then\n"
    "    display notification (item 2 of argv) with title (item 1 of argv) sound name \"Submarine\"\n"
    "  else\n"
    "    display notification (item 2 of argv) with title (item 1 of argv)\n"
    "  end if\n"
    "end run"
)


def notify(title: str, message: str, sound: bool = False) -> bool:
    try:
        proc = subprocess.run(
            ["/usr/bin/osascript", "-e", _SCRIPT, title[:120], message[:300], "1" if sound else "0"],
            capture_output=True, text=True, timeout=8)
        if proc.returncode != 0:
            log.warning("Notificação do macOS falhou: %s", proc.stderr.strip())
            return False
        return True
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("Notificação do macOS indisponível: %s", exc)
        return False

"""Notificações nativas: ``osascript`` no macOS, notificação do sistema no Windows.

Título e mensagem nunca são concatenados ao código executado: no macOS seguem
como argumentos do script (``argv``); no Windows, como variáveis de ambiente
lidas pelo PowerShell. Assim nenhum texto vindo da rede pode ser interpretado
como comando.
"""

import base64
import logging
import os
import subprocess

from .cmd import CREATION_FLAGS, system32
from .osinfo import IS_WINDOWS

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

# Notificação do Windows 10/11 em nome do Windows PowerShell (aplicativo já registrado no sistema;
# um nome próprio exigiria instalar um atalho com identificador no menu Iniciar).
_PS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
$type = [Windows.UI.Notifications.ToastTemplateType]::ToastText02
$xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent($type)
$texts = $xml.GetElementsByTagName('text')
[void]$texts.Item(0).AppendChild($xml.CreateTextNode($env:NETMON_TITLE))
[void]$texts.Item(1).AppendChild($xml.CreateTextNode($env:NETMON_MESSAGE))
if ($env:NETMON_SOUND -ne '1') {
  $audio = $xml.CreateElement('audio')
  $audio.SetAttribute('silent', 'true')
  [void]$xml.SelectSingleNode('/toast').AppendChild($audio)
}
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
$toast = New-Object Windows.UI.Notifications.ToastNotification $xml
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show($toast)
"""


def windows_command() -> list:
    encoded = base64.b64encode(_PS_SCRIPT.encode("utf-16-le")).decode("ascii")
    return [system32(r"WindowsPowerShell\v1.0\powershell.exe"), "-NoProfile", "-NonInteractive",
            "-EncodedCommand", encoded]


def _notify_windows(title: str, message: str, sound: bool) -> bool:
    env = dict(os.environ, NETMON_TITLE=title[:120], NETMON_MESSAGE=message[:300], NETMON_SOUND="1" if sound else "0")
    try:
        proc = subprocess.run(windows_command(), capture_output=True, text=True, timeout=20, env=env,
                              errors="replace", creationflags=CREATION_FLAGS)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("Notificação do Windows indisponível: %s", exc)
        return False
    if proc.returncode != 0:
        log.warning("Notificação do Windows falhou: %s", (proc.stderr or proc.stdout).strip()[:300])
        return False
    return True


def notify(title: str, message: str, sound: bool = False) -> bool:
    if IS_WINDOWS:
        return _notify_windows(title, message, sound)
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

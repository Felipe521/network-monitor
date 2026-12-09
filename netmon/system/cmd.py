"""Execução segura de comandos do sistema (sempre lista de argumentos, nunca shell)."""

import logging
import os
import subprocess
from typing import List, Optional

from .osinfo import IS_WINDOWS

log = logging.getLogger(__name__)

# No Windows, sem esta opção cada comando abriria (e fecharia) uma janela de console
# quando o monitor roda em segundo plano, sem console próprio.
CREATION_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WINDOWS else 0


def system32(exe: str) -> str:
    """Caminho completo de um programa do Windows (evita pegar outro de mesmo nome no PATH)."""
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    return os.path.join(root, "System32", exe)


def run(args: List[str], timeout: float = 5.0) -> Optional[str]:
    """Roda o comando e devolve a saída padrão, ou None se falhar ou demorar."""
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout, errors="replace",
                              creationflags=CREATION_FLAGS)
    except subprocess.TimeoutExpired:
        log.debug("Comando demorou mais que %.0fs: %s", timeout, args[0])
        return None
    except OSError as exc:
        log.debug("Comando indisponível (%s): %s", args[0], exc)
        return None
    if proc.returncode != 0 and not proc.stdout:
        return None
    return proc.stdout

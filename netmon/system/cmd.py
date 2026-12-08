"""Execução segura de comandos do macOS (sempre lista de argumentos, nunca shell)."""

import logging
import subprocess
from typing import List, Optional

log = logging.getLogger(__name__)


def run(args: List[str], timeout: float = 5.0) -> Optional[str]:
    """Roda o comando e devolve a saída padrão, ou None se falhar ou demorar."""
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout, errors="replace")
    except subprocess.TimeoutExpired:
        log.debug("Comando demorou mais que %.0fs: %s", timeout, args[0])
        return None
    except OSError as exc:
        log.debug("Comando indisponível (%s): %s", args[0], exc)
        return None
    if proc.returncode != 0 and not proc.stdout:
        return None
    return proc.stdout

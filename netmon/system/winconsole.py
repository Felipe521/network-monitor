"""Windows: encerramento limpo quando a janela do console é fechada.

Ctrl+C chega ao Python como ``SIGINT``, mas fechar a janela (ou sair da conta,
ou desligar o computador) não: o Windows chama as rotinas registradas com
``SetConsoleCtrlHandler`` e encerra o processo cerca de 5 s depois. A rotina
daqui pede o encerramento do monitor e espera a limpeza terminar dentro desse
prazo — fechar a queda em andamento, consolidar o histórico e fechar o banco.
"""

import ctypes
import logging
from ctypes import wintypes
from typing import Callable, Optional

log = logging.getLogger(__name__)

CTRL_CLOSE_EVENT = 2
CTRL_LOGOFF_EVENT = 5
CTRL_SHUTDOWN_EVENT = 6
EVENT_NAMES = {CTRL_CLOSE_EVENT: "janela fechada", CTRL_LOGOFF_EVENT: "saída da conta",
               CTRL_SHUTDOWN_EVENT: "desligamento"}


def make_handler(on_close: Callable[[str], None]) -> Callable[[int], bool]:
    """Rotina que trata só os eventos de fechamento; Ctrl+C segue para o Python."""
    def handler(event: int) -> bool:
        name = EVENT_NAMES.get(event)
        if name is None:
            return False
        try:
            on_close(name)
        except Exception:   # nunca deixa uma exceção escapar para o Windows
            log.exception("Falha ao encerrar após o fechamento do console")
        return True
    return handler


def install_close_handler(on_close: Callable[[str], None]) -> Optional[object]:
    """Registra a rotina. Devolve o objeto que precisa continuar referenciado."""
    handler_routine = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)   # só existe no Windows
    callback = handler_routine(make_handler(on_close))
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.SetConsoleCtrlHandler.argtypes = [handler_routine, wintypes.BOOL]
    kernel32.SetConsoleCtrlHandler.restype = wintypes.BOOL
    if not kernel32.SetConsoleCtrlHandler(callback, True):
        log.warning("Não foi possível tratar o fechamento do console (erro %d).", ctypes.get_last_error())
        return None
    return callback

"""Tráfego da interface: contadores de bytes do sistema.

No macOS vêm do ``netstat -ib``; no Windows, da API ``GetIfEntry2`` (contadores
de 64 bits). Mede o que passa pela interface deste computador — não o consumo
da casa toda, que só o roteador conhece.
"""

from typing import Optional, Tuple

from .cmd import run
from .osinfo import IS_WINDOWS


def parse_netstat(text: Optional[str], iface: str) -> Optional[Tuple[int, int]]:
    """Devolve (bytes recebidos, bytes enviados) da linha ``<Link#N>`` da interface."""
    for line in (text or "").splitlines():
        fields = line.split()
        if len(fields) < 10 or fields[0] != iface or not fields[2].startswith("<Link#"):
            continue
        # Com endereço MAC: Name Mtu Network Address Ipkts Ierrs Ibytes Opkts Oerrs Obytes Coll
        # Sem endereço:     Name Mtu Network Ipkts Ierrs Ibytes Opkts Oerrs Obytes Coll
        offset = 4 if len(fields) >= 11 else 3
        try:
            return int(fields[offset + 2]), int(fields[offset + 5])
        except (ValueError, IndexError):
            return None
    return None


def read_counters(iface: str) -> Optional[Tuple[int, int]]:
    if IS_WINDOWS:
        from . import win_net
        return win_net.read_counters(iface)
    return parse_netstat(run(["/usr/sbin/netstat", "-ibn", "-I", iface], timeout=3), iface)


def delta(previous: int, current: int) -> Optional[int]:
    """Diferença entre leituras, tolerando reinício do contador."""
    if current >= previous:
        return current - previous
    if previous < 2 ** 32:  # contador de 32 bits deu a volta
        return current + 2 ** 32 - previous
    return None

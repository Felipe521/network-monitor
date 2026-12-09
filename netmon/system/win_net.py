"""Rede local no Windows: rota, adaptador, IP, DNS e contadores de tráfego.

Tudo vem da biblioteca ``iphlpapi`` do próprio Windows (``GetBestRoute``,
``GetAdaptersAddresses`` e ``GetIfEntry2``), e não da saída do ``ipconfig`` ou
do ``route`` — essas mudam com o idioma do sistema. As estruturas abaixo seguem
os cabeçalhos do Windows SDK (``iptypes.h``, ``ipmib.h``, ``netioapi.h``).

As funções ``adapter_summary`` e ``build_info`` são puras (testáveis em
qualquer sistema); só ``read_adapters``, ``best_route`` e ``read_counters``
chamam o Windows.
"""

import ctypes
import ipaddress
import logging
import socket
from ctypes import wintypes
from typing import List, Optional, Tuple

log = logging.getLogger(__name__)

AF_UNSPEC, AF_INET, AF_INET6 = 0, 2, 23
GAA_FLAG_SKIP_ANYCAST = 0x0002
GAA_FLAG_SKIP_MULTICAST = 0x0004
GAA_FLAG_SKIP_FRIENDLY_NAME = 0x0020
GAA_FLAG_INCLUDE_GATEWAYS = 0x0080
ERROR_BUFFER_OVERFLOW = 111
NO_ERROR = 0

IF_TYPE_ETHERNET = 6
IF_TYPE_PPP = 23
IF_TYPE_SOFTWARE_LOOPBACK = 24
IF_TYPE_PROP_VIRTUAL = 53
IF_TYPE_IEEE80211 = 71
IF_TYPE_TUNNEL = 131
IF_TYPE_WWANPP = 243
IF_TYPE_WWANPP2 = 244
IF_OPER_STATUS_UP = 1


# ------------------------------------------------------------- estruturas
class SOCKADDR(ctypes.Structure):
    _fields_ = [("sa_family", wintypes.USHORT), ("sa_data", ctypes.c_char * 14)]


class SOCKADDR_IN(ctypes.Structure):
    _fields_ = [("sin_family", wintypes.USHORT), ("sin_port", wintypes.USHORT),
                ("sin_addr", ctypes.c_ubyte * 4), ("sin_zero", ctypes.c_char * 8)]


class SOCKADDR_IN6(ctypes.Structure):
    _fields_ = [("sin6_family", wintypes.USHORT), ("sin6_port", wintypes.USHORT),
                ("sin6_flowinfo", wintypes.ULONG), ("sin6_addr", ctypes.c_ubyte * 16),
                ("sin6_scope_id", wintypes.ULONG)]


class SOCKET_ADDRESS(ctypes.Structure):
    _fields_ = [("lpSockaddr", ctypes.POINTER(SOCKADDR)), ("iSockaddrLength", ctypes.c_int)]


class _LengthFlags(ctypes.Structure):
    _fields_ = [("Length", wintypes.ULONG), ("Flags", wintypes.DWORD)]


class _Header(ctypes.Union):
    _fields_ = [("Alignment", ctypes.c_ulonglong), ("s", _LengthFlags)]


class IP_ADAPTER_UNICAST_ADDRESS(ctypes.Structure):
    pass


IP_ADAPTER_UNICAST_ADDRESS._fields_ = [
    ("Header", _Header), ("Next", ctypes.POINTER(IP_ADAPTER_UNICAST_ADDRESS)), ("Address", SOCKET_ADDRESS),
    ("PrefixOrigin", ctypes.c_int), ("SuffixOrigin", ctypes.c_int), ("DadState", ctypes.c_int),
    ("ValidLifetime", wintypes.ULONG), ("PreferredLifetime", wintypes.ULONG), ("LeaseLifetime", wintypes.ULONG),
    ("OnLinkPrefixLength", ctypes.c_ubyte),
]


class IP_ADAPTER_ADDRESS_ENTRY(ctypes.Structure):
    """Forma comum das listas de DNS, gateways, anycast e multicast."""


IP_ADAPTER_ADDRESS_ENTRY._fields_ = [
    ("Header", _Header), ("Next", ctypes.POINTER(IP_ADAPTER_ADDRESS_ENTRY)), ("Address", SOCKET_ADDRESS),
]


class IP_ADAPTER_ADDRESSES(ctypes.Structure):
    pass


# Só os campos até ``Ipv4Metric``: a estrutura é preenchida pelo Windows e lida por ponteiro,
# então os campos seguintes não precisam ser declarados.
IP_ADAPTER_ADDRESSES._fields_ = [
    ("Header", _Header),
    ("Next", ctypes.POINTER(IP_ADAPTER_ADDRESSES)),
    ("AdapterName", ctypes.c_char_p),
    ("FirstUnicastAddress", ctypes.POINTER(IP_ADAPTER_UNICAST_ADDRESS)),
    ("FirstAnycastAddress", ctypes.POINTER(IP_ADAPTER_ADDRESS_ENTRY)),
    ("FirstMulticastAddress", ctypes.POINTER(IP_ADAPTER_ADDRESS_ENTRY)),
    ("FirstDnsServerAddress", ctypes.POINTER(IP_ADAPTER_ADDRESS_ENTRY)),
    ("DnsSuffix", ctypes.c_wchar_p),
    ("Description", ctypes.c_wchar_p),
    ("FriendlyName", ctypes.c_wchar_p),
    ("PhysicalAddress", ctypes.c_ubyte * 8),
    ("PhysicalAddressLength", wintypes.ULONG),
    ("Flags", wintypes.ULONG),
    ("Mtu", wintypes.ULONG),
    ("IfType", wintypes.ULONG),
    ("OperStatus", ctypes.c_int),
    ("Ipv6IfIndex", wintypes.ULONG),
    ("ZoneIndices", wintypes.ULONG * 16),
    ("FirstPrefix", ctypes.c_void_p),
    ("TransmitLinkSpeed", ctypes.c_ulonglong),
    ("ReceiveLinkSpeed", ctypes.c_ulonglong),
    ("FirstWinsServerAddress", ctypes.POINTER(IP_ADAPTER_ADDRESS_ENTRY)),
    ("FirstGatewayAddress", ctypes.POINTER(IP_ADAPTER_ADDRESS_ENTRY)),
    ("Ipv4Metric", wintypes.ULONG),
]


class MIB_IPFORWARDROW(ctypes.Structure):
    _fields_ = [(name, wintypes.DWORD) for name in (
        "dwForwardDest", "dwForwardMask", "dwForwardPolicy", "dwForwardNextHop", "dwForwardIfIndex",
        "dwForwardType", "dwForwardProto", "dwForwardAge", "dwForwardNextHopAS", "dwForwardMetric1",
        "dwForwardMetric2", "dwForwardMetric3", "dwForwardMetric4", "dwForwardMetric5")]


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8)]


class MIB_IF_ROW2(ctypes.Structure):
    _fields_ = [
        ("InterfaceLuid", ctypes.c_ulonglong), ("InterfaceIndex", wintypes.ULONG), ("InterfaceGuid", GUID),
        ("Alias", ctypes.c_wchar * 257), ("Description", ctypes.c_wchar * 257),
        ("PhysicalAddressLength", wintypes.ULONG), ("PhysicalAddress", ctypes.c_ubyte * 32),
        ("PermanentPhysicalAddress", ctypes.c_ubyte * 32), ("Mtu", wintypes.ULONG), ("Type", wintypes.ULONG),
        ("TunnelType", ctypes.c_int), ("MediaType", ctypes.c_int), ("PhysicalMediumType", ctypes.c_int),
        ("AccessType", ctypes.c_int), ("DirectionType", ctypes.c_int), ("InterfaceAndOperStatusFlags", ctypes.c_ubyte),
        ("OperStatus", ctypes.c_int), ("AdminStatus", ctypes.c_int), ("MediaConnectState", ctypes.c_int),
        ("NetworkGuid", GUID), ("ConnectionType", ctypes.c_int),
        ("TransmitLinkSpeed", ctypes.c_ulonglong), ("ReceiveLinkSpeed", ctypes.c_ulonglong),
        ("InOctets", ctypes.c_ulonglong), ("InUcastPkts", ctypes.c_ulonglong), ("InNUcastPkts", ctypes.c_ulonglong),
        ("InDiscards", ctypes.c_ulonglong), ("InErrors", ctypes.c_ulonglong), ("InUnknownProtos", ctypes.c_ulonglong),
        ("InUcastOctets", ctypes.c_ulonglong), ("InMulticastOctets", ctypes.c_ulonglong),
        ("InBroadcastOctets", ctypes.c_ulonglong), ("OutOctets", ctypes.c_ulonglong),
        ("OutUcastPkts", ctypes.c_ulonglong), ("OutNUcastPkts", ctypes.c_ulonglong),
        ("OutDiscards", ctypes.c_ulonglong), ("OutErrors", ctypes.c_ulonglong),
        ("OutUcastOctets", ctypes.c_ulonglong), ("OutMulticastOctets", ctypes.c_ulonglong),
        ("OutBroadcastOctets", ctypes.c_ulonglong), ("OutQLen", ctypes.c_ulonglong),
    ]


# --------------------------------------------------------- funções puras
def sockaddr_to_ip(sa: SOCKET_ADDRESS) -> Optional[str]:
    """``SOCKET_ADDRESS`` → texto do IPv4/IPv6 (sem o índice de zona)."""
    if not sa.lpSockaddr:
        return None
    family = sa.lpSockaddr.contents.sa_family
    if family == AF_INET:
        raw = ctypes.cast(sa.lpSockaddr, ctypes.POINTER(SOCKADDR_IN)).contents
        return socket.inet_ntop(socket.AF_INET, bytes(raw.sin_addr))
    if family == AF_INET6:
        raw6 = ctypes.cast(sa.lpSockaddr, ctypes.POINTER(SOCKADDR_IN6)).contents
        return str(ipaddress.IPv6Address(bytes(raw6.sin6_addr)))
    return None


def iface_kind(if_type: int, description: str) -> str:
    """Classifica o adaptador: wifi, ethernet, vpn, tethering ou other."""
    desc = (description or "").lower()
    if if_type == IF_TYPE_IEEE80211:
        return "wifi"
    if if_type in (IF_TYPE_PPP, IF_TYPE_TUNNEL, IF_TYPE_PROP_VIRTUAL) or any(
            word in desc for word in ("vpn", "wireguard", "tap-windows", "tap adapter", "openvpn", "tunnel",
                                      "fortinet", "cisco anyconnect", "zerotier", "tailscale")):
        return "vpn"
    if any(word in desc for word in ("remote ndis", "rndis", "iphone", "apple mobile device",
                                     "personal area network", "bluetooth")):
        return "tethering"
    if if_type == IF_TYPE_ETHERNET:
        return "ethernet"
    return "other"


KIND_LABEL = {"wifi": "Wi-Fi", "ethernet": "Ethernet", "vpn": "VPN",
              "tethering": "Compartilhamento (celular)", "other": "Outra"}


def prefix_to_mask(prefix: Optional[int]) -> Optional[str]:
    if prefix is None or not 0 <= prefix <= 32:
        return None
    return str(ipaddress.IPv4Network("0.0.0.0/%d" % prefix).netmask)


def choose_ipv4(addresses: List[Tuple[str, int]], gateway: Optional[str]) -> Tuple[Optional[str], Optional[int]]:
    """IPv4 do adaptador na mesma sub-rede do roteador (ou o primeiro, se nenhum casar)."""
    usable = [(ip, p) for ip, p in addresses if not ip.startswith("169.254.")] or addresses
    if gateway:
        for ip, prefix in usable:
            try:
                if ipaddress.IPv4Address(gateway) in ipaddress.IPv4Network("%s/%d" % (ip, prefix), strict=False):
                    return ip, prefix
            except ValueError:
                continue
    return usable[0] if usable else (None, None)


def build_info(adapter: Optional[dict], gateway: Optional[str]) -> dict:
    """Retrato no mesmo formato do macOS (``netinfo.collect``) a partir do adaptador da rota padrão."""
    info = {
        "interface": None, "gateway": gateway, "kind": None, "kind_label": None, "port_name": None,
        "local_ip": None, "netmask": None, "prefix": None, "mac": None, "ipv6": [], "mtu": None,
        "link_active": None, "dns": [], "hostname": None, "if_index": None, "adapter_guid": None,
        "link_speed_mbps": None,
    }
    if not adapter:
        return info
    ip, prefix = choose_ipv4(adapter["ipv4"], gateway)
    kind = iface_kind(adapter["if_type"], adapter["description"])
    speed = adapter.get("speed_bps")
    info.update({
        "interface": adapter["name"], "kind": kind, "kind_label": KIND_LABEL[kind],
        "port_name": adapter["description"], "local_ip": ip, "prefix": prefix, "netmask": prefix_to_mask(prefix),
        "mac": adapter["mac"], "ipv6": adapter["ipv6"], "mtu": adapter["mtu"],
        "link_active": adapter["oper_up"], "dns": adapter["dns"], "if_index": adapter["index"],
        "adapter_guid": adapter["guid"],
        "link_speed_mbps": round(speed / 1e6) if speed and speed < 2 ** 63 else None,
    })
    return info


# ---------------------------------------------------- chamadas ao Windows
def _iphlpapi():
    return ctypes.WinDLL("iphlpapi", use_last_error=True)


def best_route(destination: str = "1.1.1.1") -> Tuple[Optional[str], Optional[int]]:
    """Roteador e índice do adaptador que o Windows usaria para chegar à internet."""
    dll = _iphlpapi()
    dll.GetBestRoute.argtypes = [wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(MIB_IPFORWARDROW)]
    dll.GetBestRoute.restype = wintypes.DWORD
    row = MIB_IPFORWARDROW()
    dest = int.from_bytes(socket.inet_aton(destination), "little")
    if dll.GetBestRoute(dest, 0, ctypes.byref(row)) != NO_ERROR:
        return None, None
    next_hop = row.dwForwardNextHop
    gateway = socket.inet_ntoa(next_hop.to_bytes(4, "little")) if next_hop else None
    return gateway, int(row.dwForwardIfIndex)


def read_adapters() -> List[dict]:
    """Adaptadores de rede com endereços, DNS e gateways."""
    dll = _iphlpapi()
    dll.GetAdaptersAddresses.argtypes = [wintypes.ULONG, wintypes.ULONG, ctypes.c_void_p,
                                         ctypes.c_void_p, ctypes.POINTER(wintypes.ULONG)]
    dll.GetAdaptersAddresses.restype = wintypes.ULONG
    flags = GAA_FLAG_SKIP_ANYCAST | GAA_FLAG_SKIP_MULTICAST | GAA_FLAG_INCLUDE_GATEWAYS
    size = wintypes.ULONG(16384)
    for _ in range(4):
        buffer = ctypes.create_string_buffer(size.value)
        result = dll.GetAdaptersAddresses(AF_UNSPEC, flags, None, buffer, ctypes.byref(size))
        if result == NO_ERROR:
            break
        if result != ERROR_BUFFER_OVERFLOW:
            log.debug("GetAdaptersAddresses falhou: %d", result)
            return []
    else:
        return []

    adapters = []
    ptr = ctypes.cast(buffer, ctypes.POINTER(IP_ADAPTER_ADDRESSES))
    while ptr:
        a = ptr.contents
        ipv4: List[Tuple[str, int]] = []
        ipv6: List[str] = []
        u = a.FirstUnicastAddress
        while u:
            ip = sockaddr_to_ip(u.contents.Address)
            if ip and ":" in ip:
                if not ip.lower().startswith("fe80"):
                    ipv6.append(ip)
            elif ip:
                ipv4.append((ip, int(u.contents.OnLinkPrefixLength)))
            u = u.contents.Next

        def entries(first) -> List[str]:
            out = []
            while first:
                value = sockaddr_to_ip(first.contents.Address)
                if value and value not in out:
                    out.append(value)
                first = first.contents.Next
            return out

        mac_len = min(int(a.PhysicalAddressLength), 8)
        mac = ":".join("%02x" % b for b in a.PhysicalAddress[:mac_len]) if mac_len == 6 else None
        name = (a.AdapterName or b"").decode("ascii", "replace")
        adapters.append({
            "index": int(a.Header.s.Flags),           # IfIndex divide a união com Flags no cabeçalho
            "guid": name or None, "name": a.FriendlyName, "description": a.Description or "",
            "mac": mac, "mtu": int(a.Mtu), "if_type": int(a.IfType),
            "oper_up": a.OperStatus == IF_OPER_STATUS_UP,
            "ipv4": ipv4, "ipv6": ipv6, "dns": entries(a.FirstDnsServerAddress),
            "gateways": entries(a.FirstGatewayAddress),
            "speed_bps": int(a.ReceiveLinkSpeed) or None,
        })
        ptr = a.Next
    return adapters


def collect() -> dict:
    """Retrato da conexão: adaptador da rota padrão, IP, roteador e DNS."""
    gateway, if_index = best_route()
    adapter = None
    if if_index is not None:
        for candidate in read_adapters():
            if candidate["index"] == if_index:
                adapter = candidate
                break
    return build_info(adapter, gateway)


def read_counters(alias: str) -> Optional[Tuple[int, int]]:
    """(bytes recebidos, bytes enviados) do adaptador, em contadores de 64 bits."""
    dll = _iphlpapi()
    dll.ConvertInterfaceAliasToLuid.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_ulonglong)]
    dll.ConvertInterfaceAliasToLuid.restype = wintypes.DWORD
    dll.GetIfEntry2.argtypes = [ctypes.POINTER(MIB_IF_ROW2)]
    dll.GetIfEntry2.restype = wintypes.DWORD
    luid = ctypes.c_ulonglong()
    if dll.ConvertInterfaceAliasToLuid(alias, ctypes.byref(luid)) != NO_ERROR:
        return None
    row = MIB_IF_ROW2()
    row.InterfaceLuid = luid.value
    if dll.GetIfEntry2(ctypes.byref(row)) != NO_ERROR:
        return None
    return int(row.InOctets), int(row.OutOctets)

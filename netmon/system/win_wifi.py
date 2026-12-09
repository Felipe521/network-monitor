"""Wi-Fi no Windows pela API nativa (``wlanapi``): rede, sinal, canal e taxa.

Usa o serviço de Wi-Fi do Windows (WLAN AutoConfig), o mesmo que o ``netsh
wlan`` consulta, mas sem ler texto traduzido. A partir do Windows 11 24H2 o
sistema só entrega esses dados a aplicativos com acesso à Localização; sem ele a
consulta é recusada e a interface mostra o motivo em vez de valores.

O Windows não informa o ruído do rádio nem a largura do canal; esses campos
ficam vazios. A faixa (2,4/5/6 GHz) vem da frequência do ponto de acesso
conectado, lida da lista de redes que o próprio Windows mantém.
"""

import ctypes
import logging
from ctypes import wintypes
from typing import Optional

from .wifi import signal_quality

log = logging.getLogger(__name__)

ERROR_SUCCESS = 0
ERROR_ACCESS_DENIED = 5
ERROR_SERVICE_NOT_ACTIVE = 1062
WLAN_INTERFACE_STATE_CONNECTED = 1
OPCODE_CURRENT_CONNECTION = 7
OPCODE_CHANNEL_NUMBER = 8
OPCODE_RSSI = 0x10000102
DOT11_BSS_TYPE_ANY = 3

LOCATION_NOTE = ("O Windows só libera os dados do Wi-Fi a aplicativos com acesso à Localização "
                 "(Configurações › Privacidade e segurança › Localização › permitir que aplicativos "
                 "da área de trabalho acessem sua localização).")

PHY_TYPES = {4: "802.11a", 5: "802.11b", 6: "802.11g", 7: "802.11n (Wi-Fi 4)", 8: "802.11ac (Wi-Fi 5)",
             9: "802.11ad", 10: "802.11ax (Wi-Fi 6)", 11: "802.11be (Wi-Fi 7)"}
AUTH = {2: "WEP", 3: "WPA Empresarial", 4: "WPA Pessoal", 6: "WPA2 Empresarial", 7: "WPA2 Pessoal",
        8: "WPA3 Empresarial", 9: "WPA3 Pessoal", 10: "Aberta com criptografia (OWE)", 11: "WPA3 Empresarial"}
PHY_HE = 10   # a partir do Wi-Fi 6 o canal sozinho não diz a faixa (o 6 GHz reaproveita os números)


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8)]


class WLAN_INTERFACE_INFO(ctypes.Structure):
    _fields_ = [("InterfaceGuid", GUID), ("strInterfaceDescription", ctypes.c_wchar * 256),
                ("isState", ctypes.c_int)]


class WLAN_INTERFACE_INFO_LIST(ctypes.Structure):
    _fields_ = [("dwNumberOfItems", wintypes.DWORD), ("dwIndex", wintypes.DWORD),
                ("InterfaceInfo", WLAN_INTERFACE_INFO * 1)]


class DOT11_SSID(ctypes.Structure):
    _fields_ = [("uSSIDLength", wintypes.ULONG), ("ucSSID", ctypes.c_ubyte * 32)]


class WLAN_ASSOCIATION_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("dot11Ssid", DOT11_SSID), ("dot11BssType", ctypes.c_int), ("dot11Bssid", ctypes.c_ubyte * 6),
                ("dot11PhyType", ctypes.c_int), ("uDot11PhyIndex", wintypes.ULONG),
                ("wlanSignalQuality", wintypes.ULONG), ("ulRxRate", wintypes.ULONG), ("ulTxRate", wintypes.ULONG)]


class WLAN_SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("bSecurityEnabled", wintypes.BOOL), ("bOneXEnabled", wintypes.BOOL),
                ("dot11AuthAlgorithm", ctypes.c_int), ("dot11CipherAlgorithm", ctypes.c_int)]


class WLAN_CONNECTION_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("isState", ctypes.c_int), ("wlanConnectionMode", ctypes.c_int),
                ("strProfileName", ctypes.c_wchar * 256),
                ("wlanAssociationAttributes", WLAN_ASSOCIATION_ATTRIBUTES),
                ("wlanSecurityAttributes", WLAN_SECURITY_ATTRIBUTES)]


class WLAN_RATE_SET(ctypes.Structure):
    _fields_ = [("uRateSetLength", wintypes.ULONG), ("usRateSet", wintypes.USHORT * 126)]


class WLAN_BSS_ENTRY(ctypes.Structure):
    _fields_ = [("dot11Ssid", DOT11_SSID), ("uPhyId", wintypes.ULONG), ("dot11Bssid", ctypes.c_ubyte * 6),
                ("dot11BssType", ctypes.c_int), ("dot11BssPhyType", ctypes.c_int), ("lRssi", wintypes.LONG),
                ("uLinkQuality", wintypes.ULONG), ("bInRegDomain", ctypes.c_ubyte), ("usBeaconPeriod", wintypes.USHORT),
                ("ullTimestamp", ctypes.c_ulonglong), ("ullHostTimestamp", ctypes.c_ulonglong),
                ("usCapabilityInformation", wintypes.USHORT), ("ulChCenterFrequency", wintypes.ULONG),
                ("wlanRateSet", WLAN_RATE_SET), ("ulIeOffset", wintypes.ULONG), ("ulIeSize", wintypes.ULONG)]


class WLAN_BSS_LIST(ctypes.Structure):
    _fields_ = [("dwTotalSize", wintypes.DWORD), ("dwNumberOfItems", wintypes.DWORD),
                ("wlanBssEntries", WLAN_BSS_ENTRY * 1)]


# --------------------------------------------------------- funções puras
def band_from_frequency(khz: Optional[int]) -> Optional[str]:
    if not khz:
        return None
    mhz = khz / 1000.0
    if 2400 <= mhz < 2500:
        return "2,4 GHz"
    if 5150 <= mhz < 5925:
        return "5 GHz"
    if 5925 <= mhz <= 7125:
        return "6 GHz"
    return None


def band_from_channel(channel: Optional[int], phy: Optional[int]) -> Optional[str]:
    """Faixa pelo número do canal, só quando não há ambiguidade com o 6 GHz."""
    if not channel or phy is None or phy >= PHY_HE:
        return None
    if 1 <= channel <= 14:
        return "2,4 GHz"
    if 32 <= channel <= 177:
        return "5 GHz"
    return None


def security_label(enabled: bool, auth: Optional[int]) -> Optional[str]:
    if auth is None:
        return None
    if auth == 1:   # sistema aberto: sem senha, ou WEP antigo
        return "WEP" if enabled else "Aberta (sem senha)"
    return AUTH.get(auth)


def normalize(raw: Optional[dict]) -> Optional[dict]:
    """Leitura bruta → mesmos campos do Wi-Fi do macOS (``wifi.normalize``)."""
    if not raw or not raw.get("connected"):
        return None
    if raw.get("denied"):
        return {"interface": raw.get("interface"), "ssid": None, "ssid_note": LOCATION_NOTE,
                "rssi": None, "noise": None, "snr": None, "signal_label": None, "tx_rate": None,
                "channel": None, "band": None, "width_mhz": None, "phy": None, "security": None}
    rssi = raw.get("rssi")
    if rssi is not None and rssi >= 0:
        rssi = None
    phy = raw.get("phy")
    tx_kbps = raw.get("tx_kbps")
    return {
        "interface": raw.get("interface"),
        "ssid": raw.get("ssid") or None,
        "ssid_note": None if raw.get("ssid") else "O Windows não informou o nome da rede.",
        "rssi": rssi,
        "noise": None,
        "snr": None,
        "signal_label": signal_quality(rssi),
        "tx_rate": round(tx_kbps / 1000.0) if tx_kbps else None,
        "channel": raw.get("channel"),
        "band": band_from_frequency(raw.get("frequency_khz")) or band_from_channel(raw.get("channel"), phy),
        "width_mhz": None,
        "phy": PHY_TYPES.get(phy),
        "security": security_label(bool(raw.get("security_enabled")), raw.get("auth")),
    }


def guid_text(guid: GUID) -> str:
    return "{%08X-%04X-%04X-%s-%s}" % (guid.Data1, guid.Data2, guid.Data3,
                                       "".join("%02X" % b for b in guid.Data4[:2]),
                                       "".join("%02X" % b for b in guid.Data4[2:]))


# ---------------------------------------------------- chamadas ao Windows
class _Wlan:
    def __init__(self) -> None:
        dll = ctypes.WinDLL("wlanapi", use_last_error=True)
        self.open = dll.WlanOpenHandle
        self.open.argtypes = [wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD),
                              ctypes.POINTER(wintypes.HANDLE)]
        self.open.restype = wintypes.DWORD
        self.close = dll.WlanCloseHandle
        self.close.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        self.close.restype = wintypes.DWORD
        self.free = dll.WlanFreeMemory
        self.free.argtypes = [ctypes.c_void_p]
        self.free.restype = None
        self.enum = dll.WlanEnumInterfaces
        self.enum.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(ctypes.POINTER(WLAN_INTERFACE_INFO_LIST))]
        self.enum.restype = wintypes.DWORD
        self.query = dll.WlanQueryInterface
        self.query.argtypes = [wintypes.HANDLE, ctypes.POINTER(GUID), ctypes.c_int, ctypes.c_void_p,
                               ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(ctypes.c_void_p),
                               ctypes.POINTER(ctypes.c_int)]
        self.query.restype = wintypes.DWORD
        self.bss = dll.WlanGetNetworkBssList
        self.bss.argtypes = [wintypes.HANDLE, ctypes.POINTER(GUID), ctypes.POINTER(DOT11_SSID), ctypes.c_int,
                             wintypes.BOOL, ctypes.c_void_p, ctypes.POINTER(ctypes.POINTER(WLAN_BSS_LIST))]
        self.bss.restype = wintypes.DWORD

    def query_value(self, handle, guid: GUID, opcode: int, ctype):
        """Lê um valor simples (canal, RSSI). Devolve (código, valor ou None)."""
        size = wintypes.DWORD()
        data = ctypes.c_void_p()
        kind = ctypes.c_int()
        code = self.query(handle, ctypes.byref(guid), opcode, None, ctypes.byref(size), ctypes.byref(data),
                          ctypes.byref(kind))
        if code != ERROR_SUCCESS or not data.value:
            return code, None
        try:
            return code, ctypes.cast(data, ctypes.POINTER(ctype)).contents.value
        finally:
            self.free(data)


def _frequency(api: _Wlan, handle, guid: GUID, bssid: bytes) -> Optional[int]:
    """Frequência central (kHz) do ponto de acesso conectado, pela lista de redes do Windows."""
    listing = ctypes.POINTER(WLAN_BSS_LIST)()
    if api.bss(handle, ctypes.byref(guid), None, DOT11_BSS_TYPE_ANY, False, None, ctypes.byref(listing)) \
            != ERROR_SUCCESS or not listing:
        return None
    try:
        count = listing.contents.dwNumberOfItems
        entries = ctypes.cast(ctypes.addressof(listing.contents.wlanBssEntries),
                              ctypes.POINTER(WLAN_BSS_ENTRY * count)).contents
        for entry in entries:
            if bytes(entry.dot11Bssid) == bssid:
                return int(entry.ulChCenterFrequency) or None
    finally:
        api.free(listing)
    return None


def read_raw(adapter_guid: Optional[str] = None) -> Optional[dict]:
    """Leitura bruta da interface Wi-Fi conectada (ou ``None`` se não houver)."""
    try:
        api = _Wlan()
    except OSError as exc:
        log.debug("wlanapi indisponível: %s", exc)
        return None
    negotiated = wintypes.DWORD()
    handle = wintypes.HANDLE()
    code = api.open(2, None, ctypes.byref(negotiated), ctypes.byref(handle))
    if code != ERROR_SUCCESS:
        log.debug("Serviço de Wi-Fi do Windows indisponível (código %d).", code)
        return None
    try:
        listing = ctypes.POINTER(WLAN_INTERFACE_INFO_LIST)()
        if api.enum(handle, None, ctypes.byref(listing)) != ERROR_SUCCESS or not listing:
            return None
        try:
            count = listing.contents.dwNumberOfItems
            items = ctypes.cast(ctypes.addressof(listing.contents.InterfaceInfo),
                                ctypes.POINTER(WLAN_INTERFACE_INFO * count)).contents
            chosen = None
            for item in items:
                if item.isState != WLAN_INTERFACE_STATE_CONNECTED:
                    continue
                if chosen is None or (adapter_guid and guid_text(item.InterfaceGuid).lower() == adapter_guid.lower()):
                    chosen = item
            if chosen is None:
                return None
            guid = GUID.from_buffer_copy(chosen.InterfaceGuid)
            name = chosen.strInterfaceDescription
        finally:
            api.free(listing)

        raw = {"connected": True, "interface": name}
        size = wintypes.DWORD()
        data = ctypes.c_void_p()
        kind = ctypes.c_int()
        code = api.query(handle, ctypes.byref(guid), OPCODE_CURRENT_CONNECTION, None, ctypes.byref(size),
                         ctypes.byref(data), ctypes.byref(kind))
        if code == ERROR_ACCESS_DENIED:
            raw["denied"] = True
            return raw
        if code != ERROR_SUCCESS or not data.value:
            log.debug("Consulta da conexão Wi-Fi falhou (código %d).", code)
            return None
        try:
            conn = ctypes.cast(data, ctypes.POINTER(WLAN_CONNECTION_ATTRIBUTES)).contents
            assoc = conn.wlanAssociationAttributes
            length = min(int(assoc.dot11Ssid.uSSIDLength), 32)
            raw.update({
                "ssid": bytes(assoc.dot11Ssid.ucSSID[:length]).decode("utf-8", "replace"),
                "bssid": bytes(assoc.dot11Bssid),
                "phy": int(assoc.dot11PhyType),
                "quality": int(assoc.wlanSignalQuality),
                "tx_kbps": int(assoc.ulTxRate), "rx_kbps": int(assoc.ulRxRate),
                "security_enabled": bool(conn.wlanSecurityAttributes.bSecurityEnabled),
                "auth": int(conn.wlanSecurityAttributes.dot11AuthAlgorithm),
            })
        finally:
            api.free(data)
        _, raw["channel"] = api.query_value(handle, guid, OPCODE_CHANNEL_NUMBER, wintypes.ULONG)
        _, raw["rssi"] = api.query_value(handle, guid, OPCODE_RSSI, wintypes.LONG)
        raw["frequency_khz"] = _frequency(api, handle, guid, raw["bssid"])
        return raw
    finally:
        api.close(handle, None)


def read_wifi(adapter_guid: Optional[str] = None) -> Optional[dict]:
    try:
        return normalize(read_raw(adapter_guid))
    except (OSError, ValueError) as exc:
        log.debug("Leitura do Wi-Fi falhou: %s", exc)
        return None

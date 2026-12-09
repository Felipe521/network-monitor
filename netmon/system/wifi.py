"""Estado do Wi-Fi: sinal, ruído, canal e taxa do enlace.

No macOS a leitura é feita pelo CoreWLAN (``wifi_helper``); no Windows, pela
``wlanapi`` (``win_wifi``). Nos dois o nome da rede (SSID) só é entregue a
aplicativos com permissão de Localização; sem ela vem vazio, e isso é informado
como "indisponível".
"""

import json
import logging
import subprocess
import sys
from pathlib import Path
from typing import Optional

from .osinfo import IS_WINDOWS

log = logging.getLogger(__name__)

HELPER = Path(__file__).with_name("wifi_helper.py")

PHY_MODES = {1: "802.11a", 2: "802.11b", 3: "802.11g", 4: "802.11n (Wi-Fi 4)",
             5: "802.11ac (Wi-Fi 5)", 6: "802.11ax (Wi-Fi 6)", 7: "802.11be (Wi-Fi 7)"}
BANDS = {1: "2,4 GHz", 2: "5 GHz", 3: "6 GHz"}
WIDTHS = {1: 20, 2: 40, 3: 80, 4: 160}
SECURITY = {0: "Aberta (sem senha)", 1: "WEP", 2: "WPA Pessoal", 3: "WPA/WPA2 Pessoal", 4: "WPA2 Pessoal",
            5: "Pessoal", 6: "WEP dinâmico", 7: "WPA Empresarial", 8: "WPA/WPA2 Empresarial",
            9: "WPA2 Empresarial", 10: "Empresarial", 11: "WPA3 Pessoal", 12: "WPA3 Empresarial",
            13: "WPA2/WPA3 Pessoal"}


def signal_quality(rssi: Optional[int]) -> Optional[str]:
    """Classificação usual de RSSI em dBm."""
    if rssi is None or rssi >= 0:
        return None
    if rssi >= -55:
        return "Excelente"
    if rssi >= -67:
        return "Bom"
    if rssi >= -75:
        return "Regular"
    return "Fraco"


def normalize(raw: dict) -> Optional[dict]:
    """Converte a saída do helper em campos prontos para exibição."""
    if not raw or not raw.get("available") or not raw.get("power"):
        return None
    rssi = raw.get("rssi")
    noise = raw.get("noise")
    # Sem associação a uma rede o CoreWLAN devolve 0 para sinal e taxa.
    associated = bool(rssi) and rssi < 0
    if not associated:
        return None
    tx_rate = raw.get("tx_rate") or None
    return {
        "interface": raw.get("interface"),
        "ssid": raw.get("ssid") or None,
        "ssid_note": None if raw.get("ssid") else
        "O macOS só revela o nome da rede a apps com permissão de Localização.",
        "rssi": rssi,
        "noise": noise if noise and noise < 0 else None,
        "snr": (rssi - noise) if noise and noise < 0 else None,
        "signal_label": signal_quality(rssi),
        "tx_rate": tx_rate,
        "channel": raw.get("channel"),
        "band": BANDS.get(raw.get("band")),
        "width_mhz": WIDTHS.get(raw.get("width")),
        "phy": PHY_MODES.get(raw.get("phy")),
        "security": SECURITY.get(raw.get("security")),
    }


def read_wifi(netinfo: Optional[dict] = None, timeout: float = 5.0) -> Optional[dict]:
    """Lê o Wi-Fi atual, ou None se não houver Wi-Fi associado/legível."""
    if IS_WINDOWS:
        from . import win_wifi
        return win_wifi.read_wifi((netinfo or {}).get("adapter_guid"))
    try:
        proc = subprocess.run([sys.executable, str(HELPER)], capture_output=True, text=True, timeout=timeout)
        raw = json.loads(proc.stdout or "{}")
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        log.debug("Leitura do Wi-Fi falhou: %s", exc)
        return None
    if raw.get("error"):
        log.debug("CoreWLAN indisponível: %s", raw["error"])
    return normalize(raw)

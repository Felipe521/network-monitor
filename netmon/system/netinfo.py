"""Informações da rede local: rota, interface, DNS e IP público.

No macOS cada ``parse_*`` é uma função pura sobre o texto do comando (testável
sem rede); no Windows a leitura é feita pela API do sistema (``win_net``).
``collect`` junta tudo. Campo que o sistema não informa fica ``None`` — a
interface mostra "indisponível" em vez de inventar um valor.
"""

import ipaddress
import logging
import platform
import re
import socket
from typing import Dict, List, Optional

from ..probes import dns as dns_probe
from ..probes.http import https_get_text
from .cmd import run
from .osinfo import IS_WINDOWS

log = logging.getLogger(__name__)


def parse_route(text: Optional[str]) -> dict:
    """``route -n get default`` → {"gateway", "interface"}."""
    out = {"gateway": None, "interface": None}
    for line in (text or "").splitlines():
        key, _, value = line.strip().partition(":")
        value = value.strip()
        if key == "gateway" and value:
            out["gateway"] = value
        elif key == "interface" and value:
            out["interface"] = value
    return out


def parse_hardware_ports(text: Optional[str]) -> Dict[str, str]:
    """``networksetup -listallhardwareports`` → {"en0": "Wi-Fi", ...}."""
    ports: Dict[str, str] = {}
    name = None
    for line in (text or "").splitlines():
        line = line.strip()
        if line.startswith("Hardware Port:"):
            name = line.split(":", 1)[1].strip()
        elif line.startswith("Device:") and name:
            ports[line.split(":", 1)[1].strip()] = name
            name = None
    return ports


def iface_kind(device: Optional[str], port_name: Optional[str]) -> str:
    """Classifica a interface: wifi, ethernet, vpn, tethering ou other."""
    name = (port_name or "").lower()
    dev = (device or "").lower()
    if "wi-fi" in name or "airport" in name or "wlan" in name:
        return "wifi"
    if dev.startswith(("utun", "ipsec", "ppp", "tun", "tap", "wg")):
        return "vpn"
    if "iphone" in name or "ipad" in name or "bluetooth pan" in name:
        return "tethering"
    if "ethernet" in name or "lan" in name or "thunderbolt" in name or "usb" in name:
        return "ethernet"
    return "other"


KIND_LABEL = {"wifi": "Wi-Fi", "ethernet": "Ethernet", "vpn": "VPN",
              "tethering": "Compartilhamento (celular)", "other": "Outra"}


def parse_ifconfig(text: Optional[str]) -> dict:
    """``ifconfig <iface>`` → IPv4, máscara, MAC, IPv6 globais, estado e MTU."""
    out = {"ipv4": None, "netmask": None, "prefix": None, "broadcast": None, "mac": None,
           "ipv6": [], "active": None, "mtu": None}
    for line in (text or "").splitlines():
        line = line.strip()
        m = re.match(r"inet (\d+\.\d+\.\d+\.\d+) netmask (0x[0-9a-fA-F]+|\d+\.\d+\.\d+\.\d+)(?: broadcast (\S+))?", line)
        if m and out["ipv4"] is None:
            out["ipv4"] = m.group(1)
            mask = m.group(2)
            if mask.startswith("0x"):
                mask = socket.inet_ntoa(int(mask, 16).to_bytes(4, "big"))
            out["netmask"] = mask
            try:
                out["prefix"] = ipaddress.IPv4Network("0.0.0.0/" + mask).prefixlen
            except ValueError:
                pass
            out["broadcast"] = m.group(3)
            continue
        m = re.match(r"inet6 ([0-9a-fA-F:]+)(?:%\S+)? prefixlen", line)
        if m:
            addr = m.group(1)
            if not addr.lower().startswith("fe80") and "temporary" not in line and addr not in out["ipv6"]:
                out["ipv6"].append(addr)
            continue
        m = re.match(r"ether ([0-9a-fA-F:]{17})", line)
        if m:
            out["mac"] = m.group(1).lower()
            continue
        if line.startswith("status:"):
            out["active"] = line.split(":", 1)[1].strip() == "active"
        m = re.search(r"\bmtu (\d+)", line)
        if m and out["mtu"] is None:
            out["mtu"] = int(m.group(1))
    return out


def parse_scutil_dns(text: Optional[str]) -> List[str]:
    """``scutil --dns`` → servidores do resolvedor padrão, na ordem de uso.

    Considera só a seção "DNS configuration" e ignora resolvedores com
    ``domain`` (são regras por domínio, como o mDNS para ``.local``).
    """
    servers: List[str] = []
    block: Dict[str, list] = {}
    in_scoped = False

    def flush() -> None:
        if block and "domain" not in block:
            for s in block.get("nameserver", []):
                if s not in servers:
                    servers.append(s)

    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("DNS configuration (for scoped queries)"):
            flush()
            in_scoped = True
            block = {}
            continue
        if in_scoped:
            continue
        if stripped.startswith("resolver #"):
            flush()
            block = {}
            continue
        m = re.match(r"nameserver\[\d+\]\s*:\s*(\S+)", stripped)
        if m:
            block.setdefault("nameserver", []).append(m.group(1))
            continue
        if stripped.startswith("domain") and ":" in stripped:
            block["domain"] = [stripped.split(":", 1)[1].strip()]
    if not in_scoped:
        flush()
    return servers


def parse_trace(text: Optional[str]) -> Dict[str, str]:
    """Resposta ``chave=valor`` do endpoint /cdn-cgi/trace da Cloudflare."""
    out: Dict[str, str] = {}
    for line in (text or "").splitlines():
        key, sep, value = line.partition("=")
        if sep:
            out[key.strip()] = value.strip()
    return out


def read_hardware_ports() -> Dict[str, str]:
    """Nome de cada porta de rede do macOS ("en0" → "Wi-Fi"). No Windows o nome já vem do adaptador."""
    if IS_WINDOWS:
        return {}
    return parse_hardware_ports(run(["/usr/sbin/networksetup", "-listallhardwareports"], timeout=5))


def collect(hardware_ports: Optional[Dict[str, str]] = None) -> dict:
    """Retrato atual da conexão local."""
    if IS_WINDOWS:
        from . import win_net
        return win_net.collect()
    route = parse_route(run(["/sbin/route", "-n", "get", "default"], timeout=4))
    iface = route["interface"]
    info = {
        "interface": iface, "gateway": route["gateway"], "kind": None, "kind_label": None,
        "port_name": None, "local_ip": None, "netmask": None, "prefix": None, "mac": None,
        "ipv6": [], "mtu": None, "link_active": None, "dns": [], "hostname": None,
    }
    info["dns"] = parse_scutil_dns(run(["/usr/sbin/scutil", "--dns"], timeout=4))
    if not iface:
        return info
    if hardware_ports is None:
        hardware_ports = read_hardware_ports()
    port = hardware_ports.get(iface)
    cfg = parse_ifconfig(run(["/sbin/ifconfig", iface], timeout=4))
    kind = iface_kind(iface, port)
    info.update({
        "kind": kind, "kind_label": KIND_LABEL[kind], "port_name": port,
        "local_ip": cfg["ipv4"], "netmask": cfg["netmask"], "prefix": cfg["prefix"], "mac": cfg["mac"],
        "ipv6": cfg["ipv6"], "mtu": cfg["mtu"], "link_active": cfg["active"],
    })
    return info


def computer_name() -> Optional[str]:
    if IS_WINDOWS:
        return platform.node() or None
    out = run(["/usr/sbin/scutil", "--get", "ComputerName"], timeout=3)
    return out.strip() if out and out.strip() else None


def fetch_public_ip(timeout: float = 5.0, reverse_dns_server: Optional[str] = None) -> dict:
    """IP público IPv4 e IPv6, perguntando à Cloudflare por cada família.

    Conecta direto aos IPs do 1.1.1.1 (sem depender de DNS). O nome reverso do
    IPv4, quando existe, costuma indicar a operadora — é exibido como está.
    """
    out = {"ipv4": None, "ipv6": None, "colo": None, "country": None, "hostname": None}
    text = https_get_text("one.one.one.one", "/cdn-cgi/trace", timeout, socket.AF_INET, connect_host="1.1.1.1")
    trace = parse_trace(text)
    if trace.get("ip"):
        out["ipv4"] = trace["ip"]
        out["colo"] = trace.get("colo")
        out["country"] = trace.get("loc")
    text6 = https_get_text("one.one.one.one", "/cdn-cgi/trace", min(timeout, 3.0), socket.AF_INET6,
                           connect_host="2606:4700:4700::1111")
    trace6 = parse_trace(text6)
    if trace6.get("ip") and ":" in trace6["ip"]:
        out["ipv6"] = trace6["ip"]
        out["colo"] = out["colo"] or trace6.get("colo")
        out["country"] = out["country"] or trace6.get("loc")
    if out["ipv4"] and reverse_dns_server:
        try:
            out["hostname"] = dns_probe.reverse_lookup(reverse_dns_server, out["ipv4"], timeout=1.5)
        except Exception:  # nome reverso é só um complemento
            log.debug("Falha ao buscar nome reverso do IP público", exc_info=True)
    return out

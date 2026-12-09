"""Inventário dos dispositivos visíveis na rede local.

O que a busca faz — e só isso:
  1. envia um eco ICMP (ping) para cada endereço da sub-rede deste computador;
  2. lê a tabela ARP do sistema, que associa IP ↔ endereço MAC;
  3. pergunta o nome de cada IP ao DNS do roteador (PTR) e por mDNS/Bonjour.

Não abre conexões com os aparelhos, não testa portas e não lê nada deles.
"""

import ipaddress
import logging
import re
import select
import socket
import threading
import time
from typing import Dict, List, Optional, Tuple

from ..config import is_ipv4
from ..probes import dns as dns_probe
from ..probes import icmp
from ..storage import now_ms
from ..system import osinfo
from ..system.cmd import run, system32
from .oui import is_private_mac, normalize_mac

log = logging.getLogger(__name__)

MAX_HOSTS = 1022          # sub-redes maiores que /22 são limitadas ao /24 deste computador
_ARP_RE = re.compile(r"\((\d+\.\d+\.\d+\.\d+)\) at ([0-9a-fA-F:]+|\(incomplete\)) on (\S+)")
# Linha de dados do ``arp -a`` do Windows: só números e o MAC com hífens, em qualquer idioma
# ("dinâmico", "dynamic", "dynamique"... fica na terceira coluna e não importa).
_ARP_WIN_RE = re.compile(r"^\s*(\d+\.\d+\.\d+\.\d+)\s+([0-9a-fA-F]{2}(?:-[0-9a-fA-F]{2}){5})\s")


def parse_arp(text: Optional[str]) -> Dict[str, str]:
    """``arp -an`` (macOS) ou ``arp -a`` (Windows) → {ip: mac}, sem incompletas, broadcast ou multicast."""
    table: Dict[str, str] = {}
    for line in (text or "").splitlines():
        m = _ARP_RE.search(line) or _ARP_WIN_RE.match(line)
        if not m:
            continue
        ip, raw = m.group(1), m.group(2)
        mac = normalize_mac(raw)
        if not mac or mac in ("ff:ff:ff:ff:ff:ff", "00:00:00:00:00:00"):   # zerado: entrada inválida do Windows
            continue
        try:
            addr = ipaddress.IPv4Address(ip)
        except ValueError:
            continue
        if addr.is_multicast or int(mac[:2], 16) & 0x01:
            continue
        table[ip] = mac
    return table


def select_candidates(replies: Dict[str, Optional[float]], arp: Dict[str, str], network: str,
                      local_ip: str, gateway: Optional[str]) -> Tuple[List[str], int]:
    """Endereços que contam como aparelhos: os que responderam ao ping e os vistos só no ARP.

    Um IP visto só no ARP, que não respondeu e divide o MAC com outros IPs, não conta:
    é o roteador (ou a rede do provedor) respondendo ao ARP em nome de endereços
    vazios ("proxy ARP"). Sem isso, uma sub-rede inteira apareceria como aparelhos
    que não existem. O roteador continua contando. Devolve (IPs, quantos foram ignorados).
    """
    net = ipaddress.IPv4Network(network)
    found = {ip for ip, rtt in replies.items() if rtt is not None and ip != local_ip}
    arp_only = {ip for ip in arp if ipaddress.IPv4Address(ip) in net and ip != local_ip} - found
    shared: Dict[str, int] = {}
    for ip in arp:
        if ipaddress.IPv4Address(ip) in net:
            shared[arp[ip]] = shared.get(arp[ip], 0) + 1
    ignored = {ip for ip in arp_only if shared[arp[ip]] > 1 and ip != gateway}
    chosen = found | (arp_only - ignored)
    return sorted(chosen, key=lambda ip: tuple(int(p) for p in ip.split("."))), len(ignored)


def scan_range(local_ip: str, prefix: int) -> dict:
    """Define a faixa a varrer. Redes grandes ficam limitadas ao /24 do próprio computador."""
    network = ipaddress.IPv4Network("%s/%d" % (local_ip, prefix), strict=False)
    limited = False
    if network.num_addresses - 2 > MAX_HOSTS:
        network = ipaddress.IPv4Network("%s/24" % local_ip, strict=False)
        limited = True
    hosts = [str(h) for h in network.hosts()]
    return {"network": str(network), "hosts": hosts, "limited": limited}


def clean_hostname(name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    name = name.strip().rstrip(".")
    for suffix in (".local", ".lan", ".home", ".localdomain", ".home.arpa"):
        if name.lower().endswith(suffix):
            name = name[:-len(suffix)]
            break
    return name or None


def mdns_reverse(ips: List[str], local_ip: str, timeout: float = 1.5) -> Dict[str, str]:
    """Nomes ``.local`` por mDNS (Bonjour): pergunta em multicast e ouve as respostas."""
    names: Dict[str, str] = {}
    if not ips:
        return names
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(local_ip))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        if not osinfo.IS_WINDOWS:
            # No Windows um bind explícito num endereço da rede pode disparar o aviso do Firewall;
            # sem ele o sistema escolhe a porta ao enviar, e as respostas unicast chegam igual.
            sock.bind((local_ip, 0))
        wanted = {}
        for ip in ips:
            qname = dns_probe.reverse_name(ip)
            wanted[qname.lower()] = ip
            # QU (0x8000): pede resposta unicast direto para este socket.
            _, packet = dns_probe.build_query(qname, "PTR", qclass=0x8001)
            try:
                sock.sendto(packet, ("224.0.0.251", 5353))
            except OSError as exc:
                log.debug("mDNS indisponível: %s", exc)
                return names
            time.sleep(0.003)
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            readable, _, _ = select.select([sock], [], [], remaining)
            if not readable:
                break
            try:
                data, addr = sock.recvfrom(4096)
                parsed = dns_probe.parse_response(data)
            except (OSError, ValueError):
                continue
            for rtype, value in parsed["answers"]:
                if rtype == "PTR" and value and addr[0] in ips:
                    names[addr[0]] = value
    except OSError as exc:
        log.debug("mDNS falhou: %s", exc)
    finally:
        sock.close()
    return names


def dns_reverse(ips: List[str], server: str, timeout: float = 1.0, workers: int = 16) -> Dict[str, str]:
    """Nomes pelo DNS do roteador (muitos roteadores publicam os nomes do DHCP)."""
    names: Dict[str, str] = {}
    lock = threading.Lock()
    queue = list(ips)

    def worker() -> None:
        while True:
            with lock:
                if not queue:
                    return
                ip = queue.pop()
            try:
                name = dns_probe.reverse_lookup(server, ip, timeout)
            except Exception:
                name = None
            if name:
                with lock:
                    names[ip] = name

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(min(workers, len(ips)))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout * 3 + 2)
    return names


def read_arp_table(iface: str, local_ip: str) -> Optional[str]:
    if osinfo.IS_WINDOWS:
        return run([system32("arp.exe"), "-a", "-N", local_ip], timeout=6)
    return run(["/usr/sbin/arp", "-an", "-i", iface], timeout=6)


class DeviceScanner:
    def __init__(self, engine, storage, bus, oui):
        self._engine = engine
        self._storage = storage
        self._bus = bus
        self._oui = oui
        self._lock = threading.Lock()
        self._running = False
        self.last_scan_ts: Optional[int] = None
        self._last: dict = {}

    # ----------------------------------------------------------------- state
    @property
    def running(self) -> bool:
        return self._running

    def summary(self) -> dict:
        devices = self.list()
        here = [d for d in devices if d["current_network"]]
        return {
            "running": self._running, "last_scan_ts": self.last_scan_ts,
            "total": len(here),
            "online": sum(1 for d in here if d["status"] == "online"),
            "present": sum(1 for d in here if d["status"] in ("online", "arp")),
            "error": self._last.get("error"), "network": self._last.get("network"),
            "limited": self._last.get("limited", False), "duration_s": self._last.get("duration_s"),
        }

    def list(self) -> List[dict]:
        info = self._engine.netinfo
        current = None
        if info.get("local_ip") and info.get("prefix"):
            try:
                current = scan_range(info["local_ip"], info["prefix"])["network"]
            except ValueError:
                current = None
        oui_installed = self._oui.status()["installed"]
        out = []
        for d in self._storage.devices():
            d["private_mac"] = bool(d["private_mac"])
            d["current_network"] = d["network"] == current
            if not d["current_network"] and d["status"] != "offline":
                d["status"] = "offline"     # visto em outra rede; aqui não foi verificado
            if d["private_mac"]:
                d["vendor_note"] = "MAC privado (aleatório) — o fabricante não é identificável"
            elif not d["mac"]:
                d["vendor_note"] = "Endereço MAC não disponível"
            elif not oui_installed:
                d["vendor_note"] = "Base de fabricantes não instalada"
            elif not d["vendor"]:
                d["vendor_note"] = "Prefixo não consta na base da IEEE"
            else:
                d["vendor_note"] = None
            role_name = {"self": "Este " + osinfo.DEVICE, "gateway": "Roteador"}.get(d["role"])
            d["display_name"] = d["label"] or d["hostname"] or role_name or (
                "Dispositivo %s" % d["vendor"] if d["vendor"] else None)
            out.append(d)
        out.sort(key=lambda d: (not d["current_network"], d["status"] == "offline",
                                tuple(int(p) for p in d["ip"].split(".")) if d["ip"] and is_ipv4(d["ip"]) else (999,)))
        return out

    # --------------------------------------------------------------- control
    def start(self) -> bool:
        with self._lock:
            if self._running:
                return False
            self._running = True
        threading.Thread(target=self._run, daemon=True, name="netmon-devices").start()
        return True

    def _run(self) -> None:
        self._bus.publish("devices", {"running": True})
        started = time.monotonic()
        try:
            self._last = self._scan()
        except Exception as exc:
            log.exception("Falha na busca de dispositivos")
            self._last = {"error": "Erro inesperado na busca: %s" % exc}
        finally:
            self._last["duration_s"] = round(time.monotonic() - started, 1)
            self.last_scan_ts = now_ms()
            with self._lock:
                self._running = False
            self._bus.publish("devices", self.summary())

    # ------------------------------------------------------------------ scan
    def _scan(self) -> dict:
        info = dict(self._engine.netinfo)
        iface, local_ip, prefix = info.get("interface"), info.get("local_ip"), info.get("prefix")
        if not iface or not local_ip or not prefix:
            return {"error": "Sem rede local ativa: não há sub-rede para inventariar."}
        if info.get("kind") == "vpn" or prefix >= 31:
            return {"error": "A interface atual (%s) é uma VPN ou enlace ponto a ponto; "
                             "não há rede local a inventariar." % iface}
        rng = scan_range(local_ip, prefix)
        others = [h for h in rng["hosts"] if h != local_ip]
        ts = now_ms()

        pinger = icmp.make_pinger()
        try:
            replies = pinger.ping_many(others, timeout=1.2, pace=0.004)
            missing = [h for h in others if replies.get(h) is None]
            if missing:   # aparelhos em economia de energia costumam perder o primeiro eco
                second = pinger.ping_many(missing, timeout=1.0, pace=0.004)
                for host, rtt in second.items():
                    if rtt is not None:
                        replies[host] = rtt
        finally:
            pinger.close()

        arp = parse_arp(read_arp_table(iface, local_ip))
        gateway = info.get("gateway")
        candidates, proxied = select_candidates(replies, arp, rng["network"], local_ip, gateway)
        if proxied:
            log.info("Busca de dispositivos: %d endereços sem resposta ao ping apareceram no ARP com o MAC de "
                     "outro aparelho (proxy ARP) e não foram contados.", proxied)

        names: Dict[str, str] = {}
        dns_servers = [s for s in (info.get("dns") or []) if is_ipv4(s)]
        if dns_servers:
            names.update(dns_reverse(candidates, dns_servers[0]))
        for ip, name in mdns_reverse(candidates, local_ip).items():
            names.setdefault(ip, name)

        devices = [{
            "ip": local_ip, "mac": normalize_mac(info.get("mac")), "hostname": info.get("hostname"),
            "role": "self", "status": "online", "rtt": None,
        }]
        for ip in candidates:
            rtt = replies.get(ip)
            devices.append({
                "ip": ip, "mac": arp.get(ip), "hostname": clean_hostname(names.get(ip)),
                "role": "gateway" if ip == gateway else None,
                "status": "online" if rtt is not None else "arp",
                "rtt": round(rtt, 2) if rtt is not None else None,
            })
        for dev in devices:
            dev["network"] = rng["network"]
            dev["private_mac"] = is_private_mac(dev["mac"])
            dev["vendor"] = self._oui.lookup(dev["mac"])
            self._storage.upsert_device(dev, ts)
        self._storage.mark_devices_offline(rng["network"], ts)
        online = sum(1 for d in devices if d["status"] == "online")
        log.info("Busca de dispositivos em %s: %d encontrados (%d responderam ao ping).",
                 rng["network"], len(devices), online)
        return {"network": rng["network"], "limited": rng["limited"], "found": len(devices), "error": None}

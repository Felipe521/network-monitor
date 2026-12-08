"""Leitura das saídas dos comandos do macOS e dos arquivos externos (funções puras)."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from netmon import tools
from netmon.devices import oui, scanner
from netmon.speedtest import apple
from netmon.speedtest.cloudflare import SpeedTestError
from netmon.system import netinfo, traffic, wifi

ROUTE = """   route to: default
destination: default
       mask: default
    gateway: 192.168.1.1
  interface: en0
      flags: <UP,GATEWAY,DONE,STATIC,PRCLONING,GLOBAL>
"""

HARDWARE_PORTS = """
Hardware Port: Ethernet Adapter (en4)
Device: en4
Ethernet Address: 12:34:56:78:9a:bc

Hardware Port: Wi-Fi
Device: en0
Ethernet Address: a4:b2:c3:d4:e5:f6

Hardware Port: Thunderbolt Bridge
Device: bridge0
Ethernet Address: 36:aa:bb:cc:dd:ee
"""

IFCONFIG = """en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\toptions=6460<TSO4,TSO6,CHANNEL_IO,PARTIAL_CSUM,ZEROINVERT_CSUM>
\tether a4:b2:c3:d4:e5:f6
\tinet6 fe80::1c2d:3e4f:5a6b:7c8d%en0 prefixlen 64 secured scopeid 0xb
\tinet6 2804:7f4:3243:c6ee:1c2d:3e4f:5a6b:7c8d prefixlen 64 autoconf secured
\tinet6 2804:7f4:3243:c6ee:91b4:619a:4fe2:76a5 prefixlen 64 autoconf temporary
\tinet 192.168.1.6 netmask 0xffffff00 broadcast 192.168.1.255
\tnd6 options=201<PERFORMNUD,DAD>
\tmedia: autoselect
\tstatus: active
"""

SCUTIL_DNS = """DNS configuration

resolver #1
  search domain[0] : home
  nameserver[0] : 192.168.1.1
  nameserver[1] : fe80::1%en0
  if_index : 11 (en0)
  flags    : Request A records, Request AAAA records
  reach    : 0x00020002 (Reachable,Directly Reachable Address)

resolver #2
  domain   : local
  options  : mdns
  timeout  : 5
  order    : 300000

resolver #3
  domain   : corp.example
  nameserver[0] : 10.0.0.53

DNS configuration (for scoped queries)

resolver #1
  search domain[0] : home
  nameserver[0] : 9.9.9.9
  if_index : 11 (en0)
"""

NETSTAT = """Name       Mtu   Network       Address            Ipkts Ierrs     Ibytes    Opkts Oerrs     Obytes  Coll
en0        1500  <Link#11>   a4:b2:c3:d4:e5:f6  5210434     0 6105217843  2010331     0  412345678     0
en0        1500  192.168.1     192.168.1.6     5210434     - 6105217843  2010331     -  412345678     -
utun0      1380  <Link#12>                           10     0       1200       12     0       3400     0
"""

ARP = """? (192.168.1.1) at a4:91:b1:c:d:e on en0 ifscope [ethernet]
? (192.168.1.7) at (incomplete) on en0 ifscope [ethernet]
? (192.168.1.20) at 3e:11:22:33:44:55 on en0 ifscope [ethernet]
? (192.168.1.255) at ff:ff:ff:ff:ff:ff on en0 ifscope [ethernet]
? (224.0.0.251) at 1:0:5e:0:0:fb on en0 ifscope permanent [ethernet]
"""

TRACEROUTE = """traceroute to 1.1.1.1 (1.1.1.1), 15 hops max, 40 byte packets
 1  192.168.1.1  3.512 ms
 2  *
 3  187.100.0.1  9.8 ms
 4  1.1.1.1  12.1 ms
"""


class Route(unittest.TestCase):
    def test_default_route(self):
        self.assertEqual(netinfo.parse_route(ROUTE), {"gateway": "192.168.1.1", "interface": "en0"})

    def test_no_route(self):
        self.assertEqual(netinfo.parse_route("route: writing to routing socket: not in table"),
                         {"gateway": None, "interface": None})
        self.assertEqual(netinfo.parse_route(None), {"gateway": None, "interface": None})

    def test_hardware_ports(self):
        self.assertEqual(netinfo.parse_hardware_ports(HARDWARE_PORTS),
                         {"en4": "Ethernet Adapter (en4)", "en0": "Wi-Fi", "bridge0": "Thunderbolt Bridge"})

    def test_interface_kind(self):
        self.assertEqual(netinfo.iface_kind("en0", "Wi-Fi"), "wifi")
        self.assertEqual(netinfo.iface_kind("en4", "Ethernet Adapter (en4)"), "ethernet")
        self.assertEqual(netinfo.iface_kind("en7", "USB 10/100/1000 LAN"), "ethernet")
        self.assertEqual(netinfo.iface_kind("utun3", None), "vpn")
        self.assertEqual(netinfo.iface_kind("en5", "iPhone USB"), "tethering")
        self.assertEqual(netinfo.iface_kind("xyz0", None), "other")


class Ifconfig(unittest.TestCase):
    def test_fields(self):
        cfg = netinfo.parse_ifconfig(IFCONFIG)
        self.assertEqual(cfg["ipv4"], "192.168.1.6")
        self.assertEqual((cfg["netmask"], cfg["prefix"], cfg["broadcast"]), ("255.255.255.0", 24, "192.168.1.255"))
        self.assertEqual(cfg["mac"], "a4:b2:c3:d4:e5:f6")
        self.assertEqual(cfg["mtu"], 1500)
        self.assertTrue(cfg["active"])

    def test_only_stable_global_ipv6_is_listed(self):
        # Sem o link-local (fe80) e sem o endereço temporário de privacidade.
        self.assertEqual(netinfo.parse_ifconfig(IFCONFIG)["ipv6"], ["2804:7f4:3243:c6ee:1c2d:3e4f:5a6b:7c8d"])

    def test_inactive_interface_without_address(self):
        cfg = netinfo.parse_ifconfig("en0: flags=8822<BROADCAST,SMART,SIMPLEX,MULTICAST> mtu 1500\n\tstatus: inactive\n")
        self.assertIsNone(cfg["ipv4"])
        self.assertFalse(cfg["active"])

    def test_missing_output(self):
        self.assertIsNone(netinfo.parse_ifconfig(None)["ipv4"])


class SystemDns(unittest.TestCase):
    def test_default_resolver_only(self):
        # Fica de fora o resolvedor por domínio (corp.example) e a seção de consultas "scoped".
        self.assertEqual(netinfo.parse_scutil_dns(SCUTIL_DNS), ["192.168.1.1", "fe80::1%en0"])

    def test_empty(self):
        self.assertEqual(netinfo.parse_scutil_dns(""), [])

    def test_cloudflare_trace(self):
        text = "fl=123f456\nh=one.one.one.one\nip=203.0.113.9\ncolo=GRU\nloc=BR\n"
        trace = netinfo.parse_trace(text)
        self.assertEqual((trace["ip"], trace["colo"], trace["loc"]), ("203.0.113.9", "GRU", "BR"))
        self.assertEqual(netinfo.parse_trace(None), {})


class Traffic(unittest.TestCase):
    def test_link_line_with_mac(self):
        self.assertEqual(traffic.parse_netstat(NETSTAT, "en0"), (6105217843, 412345678))

    def test_link_line_without_mac(self):
        self.assertEqual(traffic.parse_netstat(NETSTAT, "utun0"), (1200, 3400))

    def test_unknown_interface(self):
        self.assertIsNone(traffic.parse_netstat(NETSTAT, "en9"))
        self.assertIsNone(traffic.parse_netstat(None, "en0"))

    def test_counter_delta(self):
        self.assertEqual(traffic.delta(100, 250), 150)
        self.assertEqual(traffic.delta(2 ** 32 - 100, 50), 150)        # contador de 32 bits deu a volta
        self.assertIsNone(traffic.delta(2 ** 40, 10))                  # reinício: leitura descartada


class Wifi(unittest.TestCase):
    RAW = {"available": True, "power": True, "interface": "en0", "ssid": None, "rssi": -58, "noise": -92,
           "tx_rate": 866.0, "channel": 44, "band": 2, "width": 3, "phy": 6, "security": 11}

    def test_normalize(self):
        w = wifi.normalize(self.RAW)
        self.assertEqual((w["rssi"], w["noise"], w["snr"]), (-58, -92, 34))
        self.assertEqual((w["band"], w["width_mhz"], w["phy"]), ("5 GHz", 80, "802.11ax (Wi-Fi 6)"))
        self.assertEqual(w["signal_label"], "Bom")
        self.assertEqual(w["security"], "WPA3 Pessoal")

    def test_hidden_ssid_is_reported_as_unavailable_with_the_reason(self):
        w = wifi.normalize(self.RAW)
        self.assertIsNone(w["ssid"])
        self.assertIn("Localização", w["ssid_note"])
        named = wifi.normalize(dict(self.RAW, ssid="Casa"))
        self.assertEqual((named["ssid"], named["ssid_note"]), ("Casa", None))

    def test_not_associated_or_off(self):
        self.assertIsNone(wifi.normalize(dict(self.RAW, rssi=0)))
        self.assertIsNone(wifi.normalize(dict(self.RAW, power=False)))
        self.assertIsNone(wifi.normalize({"available": False}))
        self.assertIsNone(wifi.normalize({}))

    def test_signal_quality(self):
        self.assertEqual([wifi.signal_quality(v) for v in (-50, -60, -72, -85, None, 0)],
                         ["Excelente", "Bom", "Regular", "Fraco", None, None])


class DeviceInventory(unittest.TestCase):
    def test_arp_table(self):
        self.assertEqual(scanner.parse_arp(ARP),
                         {"192.168.1.1": "a4:91:b1:0c:0d:0e", "192.168.1.20": "3e:11:22:33:44:55"})
        self.assertEqual(scanner.parse_arp(None), {})

    def test_mac_normalization(self):
        self.assertEqual(oui.normalize_mac("A4-91-B1-C-D-E"), "a4:91:b1:0c:0d:0e")
        self.assertIsNone(oui.normalize_mac("a4:91:b1"))
        self.assertIsNone(oui.normalize_mac("zz:91:b1:0c:0d:0e"))
        self.assertIsNone(oui.normalize_mac(None))

    def test_private_mac_detection(self):
        self.assertTrue(oui.is_private_mac("3e:11:22:33:44:55"))
        self.assertFalse(oui.is_private_mac("a4:91:b1:0c:0d:0e"))
        self.assertFalse(oui.is_private_mac(None))

    def test_scan_range_of_a_home_network(self):
        rng = scanner.scan_range("192.168.1.6", 24)
        self.assertEqual((rng["network"], len(rng["hosts"]), rng["limited"]), ("192.168.1.0/24", 254, False))

    def test_large_networks_are_limited_to_this_macs_slash_24(self):
        rng = scanner.scan_range("10.0.5.9", 16)
        self.assertEqual((rng["network"], len(rng["hosts"]), rng["limited"]), ("10.0.5.0/24", 254, True))

    def test_hostname_cleanup(self):
        self.assertEqual(scanner.clean_hostname("MacBook-Air.local."), "MacBook-Air")
        self.assertEqual(scanner.clean_hostname("ps5-613de4.lan"), "ps5-613de4")
        self.assertIsNone(scanner.clean_hostname(""))


class VendorDatabase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="netmon-teste-"))
        self.db = oui.OuiDatabase(self.tmp)

    def tearDown(self):
        shutil.rmtree(str(self.tmp), ignore_errors=True)

    @staticmethod
    def csv_text(entries):
        lines = ["Registry,Assignment,Organization Name,Organization Address"]
        lines += ['MA-L,%06X,"Fabricante %d, Ltda",Rua 1' % (n, n) for n in range(entries)]
        lines.append("MA-L,A491B1,Technicolor Delivery Technologies,Bélgica")
        return "\n".join(lines)

    def test_parse_ieee_csv(self):
        table = oui.parse_ieee_csv(self.csv_text(3))
        self.assertEqual(table["A491B1"], "Technicolor Delivery Technologies")
        self.assertEqual(table["000002"], "Fabricante 2, Ltda")
        self.assertNotIn("ASSIGNMENT", table)

    def test_without_the_database_vendor_is_unknown_not_guessed(self):
        self.assertFalse(self.db.status()["installed"])
        self.assertIsNone(self.db.lookup("a4:91:b1:0c:0d:0e"))

    def test_install_and_lookup(self):
        self.assertEqual(self.db.install_from_text(self.csv_text(10_000)), 10_001)
        self.assertEqual(self.db.lookup("a4:91:b1:c:d:e"), "Technicolor Delivery Technologies")
        self.assertIsNone(self.db.lookup("3e:11:22:33:44:55"))             # MAC privado: sem fabricante
        reloaded = oui.OuiDatabase(self.tmp)                               # lê do arquivo gravado
        self.assertEqual(reloaded.lookup("A4-91-B1-00-00-01"), "Technicolor Delivery Technologies")
        self.assertEqual(reloaded.status()["entries"], 10_001)

    def test_incomplete_download_is_rejected(self):
        with self.assertRaises(ValueError):
            self.db.install_from_text(self.csv_text(50))
        self.assertFalse((self.tmp / "oui.tsv").exists())


class Tools(unittest.TestCase):
    def test_traceroute_output(self):
        hops = tools.parse_traceroute(TRACEROUTE)
        self.assertEqual(hops, [{"hop": 1, "ip": "192.168.1.1", "ms": 3.512}, {"hop": 2, "ip": None, "ms": None},
                                {"hop": 3, "ip": "187.100.0.1", "ms": 9.8}, {"hop": 4, "ip": "1.1.1.1", "ms": 12.1}])

    def test_traceroute_refuses_anything_but_ipv4(self):
        res = tools.traceroute("exemplo.com; rm -rf /")
        self.assertEqual(res["hops"], [])
        self.assertIn("IPv4", res["error"])


class AppleNetworkQuality(unittest.TestCase):
    def test_parse(self):
        text = json.dumps({"dl_throughput": 475_300_000, "ul_throughput": 354_100_000, "base_rtt": 20.44,
                           "responsiveness": 1200, "test_endpoint": "sao1-edge-bx-010.aaplimg.com",
                           "interface_name": "en0", "dl_bytes_transferred": 600_000_000,
                           "ul_bytes_transferred": 450_000_000})
        r = apple.parse_output(text)
        self.assertEqual((r["download_mbps"], r["upload_mbps"], r["ping_ms"]), (475.3, 354.1, 20.44))
        self.assertIsNone(r["jitter_ms"], "o networkQuality não mede jitter; o campo fica vazio")
        self.assertEqual(r["server"], "Apple — sao1-edge-bx-010.aaplimg.com")
        self.assertEqual(r["series"], {"download": [], "upload": []})

    def test_unreadable_or_empty_result_is_a_failure(self):
        with self.assertRaises(SpeedTestError):
            apple.parse_output("networkQuality: erro")
        with self.assertRaises(SpeedTestError):
            apple.parse_output(json.dumps({"dl_throughput": 0, "ul_throughput": 0, "error_domain": "NSURLErrorDomain"}))


if __name__ == "__main__":
    unittest.main()

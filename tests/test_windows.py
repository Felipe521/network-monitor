"""Partes do Windows.

A maioria dos testes roda em qualquer sistema: são funções puras (latência
informada pelo Windows, escolha do adaptador, leitura do Wi-Fi, tabela ARP) ou
usam uma função de envio de mentira. Os da classe ``RealWindows`` chamam a API
do Windows de verdade e só rodam lá (no GitHub Actions, por exemplo).
"""

import base64
import ctypes
import json
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from netmon import backup
from netmon.__main__ import stop_running
from netmon.devices.scanner import parse_arp, select_candidates
from netmon.probes import icmp_win
from netmon.system import notify, win_net, win_wifi, winconsole

IS_WINDOWS = sys.platform == "win32"
IS_64 = ctypes.sizeof(ctypes.c_void_p) == 8


# ------------------------------------------------------------------- ping
class WindowsLatency(unittest.TestCase):
    def test_precise_clock_is_used_inside_the_interval_reported_by_windows(self):
        self.assertEqual(icmp_win.refine_rtt(3, 3.42), 3.42)
        self.assertEqual(icmp_win.refine_rtt(0, 0.31), 0.31)

    def test_overhead_of_the_call_never_pushes_the_value_out_of_the_interval(self):
        # O Windows disse 3 ms (real entre 3 e 4); o relógio do processo pegou atraso da thread.
        self.assertEqual(icmp_win.refine_rtt(3, 9.7), 3.999)
        self.assertEqual(icmp_win.refine_rtt(0, 2.0), 0.999)

    def test_value_never_goes_below_what_windows_measured(self):
        self.assertEqual(icmp_win.refine_rtt(5, 4.2), 5.0)

    def test_address_conversion_matches_in_addr_layout(self):
        self.assertEqual(icmp_win.ip_to_addr("1.0.0.0"), 1)              # primeiro byte no endereço mais baixo
        for ip in ("192.168.1.1", "10.0.0.138", "255.255.255.255", "8.8.8.8"):
            self.assertEqual(icmp_win.addr_to_ip(icmp_win.ip_to_addr(ip)), ip)

    def test_status_comes_from_the_reply_or_from_the_error_code(self):
        reply = icmp_win.ICMP_ECHO_REPLY(Address=icmp_win.ip_to_addr("10.0.0.1"),
                                         Status=icmp_win.IP_TTL_EXPIRED_TRANSIT)
        self.assertEqual(icmp_win.reply_status(0, reply, 0), icmp_win.IP_TTL_EXPIRED_TRANSIT)
        self.assertEqual(icmp_win.reply_status(0, icmp_win.ICMP_ECHO_REPLY(), 11010), icmp_win.IP_REQ_TIMED_OUT)
        self.assertEqual(icmp_win.reply_status(0, icmp_win.ICMP_ECHO_REPLY(), 0), icmp_win.IP_REQ_TIMED_OUT)


class FakeEcho:
    """Responde como a API do Windows a partir de uma tabela {ip: (status, quem respondeu, ms)}."""

    def __init__(self, table, delay=0.0):
        self.table = table
        self.delay = delay
        self.calls = []
        self.lock = threading.Lock()

    def __call__(self, ip, timeout, ttl=None):
        with self.lock:
            self.calls.append((ip, ttl))
        if self.delay:
            time.sleep(self.delay)
        answer = self.table.get((ip, ttl)) or self.table.get(ip)
        if answer is None:
            return icmp_win.IP_REQ_TIMED_OUT, None, None
        if isinstance(answer, Exception):
            raise answer
        return answer


class WindowsPingerBehaviour(unittest.TestCase):
    def test_each_host_gets_its_own_answer(self):
        fake = FakeEcho({"192.168.1.1": (0, "192.168.1.1", 2.5), "1.1.1.1": (0, "1.1.1.1", 14.2)})
        pinger = icmp_win.WindowsPinger(send=fake)
        replies = pinger.ping_many(["192.168.1.1", "1.1.1.1", "8.8.8.8"], timeout=0.5)
        self.assertEqual(replies, {"192.168.1.1": 2.5, "1.1.1.1": 14.2, "8.8.8.8": None})

    def test_answer_from_another_address_is_not_a_reply(self):
        # Ex.: "destino inacessível" enviado pelo roteador em nome do destino.
        fake = FakeEcho({"192.168.1.50": (icmp_win.IP_DEST_HOST_UNREACHABLE, "192.168.1.6", 0.0)})
        self.assertIsNone(icmp_win.WindowsPinger(send=fake).ping("192.168.1.50"))
        fake = FakeEcho({"192.168.1.50": (0, "192.168.1.1", 1.0)})
        self.assertIsNone(icmp_win.WindowsPinger(send=fake).ping("192.168.1.50"))

    def test_failure_to_send_counts_as_no_reply(self):
        fake = FakeEcho({"10.0.0.1": OSError(5, "acesso negado")})
        self.assertEqual(icmp_win.WindowsPinger(send=fake).ping_many(["10.0.0.1"]), {"10.0.0.1": None})

    def test_hosts_are_pinged_in_parallel_and_only_once(self):
        fake = FakeEcho({}, delay=0.3)
        hosts = ["10.0.0.%d" % i for i in range(1, 21)]
        started = time.monotonic()
        icmp_win.WindowsPinger(send=fake).ping_many(hosts + hosts[:5], timeout=0.3)
        self.assertLess(time.monotonic() - started, 2.0)       # em série levaria 6 s
        self.assertEqual(sorted(ip for ip, _ in fake.calls), sorted(hosts))

    def test_traceroute_follows_the_routers_until_the_destination(self):
        fake = FakeEcho({
            ("1.1.1.1", 1): (icmp_win.IP_TTL_EXPIRED_TRANSIT, "192.168.1.1", 1.2),
            ("1.1.1.1", 2): (icmp_win.IP_REQ_TIMED_OUT, None, None),
            ("1.1.1.1", 3): (icmp_win.IP_TTL_EXPIRED_TRANSIT, "100.64.0.1", 8.0),
            ("1.1.1.1", 4): (0, "1.1.1.1", 12.3),
        })
        result = icmp_win.trace("1.1.1.1", max_hops=10, send=fake)
        self.assertTrue(result["reached"])
        self.assertIsNone(result["error"])
        self.assertEqual(result["hops"], [
            {"hop": 1, "ip": "192.168.1.1", "ms": 1.2}, {"hop": 2, "ip": None, "ms": None},
            {"hop": 3, "ip": "100.64.0.1", "ms": 8.0}, {"hop": 4, "ip": "1.1.1.1", "ms": 12.3}])
        self.assertEqual(len(fake.calls), 4)

    def test_traceroute_stops_when_a_router_says_unreachable(self):
        fake = FakeEcho({("9.9.9.9", 1): (icmp_win.IP_DEST_NET_UNREACHABLE, "192.168.1.1", 1.0)})
        result = icmp_win.trace("9.9.9.9", max_hops=10, send=fake)
        self.assertFalse(result["reached"])
        self.assertEqual(result["hops"], [{"hop": 1, "ip": "192.168.1.1", "ms": 1.0}])

    def test_traceroute_gives_up_after_the_hop_limit(self):
        result = icmp_win.trace("203.0.113.9", max_hops=3, send=FakeEcho({}))
        self.assertFalse(result["reached"])
        self.assertEqual([h["ip"] for h in result["hops"]], [None, None, None])


# ------------------------------------------------------------------ rede
def adapter(**over):
    base = {"index": 12, "guid": "{6B29FC40-CA47-1067-B31D-00DD010662DA}", "name": "Wi-Fi",
            "description": "Intel(R) Wi-Fi 6 AX201 160MHz", "mac": "a4:91:b1:0c:0d:0e", "mtu": 1500,
            "if_type": win_net.IF_TYPE_IEEE80211, "oper_up": True, "ipv4": [("192.168.1.6", 24)],
            "ipv6": ["2804:14d:1:2::6"], "dns": ["192.168.1.1", "fe80::1"], "gateways": ["192.168.1.1"],
            "speed_bps": 1_201_000_000}
    base.update(over)
    return base


class WindowsNetworkInfo(unittest.TestCase):
    def test_same_shape_as_the_macos_snapshot(self):
        info = win_net.build_info(adapter(), "192.168.1.1")
        for key in ("interface", "gateway", "kind", "kind_label", "port_name", "local_ip", "netmask", "prefix",
                    "mac", "ipv6", "mtu", "link_active", "dns", "hostname"):
            self.assertIn(key, info)
        self.assertEqual((info["interface"], info["kind"], info["kind_label"]), ("Wi-Fi", "wifi", "Wi-Fi"))
        self.assertEqual((info["local_ip"], info["prefix"], info["netmask"]), ("192.168.1.6", 24, "255.255.255.0"))
        self.assertEqual(info["port_name"], "Intel(R) Wi-Fi 6 AX201 160MHz")
        self.assertEqual(info["link_speed_mbps"], 1201)
        self.assertEqual(info["adapter_guid"], "{6B29FC40-CA47-1067-B31D-00DD010662DA}")

    def test_picks_the_address_in_the_routers_subnet_and_skips_self_assigned(self):
        a = adapter(ipv4=[("169.254.10.20", 16), ("10.8.0.2", 24), ("192.168.1.6", 24)])
        self.assertEqual(win_net.build_info(a, "192.168.1.1")["local_ip"], "192.168.1.6")
        self.assertEqual(win_net.choose_ipv4([("169.254.10.20", 16)], None), ("169.254.10.20", 16))
        self.assertEqual(win_net.choose_ipv4([], "192.168.1.1"), (None, None))

    def test_no_route_means_no_interface(self):
        info = win_net.build_info(None, None)
        self.assertIsNone(info["interface"])
        self.assertEqual(info["dns"], [])

    def test_adapter_kinds(self):
        kind = win_net.iface_kind
        self.assertEqual(kind(win_net.IF_TYPE_IEEE80211, "Realtek RTL8852BE WiFi 6"), "wifi")
        self.assertEqual(kind(win_net.IF_TYPE_ETHERNET, "Realtek PCIe GbE Family Controller"), "ethernet")
        self.assertEqual(kind(win_net.IF_TYPE_ETHERNET, "TAP-Windows Adapter V9"), "vpn")
        self.assertEqual(kind(win_net.IF_TYPE_PROP_VIRTUAL, "WireGuard Tunnel"), "vpn")
        self.assertEqual(kind(win_net.IF_TYPE_ETHERNET, "Remote NDIS based Internet Sharing Device"), "tethering")
        self.assertEqual(kind(win_net.IF_TYPE_ETHERNET, "Bluetooth Device (Personal Area Network)"), "tethering")
        self.assertEqual(kind(win_net.IF_TYPE_WWANPP, "Qualcomm Snapdragon X55 5G"), "other")

    def test_prefix_to_mask(self):
        self.assertEqual(win_net.prefix_to_mask(22), "255.255.252.0")
        self.assertIsNone(win_net.prefix_to_mask(None))
        self.assertIsNone(win_net.prefix_to_mask(40))


class WindowsArpTable(unittest.TestCase):
    PT = ("\r\nInterface: 192.168.1.6 --- 0xc\r\n"
          "  Endereço IP           Endereço físico       Tipo\r\n"
          "  192.168.1.1           a4-91-b1-0c-0d-0e     dinâmico\r\n"
          "  192.168.1.20          3e-11-22-33-44-55     dinâmico\r\n"
          "  192.168.1.255         ff-ff-ff-ff-ff-ff     estático\r\n"
          "  224.0.0.22            01-00-5e-00-00-16     estático\r\n"
          "  239.255.255.250       01-00-5e-7f-ff-fa     estático\r\n")
    EN = ("Interface: 10.0.0.5 --- 0x7\n"
          "  Internet Address      Physical Address      Type\n"
          "  10.0.0.1              00-1a-2b-3c-4d-5e     dynamic\n")

    def test_portuguese_windows(self):
        self.assertEqual(parse_arp(self.PT), {"192.168.1.1": "a4:91:b1:0c:0d:0e", "192.168.1.20": "3e:11:22:33:44:55"})

    def test_english_windows(self):
        self.assertEqual(parse_arp(self.EN), {"10.0.0.1": "00:1a:2b:3c:4d:5e"})

    def test_interface_header_is_not_a_device(self):
        self.assertNotIn("192.168.1.6", parse_arp(self.PT))

    def test_invalid_entries_are_ignored(self):
        self.assertEqual(parse_arp("  192.168.1.77          00-00-00-00-00-00     inválido\r\n"), {})


class ProxyArp(unittest.TestCase):
    """Roteador (ou rede do provedor) que responde ao ARP por todos os endereços com o próprio MAC."""

    ROUTER = "12:34:56:78:9a:bc"

    def test_addresses_answered_by_proxy_are_not_devices(self):
        arp = {"10.1.0.%d" % i: self.ROUTER for i in range(1, 200)}
        arp["10.1.0.40"] = "3e:11:22:33:44:55"
        replies = {"10.1.0.%d" % i: None for i in range(1, 255)}
        replies["10.1.0.41"] = 2.0      # respondeu ao ping: conta, mesmo com o MAC do roteador
        ips, ignored = select_candidates(replies, arp, "10.1.0.0/24", "10.1.0.34", "10.1.0.1")
        self.assertEqual(ips, ["10.1.0.1", "10.1.0.40", "10.1.0.41"])
        self.assertEqual(ignored, 199 - 1 - 1 - 1 - 1)   # menos roteador, o .40, o .41 e o próprio computador

    def test_normal_network_keeps_every_arp_entry(self):
        arp = {"192.168.1.1": "a4:91:b1:0c:0d:0e", "192.168.1.20": "3e:11:22:33:44:55",
               "192.168.1.30": "00:1a:2b:3c:4d:5e", "10.9.9.9": "00:1a:2b:3c:4d:5f"}
        ips, ignored = select_candidates({"192.168.1.1": 1.0}, arp, "192.168.1.0/24", "192.168.1.6", "192.168.1.1")
        self.assertEqual(ips, ["192.168.1.1", "192.168.1.20", "192.168.1.30"])   # outra sub-rede fica de fora
        self.assertEqual(ignored, 0)


# ----------------------------------------------------------------- Wi-Fi
class WindowsWifi(unittest.TestCase):
    RAW = {"connected": True, "interface": "Intel(R) Wi-Fi 6 AX201 160MHz", "ssid": "Casa", "phy": 10,
           "tx_kbps": 864_800, "rx_kbps": 960_000, "security_enabled": True, "auth": 7, "channel": 36,
           "rssi": -58, "frequency_khz": 5_180_000, "quality": 84}

    def test_same_fields_as_macos(self):
        w = win_wifi.normalize(self.RAW)
        self.assertEqual(w["ssid"], "Casa")
        self.assertEqual((w["rssi"], w["signal_label"]), (-58, "Bom"))
        self.assertEqual((w["tx_rate"], w["channel"], w["band"]), (865, 36, "5 GHz"))
        self.assertEqual((w["phy"], w["security"]), ("802.11ax (Wi-Fi 6)", "WPA2 Pessoal"))
        self.assertIsNone(w["noise"])        # o Windows não informa; nunca inventado
        self.assertIsNone(w["width_mhz"])

    def test_location_permission_denied_is_explained(self):
        w = win_wifi.normalize({"connected": True, "interface": "Wi-Fi", "denied": True})
        self.assertIsNone(w["ssid"])
        self.assertIsNone(w["rssi"])
        self.assertIn("Localização", w["ssid_note"])

    def test_not_connected(self):
        self.assertIsNone(win_wifi.normalize(None))
        self.assertIsNone(win_wifi.normalize({"connected": False}))

    def test_band_from_frequency_covers_6_ghz(self):
        self.assertEqual(win_wifi.band_from_frequency(2_437_000), "2,4 GHz")
        self.assertEqual(win_wifi.band_from_frequency(5_745_000), "5 GHz")
        self.assertEqual(win_wifi.band_from_frequency(5_975_000), "6 GHz")
        self.assertIsNone(win_wifi.band_from_frequency(0))

    def test_channel_alone_is_not_trusted_from_wifi_6_on(self):
        self.assertEqual(win_wifi.band_from_channel(6, 7), "2,4 GHz")
        self.assertEqual(win_wifi.band_from_channel(149, 8), "5 GHz")
        self.assertIsNone(win_wifi.band_from_channel(5, 10))      # canal 5 existe no 2,4 e no 6 GHz
        raw = dict(self.RAW, frequency_khz=None, channel=37)
        self.assertIsNone(win_wifi.normalize(raw)["band"])

    def test_security_labels(self):
        self.assertEqual(win_wifi.security_label(False, 1), "Aberta (sem senha)")
        self.assertEqual(win_wifi.security_label(True, 9), "WPA3 Pessoal")
        self.assertIsNone(win_wifi.security_label(True, None))

    def test_guid_text_matches_the_adapter_name_format(self):
        guid = win_wifi.GUID(0x6B29FC40, 0xCA47, 0x1067, (ctypes.c_ubyte * 8)(0xB3, 0x1D, 0, 0xDD, 1, 6, 0x62, 0xDA))
        self.assertEqual(win_wifi.guid_text(guid), "{6B29FC40-CA47-1067-B31D-00DD010662DA}")


# ------------------------------------------------- encerramento e scripts
class ConsoleClose(unittest.TestCase):
    def test_closing_the_window_asks_the_monitor_to_stop(self):
        calls = []
        handler = winconsole.make_handler(calls.append)
        self.assertTrue(handler(winconsole.CTRL_CLOSE_EVENT))
        self.assertTrue(handler(winconsole.CTRL_SHUTDOWN_EVENT))
        self.assertEqual(calls, ["janela fechada", "desligamento"])

    def test_ctrl_c_is_left_to_python(self):
        calls = []
        handler = winconsole.make_handler(calls.append)
        self.assertFalse(handler(0))     # CTRL_C_EVENT
        self.assertFalse(handler(1))     # CTRL_BREAK_EVENT
        self.assertEqual(calls, [])

    def test_errors_never_reach_windows(self):
        def boom(_name):
            raise RuntimeError("falha")
        with self.assertLogs("netmon.system.winconsole", "ERROR"):
            self.assertTrue(winconsole.make_handler(boom)(winconsole.CTRL_CLOSE_EVENT))


class WindowsNotification(unittest.TestCase):
    def test_text_from_the_network_never_enters_the_command(self):
        command = notify.windows_command()
        script = base64.b64decode(command[-1]).decode("utf-16-le")
        self.assertIn("$env:NETMON_TITLE", script)
        self.assertIn("$env:NETMON_MESSAGE", script)
        self.assertEqual(command[-2], "-EncodedCommand")
        self.assertTrue(command[0].lower().endswith("powershell.exe"))

    def test_title_and_message_go_as_environment_variables(self):
        seen = {}

        def fake_run(args, **kwargs):
            seen.update(kwargs["env"])
            return subprocess.CompletedProcess(args, 0, "", "")

        with mock.patch.object(notify.subprocess, "run", fake_run):
            self.assertTrue(notify._notify_windows("Queda'; Remove-Item *", "x" * 500, True))
        self.assertEqual(seen["NETMON_TITLE"], "Queda'; Remove-Item *")
        self.assertEqual(len(seen["NETMON_MESSAGE"]), 300)
        self.assertEqual(seen["NETMON_SOUND"], "1")


class _ShutdownHandler(BaseHTTPRequestHandler):
    received = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        _ShutdownHandler.received.append((self.path, dict(self.headers), self.rfile.read(length)))
        body = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class StopCommand(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="netmon-teste-"))

    def tearDown(self):
        shutil.rmtree(str(self.tmp), ignore_errors=True)

    def test_nothing_running(self):
        with mock.patch("builtins.print"):
            self.assertEqual(stop_running(self.tmp), 0)

    def test_asks_the_running_monitor_to_stop(self):
        server = HTTPServer(("127.0.0.1", 0), _ShutdownHandler)
        threading.Thread(target=server.handle_request, daemon=True).start()
        url = "http://127.0.0.1:%d" % server.server_address[1]
        (self.tmp / "netmon.lock").write_text(json.dumps({"url": url}), encoding="utf-8")
        _ShutdownHandler.received.clear()
        try:
            with mock.patch("builtins.print"):
                self.assertEqual(stop_running(self.tmp), 0)
        finally:
            server.server_close()
        path, headers, body = _ShutdownHandler.received[0]
        self.assertEqual(path, "/api/shutdown")
        self.assertEqual(headers.get("X-Requested-With"), "netmon")
        self.assertEqual(json.loads(body), {})


class Backup(unittest.TestCase):
    def test_copy_has_the_same_data(self):
        tmp = Path(tempfile.mkdtemp(prefix="netmon-teste-"))
        try:
            db = tmp / "netmon.db"
            con = sqlite3.connect(str(db))
            con.execute("CREATE TABLE t (v INTEGER)")
            con.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(100)])
            con.commit()
            out = backup.backup(db, tmp / "copias")     # banco aberto, como com o monitor rodando
            con.close()
            copy = sqlite3.connect(str(out))
            self.assertEqual(copy.execute("SELECT COUNT(*), SUM(v) FROM t").fetchone(), (100, 4950))
            copy.close()
        finally:
            shutil.rmtree(str(tmp), ignore_errors=True)


# --------------------------------------------- API real (só no Windows)
@unittest.skipUnless(IS_WINDOWS, "chama a API do Windows")
class RealWindows(unittest.TestCase):
    @unittest.skipUnless(IS_64, "tamanhos conferidos para Windows de 64 bits")
    def test_structures_match_the_windows_sdk(self):
        sizes = {
            win_net.MIB_IF_ROW2: 1352, win_net.MIB_IPFORWARDROW: 56, win_net.IP_ADAPTER_UNICAST_ADDRESS: 64,
            icmp_win.ICMP_ECHO_REPLY: 40, icmp_win.IP_OPTION_INFORMATION: 16, win_wifi.WLAN_BSS_ENTRY: 360,
            win_wifi.WLAN_INTERFACE_INFO: 532, win_wifi.WLAN_CONNECTION_ATTRIBUTES: 604,
        }
        for struct, size in sizes.items():
            self.assertEqual(ctypes.sizeof(struct), size, struct.__name__)
        offsets = {
            (win_net.MIB_IF_ROW2, "InOctets"): 1208, (win_net.MIB_IF_ROW2, "OutOctets"): 1280,
            (win_net.IP_ADAPTER_ADDRESSES, "FriendlyName"): 72, (win_net.IP_ADAPTER_ADDRESSES, "IfType"): 100,
            (win_net.IP_ADAPTER_ADDRESSES, "ReceiveLinkSpeed"): 192,
            (win_net.IP_ADAPTER_ADDRESSES, "FirstGatewayAddress"): 208,
            (win_wifi.WLAN_CONNECTION_ATTRIBUTES, "wlanAssociationAttributes"): 520,
            (win_wifi.WLAN_BSS_ENTRY, "ulChCenterFrequency"): 92,
        }
        for (struct, field), offset in offsets.items():
            self.assertEqual(getattr(struct, field).offset, offset, "%s.%s" % (struct.__name__, field))

    def test_loopback_ping(self):
        rtt = icmp_win.WindowsPinger().ping("127.0.0.1", timeout=1.0)
        self.assertIsNotNone(rtt)
        self.assertGreaterEqual(rtt, 0)
        self.assertLess(rtt, 1.0)       # o Windows informa 0 ms (menos de 1 ms) no loopback

    def test_loopback_traceroute_arrives_in_one_hop(self):
        result = icmp_win.trace("127.0.0.1", max_hops=3)
        self.assertTrue(result["reached"])
        self.assertEqual(len(result["hops"]), 1)

    def test_unused_address_does_not_answer(self):
        # 192.0.2.0/24 é reservado para documentação: nunca há ninguém lá.
        self.assertIsNone(icmp_win.WindowsPinger().ping("192.0.2.123", timeout=0.5))

    def test_network_snapshot(self):
        info = win_net.collect()
        print("\n[Windows] rede:", json.dumps(info, ensure_ascii=False))
        self.assertTrue(info["interface"], "sem adaptador com rota para a internet")
        self.assertTrue(info["local_ip"])
        self.assertIsNotNone(info["prefix"])
        self.assertTrue(info["dns"])

    def test_traffic_counters_grow(self):
        info = win_net.collect()
        first = win_net.read_counters(info["interface"])
        self.assertIsNotNone(first)
        for _ in range(5):
            icmp_win.WindowsPinger().ping(info["gateway"] or "127.0.0.1", timeout=0.3)
            try:
                with socket.create_connection(("1.1.1.1", 443), timeout=2):
                    pass
            except OSError:
                pass
        second = win_net.read_counters(info["interface"])
        print("\n[Windows] contadores:", first, "→", second)
        self.assertGreaterEqual(second[0], first[0])
        self.assertGreater(second[1], first[1])

    def test_unknown_adapter_has_no_counters(self):
        self.assertIsNone(win_net.read_counters("adaptador que não existe"))

    def test_wifi_read_does_not_fail_without_wifi(self):
        raw = win_wifi.read_raw()
        print("\n[Windows] Wi-Fi:", raw)
        self.assertTrue(raw is None or "connected" in raw)

    def test_console_handler_can_be_installed(self):
        handler = winconsole.install_close_handler(lambda _name: None)
        if handler is not None:
            ctypes.WinDLL("kernel32").SetConsoleCtrlHandler(handler, False)

    def test_second_instance_in_another_process_is_refused(self):
        tmp = Path(tempfile.mkdtemp(prefix="netmon-teste-"))
        try:
            from netmon.app import InstanceLock
            lock = InstanceLock(tmp / "netmon.lock")
            lock.acquire()
            lock.write({"url": "http://127.0.0.1:8765"})
            code = ("import sys; from pathlib import Path; from netmon.app import InstanceLock, AlreadyRunning\n"
                    "try:\n    InstanceLock(Path(sys.argv[1])).acquire()\nexcept AlreadyRunning as e:\n"
                    "    print(e.info.get('url')); sys.exit(3)\n")
            proc = subprocess.run([sys.executable, "-c", code, str(tmp / "netmon.lock")],
                                  capture_output=True, text=True, timeout=30)
            lock.release()
            self.assertEqual(proc.returncode, 3, proc.stderr)
            self.assertEqual(proc.stdout.strip(), "http://127.0.0.1:8765")
        finally:
            shutil.rmtree(str(tmp), ignore_errors=True)


if __name__ == "__main__":
    unittest.main()

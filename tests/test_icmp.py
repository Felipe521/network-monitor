import socket
import struct
import sys
import threading
import unittest

from netmon.probes import icmp


class Packets(unittest.TestCase):
    def test_checksum_matches_rfc1071_example(self):
        data = bytes.fromhex("0001f203f4f5f6f7")
        self.assertEqual(icmp.checksum(data), 0x220D)

    def test_checksum_pads_odd_length(self):
        self.assertEqual(icmp.checksum(b"\x01"), icmp.checksum(b"\x01\x00"))

    def test_echo_request_layout_and_valid_checksum(self):
        packet = icmp.build_echo_request(0x1234, 7, b"netmon-abc")
        kind, code, _csum, ident, seq = struct.unpack("!BBHHH", packet[:8])
        self.assertEqual((kind, code, ident, seq), (8, 0, 0x1234, 7))
        self.assertEqual(packet[8:], b"netmon-abc")
        # Um pacote íntegro soma zero quando o checksum é recalculado sobre ele todo.
        self.assertEqual(icmp.checksum(packet), 0)

    def test_identifier_and_sequence_wrap_to_16_bits(self):
        packet = icmp.build_echo_request(0x1FFFF, 0x10005)
        self.assertEqual(struct.unpack("!HH", packet[4:8]), (0xFFFF, 0x0005))

    def test_parse_reply_without_ip_header(self):
        reply = struct.pack("!BBHHH", 0, 0, 0, 0x1234, 9)
        self.assertEqual(icmp.parse_echo_reply(reply), {"type": 0, "code": 0, "id": 0x1234, "seq": 9})

    def test_parse_reply_with_ip_header(self):
        ip_header = bytes([0x45]) + bytes(19)
        reply = struct.pack("!BBHHH", 0, 0, 0, 0xBEEF, 3)
        parsed = icmp.parse_echo_reply(ip_header + reply)
        self.assertEqual((parsed["id"], parsed["seq"]), (0xBEEF, 3))

    def test_parse_rejects_short_packets(self):
        self.assertIsNone(icmp.parse_echo_reply(b"\x00\x00"))

    def test_parse_system_ping_output(self):
        line = "64 bytes from 1.1.1.1: icmp_seq=0 ttl=57 time=12.345 ms"
        self.assertEqual(icmp.parse_ping_output(line), 12.345)
        self.assertIsNone(icmp.parse_ping_output("Request timeout for icmp_seq 0"))
        self.assertIsNone(icmp.parse_ping_output(None))


class KernelArrivalTime(unittest.TestCase):
    """A latência usa o horário de chegada do kernel, quando ele é plausível."""

    @staticmethod
    def stamp(when: float):
        sec = int(when)
        return [(socket.SOL_SOCKET, icmp.SCM_TIMESTAMP, struct.pack("=qi", sec, int(round((when - sec) * 1e6))) + b"\0" * 4)]

    def test_uses_the_arrival_time_not_the_moment_the_packet_was_read(self):
        # Enviado em t=1000,000; chegou em 1000,012; o processo só leu 80 ms depois do envio.
        rtt = icmp.kernel_rtt_ms(self.stamp(1000.012), 1000.0, 80.0)
        self.assertAlmostEqual(rtt, 12.0, places=2)

    def test_missing_timestamp_falls_back(self):
        self.assertIsNone(icmp.kernel_rtt_ms([], 1000.0, 80.0))
        self.assertIsNone(icmp.kernel_rtt_ms(None, 1000.0, 80.0))
        self.assertIsNone(icmp.kernel_rtt_ms([(socket.SOL_SOCKET, 99, b"x" * 16)], 1000.0, 80.0))

    def test_implausible_timestamp_is_rejected(self):
        # Relógio do sistema ajustado para trás: a "chegada" ficaria antes do envio.
        self.assertIsNone(icmp.kernel_rtt_ms(self.stamp(999.5), 1000.0, 20.0))
        # Relógio ajustado para a frente: a chegada ficaria depois da leitura.
        self.assertIsNone(icmp.kernel_rtt_ms(self.stamp(1003.0), 1000.0, 20.0))

    def test_truncated_data_is_ignored(self):
        self.assertIsNone(icmp.kernel_rtt_ms([(socket.SOL_SOCKET, icmp.SCM_TIMESTAMP, b"\0" * 4)], 1000.0, 20.0))


class Loopback(unittest.TestCase):
    """Medição real, sem internet: o próprio Mac responde em 127.0.0.1."""

    def setUp(self):
        self.pinger = icmp.make_pinger()

    def tearDown(self):
        self.pinger.close()

    def test_loopback_answers_with_a_plausible_time(self):
        rtt = self.pinger.ping("127.0.0.1", timeout=1.0)
        self.assertIsNotNone(rtt, "127.0.0.1 não respondeu ao ping")
        self.assertGreater(rtt, 0)
        self.assertLess(rtt, 200)

    def test_ping_many_reports_each_host_separately(self):
        # 192.0.2.1 é endereço reservado para documentação (RFC 5737): nunca responde.
        replies = self.pinger.ping_many(["127.0.0.1", "192.0.2.1"], timeout=0.3)
        self.assertEqual(set(replies), {"127.0.0.1", "192.0.2.1"})
        self.assertIsNotNone(replies["127.0.0.1"])
        self.assertIsNone(replies["192.0.2.1"])

    def test_no_hosts_returns_empty(self):
        self.assertEqual(self.pinger.ping_many([], timeout=0.1), {})

    @unittest.skipUnless(sys.platform == "darwin", "horário do kernel só é usado no macOS")
    def test_a_busy_process_does_not_inflate_the_measurement(self):
        if not getattr(self.pinger, "kernel_timestamps", False):
            self.skipTest("este ambiente não entrega o horário de chegada do kernel")
        stop = threading.Event()

        def burn():
            while not stop.is_set():
                sum(i * i for i in range(20000))

        workers = [threading.Thread(target=burn, daemon=True) for _ in range(6)]
        for w in workers:
            w.start()
        try:
            samples = [self.pinger.ping("127.0.0.1", timeout=1.0) for _ in range(8)]
        finally:
            stop.set()
            for w in workers:
                w.join(2.0)
        answered = sorted(v for v in samples if v is not None)
        self.assertGreaterEqual(len(answered), 6)
        # O próprio Mac responde em frações de milissegundo. Sem o horário do kernel, a disputa
        # pelo interpretador faria a mediana passar de dezenas de milissegundos.
        self.assertLess(answered[len(answered) // 2], 5.0)


if __name__ == "__main__":
    unittest.main()

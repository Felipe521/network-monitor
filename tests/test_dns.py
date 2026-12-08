import socket
import struct
import threading
import unittest

from netmon.probes import dns


def answer_a(request, ips=("93.184.216.34",), rcode=0, tid=None):
    """Monta uma resposta DNS para ``request`` com registros A (nome comprimido)."""
    req_tid = struct.unpack("!H", request[:2])[0]
    header = struct.pack("!HHHHHH", req_tid if tid is None else tid, 0x8180 | rcode, 1, len(ips), 0, 0)
    body = request[12:]
    for ip in ips:
        body += b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 60, 4) + socket.inet_aton(ip)
    return header + body


class FakeDnsServer:
    """Servidor UDP em 127.0.0.1 que responde com o que ``responder`` devolver."""

    def __init__(self, responder):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(3.0)
        self.port = self.sock.getsockname()[1]
        self.responder = responder
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        try:
            data, addr = self.sock.recvfrom(4096)
            for packet in self.responder(data):
                self.sock.sendto(packet, addr)
        except OSError:
            pass

    def close(self):
        self.sock.close()
        self.thread.join(1.0)


class Packets(unittest.TestCase):
    def test_encode_name(self):
        self.assertEqual(dns.encode_name("www.example.com"), b"\x03www\x07example\x03com\x00")
        self.assertEqual(dns.encode_name("example.com."), b"\x07example\x03com\x00")

    def test_encode_name_rejects_oversized_label(self):
        with self.assertRaises(ValueError):
            dns.encode_name("a" * 64 + ".com")

    def test_build_query(self):
        tid, packet = dns.build_query("example.com", "A", tid=0x1234)
        self.assertEqual(tid, 0x1234)
        self.assertEqual(struct.unpack("!HHHHHH", packet[:12]), (0x1234, 0x0100, 1, 0, 0, 0))
        self.assertTrue(packet.endswith(b"\x07example\x03com\x00" + struct.pack("!HH", 1, 1)))

    def test_parse_a_and_aaaa_with_compression(self):
        _, query = dns.build_query("example.com", "A", tid=7)
        packet = struct.pack("!HHHHHH", 7, 0x8180, 1, 2, 0, 0) + query[12:]
        packet += b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 60, 4) + socket.inet_aton("93.184.216.34")
        packet += b"\xc0\x0c" + struct.pack("!HHIH", 28, 1, 60, 16) + socket.inet_pton(socket.AF_INET6, "2606:2800:220:1::1")
        parsed = dns.parse_response(packet)
        self.assertEqual((parsed["id"], parsed["rcode_name"], parsed["is_response"]), (7, "NOERROR", True))
        self.assertEqual(parsed["answers"], [("A", "93.184.216.34"), ("AAAA", "2606:2800:220:1::1")])

    def test_parse_ptr(self):
        _, query = dns.build_query(dns.reverse_name("192.168.1.1"), "PTR", tid=9)
        packet = struct.pack("!HHHHHH", 9, 0x8180, 1, 1, 0, 0) + query[12:]
        rdata = dns.encode_name("roteador.lan")
        packet += b"\xc0\x0c" + struct.pack("!HHIH", 12, 1, 60, len(rdata)) + rdata
        self.assertEqual(dns.parse_response(packet)["answers"], [("PTR", "roteador.lan")])

    def test_parse_rejects_truncated_packet(self):
        with self.assertRaises(ValueError):
            dns.parse_response(b"\x00\x01\x81\x80")

    def test_pointer_loop_does_not_hang(self):
        packet = struct.pack("!HHHHHH", 1, 0x8180, 1, 0, 0, 0) + b"\xc0\x0c"   # ponteiro para si mesmo
        with self.assertRaises(ValueError):
            dns.parse_response(packet)

    def test_reverse_name(self):
        self.assertEqual(dns.reverse_name("192.168.1.10"), "10.1.168.192.in-addr.arpa")


class LiveQuery(unittest.TestCase):
    """``query`` contra um resolvedor de mentira em 127.0.0.1."""

    def run_query(self, responder, timeout=1.0):
        server = FakeDnsServer(responder)
        try:
            return dns.query("127.0.0.1", "www.example.com", "A", timeout=timeout, port=server.port)
        finally:
            server.close()

    def test_successful_answer_is_timed(self):
        res = self.run_query(lambda req: [answer_a(req)])
        self.assertTrue(res["ok"])
        self.assertEqual(res["answers"], [("A", "93.184.216.34")])
        self.assertIsNotNone(res["ms"])
        self.assertLess(res["ms"], 1000)
        self.assertIsNone(res["error"])

    def test_nxdomain_still_proves_the_server_answers(self):
        res = self.run_query(lambda req: [answer_a(req, ips=(), rcode=3)])
        self.assertTrue(res["ok"])
        self.assertEqual(res["rcode"], "NXDOMAIN")

    def test_servfail_is_reported_as_failure(self):
        res = self.run_query(lambda req: [answer_a(req, ips=(), rcode=2)])
        self.assertFalse(res["ok"])
        self.assertIn("SERVFAIL", res["error"])

    def test_silence_times_out_with_a_clear_message(self):
        res = self.run_query(lambda req: [], timeout=0.3)
        self.assertFalse(res["ok"])
        self.assertIsNone(res["ms"])
        self.assertIn("sem resposta", res["error"])

    def test_reply_to_another_query_is_ignored(self):
        def responder(req):
            other = struct.unpack("!H", req[:2])[0] ^ 0xFFFF      # identificador de outra consulta
            return [answer_a(req, ips=("10.0.0.1",), tid=other), answer_a(req)]

        res = self.run_query(responder)
        self.assertTrue(res["ok"])
        self.assertNotIn(("A", "10.0.0.1"), res["answers"])
        self.assertIn(("A", "93.184.216.34"), res["answers"])

    def test_invalid_server_address(self):
        res = dns.query("não é um endereço", "www.example.com", timeout=0.2)
        self.assertFalse(res["ok"])
        self.assertIn("endereço inválido", res["error"])


if __name__ == "__main__":
    unittest.main()

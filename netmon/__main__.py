"""Entrada de linha de comando: ``python3 -m netmon``."""

import argparse
import json
import sys

from . import APP_NAME, __version__


def self_check() -> int:
    """Mede uma vez e imprime — confirma que as sondas funcionam neste Mac."""
    from .probes import dns, icmp
    from .system import netinfo, wifi

    info = netinfo.collect()
    print("Interface: %s (%s) | IP local: %s | Roteador: %s" % (
        info["interface"], info.get("kind_label"), info["local_ip"], info["gateway"]))
    print("DNS do sistema: %s" % (", ".join(info["dns"]) or "nenhum"))
    w = wifi.read_wifi() if info.get("kind") == "wifi" else None
    if w:
        print("Wi-Fi: %s dBm, %s, canal %s, enlace %s Mbps, SSID: %s" % (
            w["rssi"], w["band"], w["channel"], w["tx_rate"], w["ssid"] or "indisponível"))
    pinger = icmp.make_pinger()
    hosts = [h for h in (info["gateway"], "1.1.1.1", "8.8.8.8") if h]
    replies = pinger.ping_many(hosts, 1.0)
    pinger.close()
    print("Ping (%s):" % ("ICMP nativo" if pinger.native else "/sbin/ping"))
    for host in hosts:
        rtt = replies.get(host)
        print("  %-15s %s" % (host, "%.1f ms" % rtt if rtt is not None else "sem resposta"))
    for server in info["dns"][:2] + ["1.1.1.1"]:
        res = dns.query(server, "www.apple.com")
        print("DNS %-28s %s" % (server, "%.1f ms" % res["ms"] if res["ok"] else "falhou: %s" % res["error"]))
    ok = any(replies.get(h) is not None for h in hosts)
    print("Resultado: %s" % ("sondas funcionando." if ok else "nenhuma resposta — sem rede no momento?"))
    return 0 if ok else 2


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="netmon", description="%s — monitor de rede local para macOS" % APP_NAME)
    parser.add_argument("--port", type=int, default=None, help="porta HTTP local (padrão: 8765)")
    parser.add_argument("--no-browser", action="store_true", help="não abrir o navegador ao iniciar")
    parser.add_argument("--data-dir", default=None, help="pasta do banco e dos logs (padrão: ./data)")
    parser.add_argument("--verbose", action="store_true", help="log detalhado")
    parser.add_argument("--check", action="store_true", help="faz uma medição única no terminal e sai")
    parser.add_argument("--version", action="version", version="%s %s" % (APP_NAME, __version__))
    args = parser.parse_args(argv)

    if sys.version_info < (3, 9):
        print("É necessário Python 3.9 ou mais recente (encontrado: %s)." % sys.version.split()[0], file=sys.stderr)
        return 1
    if sys.platform != "darwin":
        print("Aviso: este monitor foi feito para o macOS; em outros sistemas parte das leituras não funciona.",
              file=sys.stderr)
    if args.check:
        return self_check()

    from .app import DEFAULT_PORT, App
    app = App(data_dir=args.data_dir, port=args.port or DEFAULT_PORT,
              open_browser=not args.no_browser, verbose=args.verbose)
    return app.run()


if __name__ == "__main__":
    sys.exit(main())

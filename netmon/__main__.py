"""Entrada de linha de comando: ``python3 -m netmon``."""

import argparse
import json
import os
import sys
import urllib.request
from pathlib import Path

from . import APP_NAME, __version__
from .system import osinfo


def self_check() -> int:
    """Mede uma vez e imprime — confirma que as sondas funcionam neste computador."""
    from .probes import dns, icmp
    from .system import netinfo, wifi

    info = netinfo.collect()
    print("Interface: %s (%s) | IP local: %s | Roteador: %s" % (
        info["interface"], info.get("kind_label"), info["local_ip"], info["gateway"]))
    print("DNS do sistema: %s" % (", ".join(info["dns"]) or "nenhum"))
    w = wifi.read_wifi(info) if info.get("kind") == "wifi" else None
    if w:
        print("Wi-Fi: %s dBm, %s, canal %s, enlace %s Mbps, SSID: %s" % (
            w["rssi"], w["band"], w["channel"], w["tx_rate"], w["ssid"] or "indisponível"))
    pinger = icmp.make_pinger()
    hosts = [h for h in (info["gateway"], "1.1.1.1", "8.8.8.8") if h]
    replies = pinger.ping_many(hosts, 1.0)
    pinger.close()
    print("Ping (%s):" % pinger.label)
    for host in hosts:
        rtt = replies.get(host)
        print("  %-15s %s" % (host, "%.1f ms" % rtt if rtt is not None else "sem resposta"))
    for server in info["dns"][:2] + ["1.1.1.1"]:
        res = dns.query(server, "www.apple.com")
        print("DNS %-28s %s" % (server, "%.1f ms" % res["ms"] if res["ok"] else "falhou: %s" % res["error"]))
    ok = any(replies.get(h) is not None for h in hosts)
    print("Resultado: %s" % ("sondas funcionando." if ok else "nenhuma resposta — sem rede no momento?"))
    return 0 if ok else 2


def stop_running(data_dir=None) -> int:
    """Pede ao monitor em execução (desta pasta de dados) que encerre, como o botão da interface."""
    from .paths import data_dir as default_data_dir
    folder = Path(data_dir) if data_dir else default_data_dir()
    try:
        info = json.loads((folder / "netmon.lock").read_text(encoding="utf-8") or "{}")
    except (OSError, ValueError):
        info = {}
    url = info.get("url")
    if not url:
        print("Nenhum monitor em execução com os dados em %s." % folder)
        return 0
    request = urllib.request.Request(url + "/api/shutdown", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json", "X-Requested-With": "netmon"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 127.0.0.1 nunca passa por proxy
    try:
        opener.open(request, timeout=5).read()
    except OSError as exc:
        print("O monitor não respondeu em %s (%s); ele já pode ter sido encerrado." % (url, exc))
        return 1
    print("Pedido de encerramento enviado ao monitor em %s." % url)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="netmon", description="%s — monitor de rede local para macOS e Windows"
                                     % APP_NAME)
    parser.add_argument("--port", type=int, default=None, help="porta HTTP local (padrão: 8765)")
    parser.add_argument("--no-browser", action="store_true", help="não abrir o navegador ao iniciar")
    parser.add_argument("--data-dir", default=None, help="pasta do banco e dos logs (padrão: ./data)")
    parser.add_argument("--verbose", action="store_true", help="log detalhado")
    parser.add_argument("--check", action="store_true", help="faz uma medição única no terminal e sai")
    parser.add_argument("--stop", action="store_true", help="encerra o monitor que está rodando com esta pasta de dados")
    parser.add_argument("--version", action="version", version="%s %s" % (APP_NAME, __version__))
    args = parser.parse_args(argv)

    if sys.version_info < (3, 9):
        print("É necessário Python 3.9 ou mais recente (encontrado: %s)." % sys.version.split()[0], file=sys.stderr)
        return 1
    if not osinfo.supported():
        print("Aviso: este monitor foi feito para macOS e Windows; neste sistema parte das leituras não funciona.",
              file=sys.stderr)
    if args.check:
        return self_check()
    if args.stop:
        return stop_running(args.data_dir)

    from .app import DEFAULT_PORT, App
    app = App(data_dir=args.data_dir, port=args.port or DEFAULT_PORT,
              open_browser=not args.no_browser, verbose=args.verbose)
    code = app.run()
    if code and os.environ.get("NETMON_HOLD") == "1":
        # Aberto pelo iniciador do Windows numa janela própria: sem esta pausa a janela
        # fecharia antes de dar para ler o motivo da falha.
        try:
            input("\nPressione Enter para fechar esta janela.")
        except (EOFError, OSError, KeyboardInterrupt):
            pass
    return code


if __name__ == "__main__":
    sys.exit(main())

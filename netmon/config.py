"""Configurações: valores padrão, validação e persistência.

As configurações ficam em um único documento JSON na tabela ``settings``.
Tudo que chega da interface passa por ``validate`` — valores fora da faixa são
recusados com uma mensagem em português, nunca aplicados silenciosamente.
"""

import copy
import ipaddress
import json
import re
import threading
from typing import Any, Callable, Dict, List

DEFAULTS: Dict[str, Any] = {
    "monitor": {
        "autostart": True,
        "ping_interval_s": 2,
        "ping_timeout_ms": 1000,
        "window_s": 60,
        "include_gateway": True,
        "ping_targets": [
            {"name": "Cloudflare", "host": "1.1.1.1", "enabled": True},
            {"name": "Google", "host": "8.8.8.8", "enabled": True},
            {"name": "Quad9", "host": "9.9.9.9", "enabled": True},
        ],
        "dns_interval_s": 30,
        "dns_hostnames": ["www.google.com", "www.cloudflare.com", "www.apple.com", "www.wikipedia.org"],
        "dns_reference_resolvers": [
            {"name": "Cloudflare", "host": "1.1.1.1", "enabled": True},
            {"name": "Google", "host": "8.8.8.8", "enabled": True},
        ],
        "http_interval_s": 60,
        "http_targets": [
            {"name": "Google", "url": "https://www.google.com/generate_204", "enabled": True},
            {"name": "Cloudflare", "url": "https://www.cloudflare.com/cdn-cgi/trace", "enabled": True},
            {"name": "Apple", "url": "https://www.apple.com/library/test/success.html", "enabled": True},
            {"name": "GitHub", "url": "https://github.com/robots.txt", "enabled": True},
        ],
    },
    "thresholds": {
        "latency_warn_ms": 100,
        "latency_crit_ms": 250,
        "jitter_warn_ms": 30,
        "loss_warn_pct": 2.0,
        "loss_crit_pct": 10.0,
        "dns_warn_ms": 200,
        "offline_after_failures": 3,
    },
    "speedtest": {
        "engine": "cloudflare",
        "auto_enabled": True,
        "auto_interval_min": 720,     # cada teste transfere centenas de MB; duas vezes ao dia por padrão
        "duration_s": 6,
        "connections": 4,
        "plan_download_mbps": None,
        "plan_upload_mbps": None,
        "min_expected_pct": 80,
    },
    "alerts": {
        "enabled": True,
        "macos_notifications": True,
        "sound": False,
        "cooldown_min": 10,
        "sustain_s": 20,
        "types": {
            "offline": True,
            "online": True,
            "latency": True,
            "loss": True,
            "jitter": True,
            "dns": True,
            "speed": True,
        },
    },
    "retention": {
        "raw_hours": 48,
        "history_days": 30,
    },
    "devices": {
        "scan_on_start": True,
        "auto_scan_min": 0,
    },
}

_HOST_RE = re.compile(
    r"^(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$"
)
_URL_RE = re.compile(r"^https?://[A-Za-z0-9.-]+(:\d{1,5})?(/[^\s]*)?$")


class ConfigError(ValueError):
    """Valor de configuração inválido (mensagem pronta para a interface)."""


def is_ipv4(text: str) -> bool:
    try:
        return isinstance(ipaddress.ip_address(text), ipaddress.IPv4Address)
    except ValueError:
        return False


def _int(lo: int, hi: int, label: str) -> Callable[[Any], int]:
    def check(v: Any) -> int:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or int(v) != v:
            raise ConfigError("%s deve ser um número inteiro." % label)
        v = int(v)
        if not lo <= v <= hi:
            raise ConfigError("%s deve estar entre %d e %d." % (label, lo, hi))
        return v
    return check


def _num(lo: float, hi: float, label: str) -> Callable[[Any], float]:
    def check(v: Any) -> float:
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ConfigError("%s deve ser um número." % label)
        if not lo <= v <= hi:
            raise ConfigError("%s deve estar entre %g e %g." % (label, lo, hi))
        return float(v)
    return check


def _opt_num(lo: float, hi: float, label: str) -> Callable[[Any], Any]:
    inner = _num(lo, hi, label)

    def check(v: Any) -> Any:
        if v is None or v == "":
            return None
        return inner(v)
    return check


def _bool(label: str) -> Callable[[Any], bool]:
    def check(v: Any) -> bool:
        if not isinstance(v, bool):
            raise ConfigError("%s deve ser verdadeiro ou falso." % label)
        return v
    return check


def _choice(options: List[str], label: str) -> Callable[[Any], str]:
    def check(v: Any) -> str:
        if v not in options:
            raise ConfigError("%s deve ser um de: %s." % (label, ", ".join(options)))
        return v
    return check


def _name(v: Any, fallback: str) -> str:
    name = str(v or "").strip()[:40]
    return name or fallback


def _host_targets(label: str, ipv4_only: bool = False, max_items: int = 8, min_enabled: int = 0):
    def check(v: Any) -> List[dict]:
        if not isinstance(v, list):
            raise ConfigError("%s deve ser uma lista." % label)
        if len(v) > max_items:
            raise ConfigError("%s aceita no máximo %d itens." % (label, max_items))
        out, seen = [], set()
        for item in v:
            if not isinstance(item, dict):
                raise ConfigError("%s: item inválido." % label)
            host = str(item.get("host", "")).strip().lower()
            if ipv4_only and not is_ipv4(host):
                raise ConfigError("%s: “%s” não é um endereço IPv4." % (label, host))
            if not (is_ipv4(host) or _HOST_RE.match(host)):
                raise ConfigError("%s: “%s” não é um IPv4 nem um nome de host válido." % (label, host))
            if host in seen:
                raise ConfigError("%s: “%s” está repetido." % (label, host))
            seen.add(host)
            out.append({"name": _name(item.get("name"), host), "host": host,
                        "enabled": bool(item.get("enabled", True))})
        if sum(1 for t in out if t["enabled"]) < min_enabled:
            raise ConfigError("%s precisa de pelo menos %d servidor ativo." % (label, min_enabled))
        return out
    return check


def _http_targets(v: Any) -> List[dict]:
    if not isinstance(v, list):
        raise ConfigError("Serviços monitorados deve ser uma lista.")
    if len(v) > 10:
        raise ConfigError("Serviços monitorados aceita no máximo 10 itens.")
    out, seen = [], set()
    for item in v:
        if not isinstance(item, dict):
            raise ConfigError("Serviços monitorados: item inválido.")
        url = str(item.get("url", "")).strip()
        if not _URL_RE.match(url):
            raise ConfigError("Serviços monitorados: “%s” não é uma URL http(s) válida." % url)
        if url in seen:
            raise ConfigError("Serviços monitorados: “%s” está repetida." % url)
        seen.add(url)
        out.append({"name": _name(item.get("name"), url), "url": url,
                    "enabled": bool(item.get("enabled", True))})
    return out


def _hostnames(v: Any) -> List[str]:
    if not isinstance(v, list) or not v:
        raise ConfigError("Informe pelo menos um nome para os testes de DNS.")
    if len(v) > 12:
        raise ConfigError("Nomes para teste de DNS: no máximo 12.")
    out = []
    for item in v:
        host = str(item).strip().lower().rstrip(".")
        if is_ipv4(host) or not _HOST_RE.match(host) or "." not in host:
            raise ConfigError("“%s” não é um nome de domínio válido." % host)
        if host not in out:
            out.append(host)
    return out


SCHEMA: Dict[str, Callable[[Any], Any]] = {
    "monitor.autostart": _bool("Início automático do monitoramento"),
    "monitor.ping_interval_s": _int(1, 60, "Intervalo de ping (s)"),
    "monitor.ping_timeout_ms": _int(200, 5000, "Tempo limite do ping (ms)"),
    "monitor.window_s": _int(10, 600, "Janela de cálculo (s)"),
    "monitor.include_gateway": _bool("Monitorar o roteador"),
    "monitor.ping_targets": _host_targets("Servidores de ping", min_enabled=1),
    "monitor.dns_interval_s": _int(5, 3600, "Intervalo de DNS (s)"),
    "monitor.dns_hostnames": _hostnames,
    "monitor.dns_reference_resolvers": _host_targets("Resolvedores de referência", ipv4_only=True, max_items=4),
    "monitor.http_interval_s": _int(10, 3600, "Intervalo de serviços (s)"),
    "monitor.http_targets": _http_targets,
    "thresholds.latency_warn_ms": _int(10, 5000, "Limite de latência (ms)"),
    "thresholds.latency_crit_ms": _int(20, 10000, "Latência crítica (ms)"),
    "thresholds.jitter_warn_ms": _int(1, 2000, "Limite de jitter (ms)"),
    "thresholds.loss_warn_pct": _num(0.1, 100, "Limite de perda de pacotes (%)"),
    "thresholds.loss_crit_pct": _num(0.5, 100, "Perda de pacotes crítica (%)"),
    "thresholds.dns_warn_ms": _int(10, 5000, "Limite de tempo do DNS (ms)"),
    "thresholds.offline_after_failures": _int(2, 30, "Falhas seguidas para considerar offline"),
    "speedtest.engine": _choice(["cloudflare", "apple"], "Motor do teste de velocidade"),
    "speedtest.auto_enabled": _bool("Teste de velocidade automático"),
    "speedtest.auto_interval_min": _int(15, 10080, "Frequência do teste de velocidade (min)"),
    "speedtest.duration_s": _int(4, 20, "Duração de cada fase do teste (s)"),
    "speedtest.connections": _int(1, 8, "Conexões paralelas do teste"),
    "speedtest.plan_download_mbps": _opt_num(0.1, 100000, "Download contratado (Mbps)"),
    "speedtest.plan_upload_mbps": _opt_num(0.1, 100000, "Upload contratado (Mbps)"),
    "speedtest.min_expected_pct": _int(10, 100, "Percentual mínimo esperado do plano"),
    "alerts.enabled": _bool("Alertas"),
    "alerts.macos_notifications": _bool("Notificações do sistema"),
    "alerts.sound": _bool("Som nas notificações"),
    "alerts.cooldown_min": _int(1, 1440, "Intervalo mínimo entre alertas iguais (min)"),
    "alerts.sustain_s": _int(0, 600, "Tempo de persistência antes de alertar (s)"),
    "alerts.types.offline": _bool("Alerta de queda"),
    "alerts.types.online": _bool("Alerta de retorno"),
    "alerts.types.latency": _bool("Alerta de latência"),
    "alerts.types.loss": _bool("Alerta de perda de pacotes"),
    "alerts.types.jitter": _bool("Alerta de jitter"),
    "alerts.types.dns": _bool("Alerta de DNS"),
    "alerts.types.speed": _bool("Alerta de velocidade abaixo do esperado"),
    "retention.raw_hours": _int(2, 168, "Retenção das amostras brutas (h)"),
    "retention.history_days": _int(1, 365, "Retenção do histórico (dias)"),
    "devices.scan_on_start": _bool("Buscar dispositivos ao iniciar"),
    "devices.auto_scan_min": _int(0, 1440, "Busca automática de dispositivos (min)"),
}


def _get(tree: dict, path: str) -> Any:
    node: Any = tree
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            raise KeyError(path)
        node = node[part]
    return node


def _set(tree: dict, path: str, value: Any) -> None:
    parts = path.split(".")
    node = tree
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    node[parts[-1]] = value


def _flatten(tree: dict, prefix: str = "") -> Dict[str, Any]:
    """Achata um dict aninhado em {"a.b": valor}, parando nas folhas do SCHEMA."""
    out: Dict[str, Any] = {}
    for key, value in tree.items():
        path = prefix + key
        if path in SCHEMA:
            out[path] = value
        elif isinstance(value, dict):
            out.update(_flatten(value, path + "."))
        else:
            out[path] = value
    return out


def validate(patch: dict, base: dict = None) -> dict:
    """Aplica ``patch`` sobre ``base`` (ou os padrões) e devolve o documento validado."""
    result = copy.deepcopy(base if base is not None else DEFAULTS)
    if not isinstance(patch, dict):
        raise ConfigError("Formato de configuração inválido.")
    for path, value in _flatten(patch).items():
        checker = SCHEMA.get(path)
        if checker is None:
            raise ConfigError("Configuração desconhecida: %s." % path)
        _set(result, path, checker(value))
    th = result["thresholds"]
    if th["latency_crit_ms"] <= th["latency_warn_ms"]:
        raise ConfigError("A latência crítica deve ser maior que o limite de latência.")
    if th["loss_crit_pct"] <= th["loss_warn_pct"]:
        raise ConfigError("A perda crítica deve ser maior que o limite de perda.")
    return result


def merge_stored(stored: dict) -> dict:
    """Combina o que está salvo com os padrões, descartando o que ficou inválido.

    Usado na inicialização: uma chave antiga ou corrompida nunca impede o
    aplicativo de abrir — ela volta ao valor padrão.
    """
    result = copy.deepcopy(DEFAULTS)
    if not isinstance(stored, dict):
        return result
    for path, value in _flatten(stored).items():
        checker = SCHEMA.get(path)
        if checker is None:
            continue
        try:
            _set(result, path, checker(value))
        except ConfigError:
            continue
    try:
        return validate({}, result)
    except ConfigError:
        result["thresholds"] = copy.deepcopy(DEFAULTS["thresholds"])
        return result


class Settings:
    """Acesso thread-safe às configurações, com persistência e observadores."""

    def __init__(self, storage=None):
        self._storage = storage
        self._lock = threading.RLock()
        self._listeners: List[Callable[[dict], None]] = []
        stored = None
        if storage is not None:
            raw = storage.get_setting("settings")
            if raw:
                try:
                    stored = json.loads(raw)
                except ValueError:
                    stored = None
        self._data = merge_stored(stored) if stored else copy.deepcopy(DEFAULTS)

    @property
    def data(self) -> dict:
        with self._lock:
            return copy.deepcopy(self._data)

    def get(self, path: str) -> Any:
        with self._lock:
            return copy.deepcopy(_get(self._data, path))

    def update(self, patch: dict) -> dict:
        with self._lock:
            new = validate(patch, self._data)
            self._data = new
            self._persist()
            snapshot = copy.deepcopy(new)
        self._notify(snapshot)
        return snapshot

    def reset(self) -> dict:
        with self._lock:
            self._data = copy.deepcopy(DEFAULTS)
            self._persist()
            snapshot = copy.deepcopy(self._data)
        self._notify(snapshot)
        return snapshot

    def subscribe(self, callback: Callable[[dict], None]) -> None:
        self._listeners.append(callback)

    def _persist(self) -> None:
        if self._storage is not None:
            self._storage.set_setting("settings", json.dumps(self._data, ensure_ascii=False))

    def _notify(self, snapshot: dict) -> None:
        for callback in list(self._listeners):
            try:
                callback(snapshot)
            except Exception:  # um observador com defeito não pode travar o salvamento
                import logging
                logging.getLogger(__name__).exception("Falha ao aplicar nova configuração")

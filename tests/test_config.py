import copy
import json
import unittest

from netmon import config
from netmon.config import ConfigError, DEFAULTS, Settings

from .helpers import TempDbCase


class Validation(unittest.TestCase):
    def test_empty_patch_gives_defaults(self):
        self.assertEqual(config.validate({}), DEFAULTS)

    def test_nested_patch_changes_only_what_was_sent(self):
        result = config.validate({"monitor": {"ping_interval_s": 5}, "thresholds": {"latency_warn_ms": 80}})
        self.assertEqual(result["monitor"]["ping_interval_s"], 5)
        self.assertEqual(result["thresholds"]["latency_warn_ms"], 80)
        self.assertEqual(result["monitor"]["window_s"], DEFAULTS["monitor"]["window_s"])
        self.assertEqual(DEFAULTS["monitor"]["ping_interval_s"], 2, "os padrões não podem ser alterados")

    def test_out_of_range_is_refused_with_a_readable_message(self):
        with self.assertRaises(ConfigError) as ctx:
            config.validate({"monitor": {"ping_interval_s": 0}})
        self.assertIn("entre 1 e 60", str(ctx.exception))

    def test_wrong_types_are_refused(self):
        for patch in ({"monitor": {"ping_interval_s": "2"}}, {"monitor": {"ping_interval_s": True}},
                      {"monitor": {"ping_interval_s": 2.5}}, {"alerts": {"enabled": "sim"}},
                      {"speedtest": {"engine": "ookla"}}, "texto"):
            with self.assertRaises(ConfigError, msg=repr(patch)):
                config.validate(patch)

    def test_unknown_key_is_refused(self):
        with self.assertRaises(ConfigError) as ctx:
            config.validate({"monitor": {"modo_turbo": True}})
        self.assertIn("desconhecida", str(ctx.exception))

    def test_critical_limits_must_exceed_warning_limits(self):
        with self.assertRaises(ConfigError):
            config.validate({"thresholds": {"latency_warn_ms": 300}})          # crítico padrão: 250
        with self.assertRaises(ConfigError):
            config.validate({"thresholds": {"loss_warn_pct": 10.0}})
        config.validate({"thresholds": {"latency_warn_ms": 300, "latency_crit_ms": 600}})

    def test_ping_targets(self):
        ok = config.validate({"monitor": {"ping_targets": [{"name": " DNS ", "host": "9.9.9.9"},
                                                            {"host": "Example.COM", "enabled": False}]}})
        self.assertEqual(ok["monitor"]["ping_targets"],
                         [{"name": "DNS", "host": "9.9.9.9", "enabled": True},
                          {"name": "example.com", "host": "example.com", "enabled": False}])
        bad = (
            [{"host": "1.1.1.1", "enabled": False}],                      # nenhum ativo
            [{"host": "1.1.1.1"}, {"host": "1.1.1.1"}],                   # repetido
            [{"host": "não é host"}],
            [{"host": "1.1.1.%d" % i} for i in range(9)],                 # mais de 8
            "1.1.1.1",
        )
        for targets in bad:
            with self.assertRaises(ConfigError, msg=repr(targets)):
                config.validate({"monitor": {"ping_targets": targets}})

    def test_reference_resolvers_must_be_ipv4(self):
        with self.assertRaises(ConfigError):
            config.validate({"monitor": {"dns_reference_resolvers": [{"host": "dns.google"}]}})

    def test_http_targets_and_dns_names(self):
        with self.assertRaises(ConfigError):
            config.validate({"monitor": {"http_targets": [{"url": "ftp://example.com"}]}})
        with self.assertRaises(ConfigError):
            config.validate({"monitor": {"dns_hostnames": []}})
        with self.assertRaises(ConfigError):
            config.validate({"monitor": {"dns_hostnames": ["localhost"]}})
        ok = config.validate({"monitor": {"dns_hostnames": ["WWW.Example.com.", "www.example.com"]}})
        self.assertEqual(ok["monitor"]["dns_hostnames"], ["www.example.com"])

    def test_plan_speed_is_optional(self):
        self.assertIsNone(config.validate({"speedtest": {"plan_download_mbps": ""}})["speedtest"]["plan_download_mbps"])
        self.assertEqual(config.validate({"speedtest": {"plan_download_mbps": 500}})["speedtest"]["plan_download_mbps"], 500.0)
        with self.assertRaises(ConfigError):
            config.validate({"speedtest": {"plan_download_mbps": -1}})


class StoredSettings(unittest.TestCase):
    def test_corrupt_values_fall_back_to_defaults_without_blocking_startup(self):
        stored = copy.deepcopy(DEFAULTS)
        stored["monitor"]["ping_interval_s"] = 9999          # inválido → padrão
        stored["monitor"]["window_s"] = 120                  # válido → mantido
        stored["chave_antiga"] = {"x": 1}                    # desconhecida → ignorada
        merged = config.merge_stored(stored)
        self.assertEqual(merged["monitor"]["ping_interval_s"], 2)
        self.assertEqual(merged["monitor"]["window_s"], 120)
        self.assertNotIn("chave_antiga", merged)

    def test_inconsistent_thresholds_are_reset(self):
        stored = {"thresholds": {"latency_warn_ms": 500, "latency_crit_ms": 100}}
        self.assertEqual(config.merge_stored(stored)["thresholds"], DEFAULTS["thresholds"])

    def test_garbage_document(self):
        self.assertEqual(config.merge_stored("lixo"), DEFAULTS)


class Persistence(TempDbCase):
    def test_update_is_saved_and_reloaded(self):
        seen = []
        self.settings.subscribe(seen.append)
        self.settings.update({"monitor": {"ping_interval_s": 4}})
        self.assertEqual(seen[0]["monitor"]["ping_interval_s"], 4)
        self.reopen()
        self.assertEqual(self.settings.get("monitor.ping_interval_s"), 4)

    def test_rejected_update_changes_nothing(self):
        with self.assertRaises(ConfigError):
            self.settings.update({"monitor": {"ping_interval_s": 4, "window_s": 1}})
        self.assertEqual(self.settings.get("monitor.ping_interval_s"), 2)
        self.assertIsNone(self.storage.get_setting("settings"))

    def test_reset_restores_defaults(self):
        self.settings.update({"alerts": {"cooldown_min": 30}})
        self.settings.reset()
        self.assertEqual(self.settings.data, DEFAULTS)

    def test_returned_data_is_a_copy(self):
        self.settings.data["monitor"]["ping_interval_s"] = 99
        self.settings.get("monitor.ping_targets").clear()
        self.assertEqual(self.settings.get("monitor.ping_interval_s"), 2)
        self.assertEqual(len(self.settings.get("monitor.ping_targets")), 3)

    def test_unreadable_saved_document_does_not_break_startup(self):
        self.storage.set_setting("settings", "{isto não é json")
        self.assertEqual(Settings(self.storage).data, DEFAULTS)
        self.storage.set_setting("settings", json.dumps({"monitor": {"window_s": 90}}))
        self.assertEqual(Settings(self.storage).get("monitor.window_s"), 90)


if __name__ == "__main__":
    unittest.main()

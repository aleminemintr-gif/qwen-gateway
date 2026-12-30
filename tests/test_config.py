import json
import os
import tempfile
import unittest

from gateway.config import ConfigError, load_config

BASE = {
    "admin_token": "admin-token-0123456789",
    "backends": [{"name": "primary", "base_url": "https://example.test/v1", "api_key": "k", "model": "qwen"}],
}


def write(config):
    handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
    json.dump(config, handle)
    handle.close()
    return handle.name


class ConfigTests(unittest.TestCase):
    def test_minimal_config_and_defaults(self):
        cfg = load_config(write(BASE), env={})
        self.assertEqual(cfg.port, 8080)
        self.assertEqual(cfg.limits.requests_per_day, 200)
        self.assertEqual(cfg.backends[0].base_url, "https://example.test/v1")
        self.assertTrue(cfg.demo_backend)

    def test_environment_overrides_file(self):
        cfg = load_config(write(BASE), env={"PORT": "9999", "ADMIN_TOKEN": "another-token-1234", "DB_PATH": "/tmp/x.db"})
        self.assertEqual(cfg.port, 9999)
        self.assertEqual(cfg.admin_token, "another-token-1234")
        self.assertEqual(cfg.db_path, "/tmp/x.db")

    def test_missing_admin_token_is_refused(self):
        with self.assertRaises(ConfigError):
            load_config(write({"backends": BASE["backends"]}), env={})

    def test_short_admin_token_is_refused(self):
        with self.assertRaises(ConfigError):
            load_config(write({**BASE, "admin_token": "short"}), env={})

    def test_backend_without_base_url_is_refused(self):
        with self.assertRaises(ConfigError):
            load_config(write({**BASE, "backends": [{"name": "x"}]}), env={})

    def test_duplicate_backend_names_are_refused(self):
        dup = [BASE["backends"][0], dict(BASE["backends"][0])]
        with self.assertRaises(ConfigError):
            load_config(write({**BASE, "backends": dup}), env={})

    def test_no_backend_and_no_demo_is_refused(self):
        with self.assertRaises(ConfigError):
            load_config(write({**BASE, "backends": []}), env={"GATEWAY_DISABLE_DEMO": "1"})

    def test_missing_file_is_reported(self):
        with self.assertRaises(ConfigError):
            load_config("/nonexistent/config.json", env={})

    def test_public_dict_hides_keys(self):
        cfg = load_config(write(BASE), env={})
        public = cfg.public_dict()
        self.assertTrue(public["backends"][0]["has_key"])
        self.assertNotIn("api_key", public["backends"][0])
        self.assertNotIn("admin_token", public)

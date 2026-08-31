import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from amazon_ads_analysis.config import ConfigError, ConfigStore, EnvSecretStore, FileSecretStore


class ConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.home = Path(self.temporary.name) / "config"
        self.store = ConfigStore(self.home)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def connection(self, backend: str = "env") -> dict:
        value = {
            "client_id": "amzn1.application-oa2-client.EXAMPLE",
            "oauth_region": "FE",
            "regions": ["FE"],
            "redirect_uri": "http://localhost:8765/callback",
            "secret_backend": backend,
            "created_at": "2026-08-31T00:00:00+00:00",
        }
        if backend == "env":
            value.update(
                {
                    "client_secret_env": "TEST_AMAZON_CLIENT_SECRET",
                    "refresh_token_env": "TEST_AMAZON_REFRESH_TOKEN",
                }
            )
        return value

    def test_config_and_file_secrets_are_private(self) -> None:
        self.store.add_connection("primary", self.connection("file"))
        secrets = FileSecretStore(self.home, allow_file_store=True)
        secrets.set("primary", "client_secret", "client-secret-value")
        secrets.set("primary", "refresh_token", "refresh-token-value")
        self.assertEqual(secrets.get("primary", "refresh_token"), "refresh-token-value")
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(self.home.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(self.store.path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE((self.home / "credentials.json").stat().st_mode), 0o600)
        config_text = self.store.path.read_text(encoding="utf-8")
        self.assertNotIn("client-secret-value", config_text)
        self.assertNotIn("refresh-token-value", config_text)

    def test_file_secret_backend_requires_explicit_opt_in(self) -> None:
        with self.assertRaises(ConfigError):
            FileSecretStore(self.home, allow_file_store=False)

    def test_env_backend_reads_only_named_variables(self) -> None:
        connection = self.connection("env")
        environment = {
            "TEST_AMAZON_CLIENT_SECRET": "client-secret-value",
            "TEST_AMAZON_REFRESH_TOKEN": "refresh-token-value",
        }
        old = {key: os.environ.get(key) for key in environment}
        os.environ.update(environment)
        try:
            secrets = EnvSecretStore(connection)
            self.assertEqual(secrets.get("primary", "client_secret"), "client-secret-value")
            self.assertEqual(secrets.get("primary", "refresh_token"), "refresh-token-value")
        finally:
            for key, value in old.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def test_unknown_or_inline_secret_fields_are_rejected(self) -> None:
        self.store.add_connection("primary", self.connection())
        raw = json.loads(self.store.path.read_text(encoding="utf-8"))
        raw["connections"]["primary"]["client_secret"] = "must-not-be-inline"
        self.store.path.write_text(json.dumps(raw), encoding="utf-8")
        if os.name == "posix":
            self.store.path.chmod(0o600)
        with self.assertRaises(ConfigError):
            self.store.load()

    def test_redirect_uri_rejects_lookalike_loopback_host(self) -> None:
        connection = self.connection()
        connection["redirect_uri"] = "http://localhost.evil.example/callback"
        with self.assertRaises(ConfigError):
            self.store.add_connection("primary", connection)

    @unittest.skipUnless(hasattr(os, "symlink"), "symlinks unavailable")
    def test_symlinked_config_is_rejected(self) -> None:
        target = self.home / "target.json"
        target.write_text("{}", encoding="utf-8")
        if os.name == "posix":
            target.chmod(0o600)
        link = self.home / "linked.json"
        link.symlink_to(target)
        from amazon_ads_analysis.config import read_private_json

        with self.assertRaises(ConfigError):
            read_private_json(link, {})

    @unittest.skipUnless(hasattr(os, "symlink"), "symlinks unavailable")
    def test_symlinked_config_directory_is_rejected(self) -> None:
        real = Path(self.temporary.name) / "real-home"
        real.mkdir(mode=0o700)
        link = Path(self.temporary.name) / "linked-home"
        link.symlink_to(real, target_is_directory=True)
        with self.assertRaises(ConfigError):
            ConfigStore(link)


if __name__ == "__main__":
    unittest.main()

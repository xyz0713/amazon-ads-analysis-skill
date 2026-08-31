import argparse
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from amazon_ads_analysis.cli import _mask_selector, build_parser, main
from amazon_ads_analysis.config import ConfigStore


class CliTests(unittest.TestCase):
    def test_group_selectors_are_masked_by_default_helper(self):
        self.assertEqual(_mask_selector("agency:1234567890"), "agency:***7890")

    def test_secret_values_have_no_command_line_options(self):
        help_text = build_parser().format_help()
        self.assertNotIn("--client-secret", help_text)
        self.assertNotIn("--refresh-token", help_text)

        parser = build_parser()
        with self.assertRaises(SystemExit):
            parser.parse_args(
                [
                    "connections", "add", "--name", "x", "--client-id", "public",
                    "--client-secret", "must-not-be-accepted",
                ]
            )

    def test_env_connection_setup_stores_names_not_values(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = StringIO()
            with redirect_stdout(output):
                exit_code = main(
                    [
                        "--config-home", temporary,
                        "connections", "add",
                        "--name", "agency",
                        "--client-id", "public-client-id",
                        "--secret-backend", "env",
                        "--client-secret-env", "SYNTHETIC_CLIENT_SECRET",
                        "--refresh-token-env", "SYNTHETIC_REFRESH_TOKEN",
                    ]
                )
            self.assertEqual(exit_code, 0)
            config = json.loads((Path(temporary) / "config.json").read_text(encoding="utf-8"))
            serialized = json.dumps(config)
            self.assertIn("SYNTHETIC_CLIENT_SECRET", serialized)
            self.assertNotIn("actual-secret-value", serialized)

    def test_multi_account_plan_is_dry_and_masks_profiles(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = ConfigStore(Path(temporary))
            store.add_connection(
                "agency",
                {
                    "client_id": "public-client-id",
                    "oauth_region": "FE",
                    "regions": ["FE"],
                    "redirect_uri": "http://localhost:8765/callback",
                    "secret_backend": "env",
                    "client_secret_env": "SYNTHETIC_CLIENT_SECRET",
                    "refresh_token_env": "SYNTHETIC_REFRESH_TOKEN",
                    "created_at": "2026-08-31T00:00:00+00:00",
                },
            )
            accounts = []
            for profile in ("1111111111", "2222222222"):
                accounts.append(
                    {
                        "profileId": profile,
                        "region": "FE",
                        "countryCode": "JP",
                        "currencyCode": "JPY",
                        "timezone": "Asia/Tokyo",
                        "accountInfo": {"name": "Synthetic Account"},
                        "bindings": [{"connection": "agency", "region": "FE", "sources": ["profiles"]}],
                        "lastSeenAt": "2026-08-31T00:00:00+00:00",
                    }
                )
            store.save_accounts(accounts, [])
            output = StringIO()
            with redirect_stdout(output):
                exit_code = main(
                    [
                        "--config-home", temporary,
                        "reports", "plan",
                        "--preset", "sp-campaigns",
                        "--all",
                        "--start-date", "2026-07-01",
                        "--end-date", "2026-08-31",
                    ]
                )
            self.assertEqual(exit_code, 0)
            plan = output.getvalue()
            self.assertIn("2 account(s) × 2 period chunk(s) = 4 report job(s)", plan)
            self.assertIn("***1111", plan)
            self.assertNotIn("1111111111", plan)

    def test_account_sync_continues_after_one_connection_configuration_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = ConfigStore(Path(temporary))
            for name in ("bad", "good"):
                store.add_connection(
                    name,
                    {
                        "client_id": "public-client-id",
                        "oauth_region": "FE",
                        "regions": ["FE"],
                        "redirect_uri": "http://localhost:8765/callback",
                        "secret_backend": "env",
                        "client_secret_env": f"SYNTHETIC_{name.upper()}_CLIENT_SECRET",
                        "refresh_token_env": f"SYNTHETIC_{name.upper()}_REFRESH_TOKEN",
                        "created_at": "2026-08-31T00:00:00+00:00",
                    },
                )

            synthetic_account = {
                "profileId": "2222222222",
                "region": "FE",
                "countryCode": "JP",
                "currencyCode": "JPY",
                "timezone": "Asia/Tokyo",
                "accountInfo": {"name": "Synthetic Account"},
                "bindings": [{"connection": "good", "region": "FE", "sources": ["profiles"]}],
                "lastSeenAt": "2026-08-31T00:00:00+00:00",
            }

            def fake_client(config_store, connection, region, allow_file):
                if connection == "bad":
                    from amazon_ads_analysis.config import ConfigError

                    raise ConfigError("Synthetic missing credential.")
                return object()

            def fake_discovery(connection, clients):
                if connection == "good":
                    return [synthetic_account], [], {("FE", "profiles"), ("FE", "managerAccounts")}
                return [], [], set()

            output = StringIO()
            with patch("amazon_ads_analysis.cli._client_for", side_effect=fake_client), patch(
                "amazon_ads_analysis.cli.discover_connection_accounts", side_effect=fake_discovery
            ), redirect_stdout(output):
                exit_code = main(["--config-home", temporary, "accounts", "sync"])

            self.assertEqual(exit_code, 3)
            cache = store.load_accounts()
            self.assertEqual([item["profileId"] for item in cache["accounts"]], ["2222222222"])
            self.assertEqual(cache["failures"][0]["connection"], "bad")


if __name__ == "__main__":
    unittest.main()

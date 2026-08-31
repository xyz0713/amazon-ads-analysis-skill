import unittest

from amazon_ads_analysis.accounts import merge_accounts, remove_refreshed_bindings, select_accounts


class AccountTests(unittest.TestCase):
    def test_overlapping_profiles_are_deduplicated_with_multiple_bindings(self):
        raw = [
            {
                "profileId": "1234567890",
                "region": "FE",
                "countryCode": "JP",
                "currencyCode": "JPY",
                "timezone": "Asia/Tokyo",
                "accountInfo": {"name": "Synthetic A"},
                "bindings": [{"connection": "one", "region": "FE", "sources": ["profiles"]}],
            },
            {
                "profileId": "1234567890",
                "region": "FE",
                "countryCode": None,
                "currencyCode": None,
                "timezone": None,
                "accountInfo": {"name": None},
                "bindings": [{"connection": "two", "region": "FE", "sources": ["managerAccounts"]}],
            },
        ]
        merged = merge_accounts(raw)
        self.assertEqual(len(merged), 1)
        self.assertEqual([item["connection"] for item in merged[0]["bindings"]], ["one", "two"])
        cache = {"accounts": merged}
        selected = select_accounts(cache, ["one:1234567890", "two:1234567890"])
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0].connection, "two")

    def test_profile_ids_remain_strings(self):
        merged = merge_accounts(
            [
                {
                    "profileId": "000123",
                    "region": "NA",
                    "accountInfo": {},
                    "bindings": [{"connection": "one", "region": "NA", "sources": ["profiles"]}],
                }
            ]
        )
        self.assertEqual(merged[0]["profileId"], "000123")

    def test_successful_scope_replaces_stale_binding_but_failed_scope_is_retained(self):
        cached = [
            {
                "profileId": "123",
                "region": "FE",
                "accountInfo": {},
                "bindings": [
                    {
                        "connection": "one",
                        "region": "FE",
                        "sources": ["profiles", "managerAccounts"],
                    }
                ],
            }
        ]
        preserved = remove_refreshed_bindings(cached, "one", {("FE", "profiles")})
        self.assertEqual(preserved[0]["bindings"][0]["sources"], ["managerAccounts"])
        removed = remove_refreshed_bindings(cached, "one", {("FE", "profiles"), ("FE", "managerAccounts")})
        self.assertEqual(removed, [])


if __name__ == "__main__":
    unittest.main()

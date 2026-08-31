import gzip
import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from amazon_ads_analysis.analysis import analyze_manifest
from amazon_ads_analysis.reporting import PRESETS, read_report_rows, split_date_range, validate_spec, write_report_file


class ReportingAnalysisTests(unittest.TestCase):
    def test_date_ranges_split_into_inclusive_31_day_chunks(self):
        chunks = split_date_range("2026-07-01", "2026-08-31")
        self.assertEqual(
            [(chunk.start_date, chunk.end_date) for chunk in chunks],
            [("2026-07-01", "2026-07-31"), ("2026-08-01", "2026-08-31")],
        )

    def test_sp_placement_uses_both_campaign_groupings(self):
        self.assertEqual(PRESETS["sp-placement"]["groupBy"], ["campaign", "campaignPlacement"])

    def test_custom_spec_rejects_multiple_sales_windows(self):
        with self.assertRaisesRegex(ValueError, "multiple sales attribution"):
            validate_spec(
                {
                    "adProduct": "SPONSORED_PRODUCTS",
                    "reportTypeId": "customReport",
                    "groupBy": ["campaign"],
                    "columns": ["campaignId", "cost", "sales7d", "sales30d"],
                    "timeUnit": "SUMMARY",
                    "format": "GZIP_JSON",
                }
            )

    def test_custom_spec_rejects_cross_family_attribution_mismatch(self):
        with self.assertRaisesRegex(ValueError, "inconsistent attribution windows"):
            validate_spec(
                {
                    "adProduct": "SPONSORED_PRODUCTS",
                    "reportTypeId": "customReport",
                    "groupBy": ["campaign"],
                    "columns": ["campaignId", "cost", "sales30d", "purchases7d"],
                    "timeUnit": "SUMMARY",
                    "format": "GZIP_JSON",
                    "attribution": "30d",
                }
            )

    def test_custom_spec_rejects_declared_attribution_mismatch(self):
        with self.assertRaisesRegex(ValueError, "Declared attribution"):
            validate_spec(
                {
                    "adProduct": "SPONSORED_PRODUCTS",
                    "reportTypeId": "customReport",
                    "groupBy": ["campaign"],
                    "columns": ["campaignId", "cost", "sales30d", "purchases30d"],
                    "timeUnit": "SUMMARY",
                    "format": "GZIP_JSON",
                    "attribution": "14d",
                }
            )

    def test_analysis_separates_currencies_and_uses_weighted_ratios(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            jpy_rows = [
                {"campaignId": "1", "impressions": 100, "clicks": 10, "cost": "1000", "sales14d": "5000", "purchases14d": 2},
                {"campaignId": "2", "impressions": 10, "clicks": 1, "cost": "100", "sales14d": "0", "purchases14d": 0},
            ]
            usd_rows = [
                {"campaignId": "3", "impressions": 200, "clicks": 20, "cost": "20", "sales14d": "100", "purchases14d": 4},
            ]
            jpy_file = write_report_file(root, "jpy-report", gzip.compress(json.dumps(jpy_rows).encode()))
            usd_file = write_report_file(root, "usd-report", gzip.compress(json.dumps(usd_rows).encode()))
            spec = {"adProduct": "SPONSORED_PRODUCTS", "reportTypeId": "spCampaigns"}
            results = [
                self.result("one", "111111", "JPY", jpy_file.name, spec),
                self.result("two", "222222", "USD", usd_file.name, spec),
            ]
            manifest = {
                "schemaVersion": 1,
                "requestedPeriod": {"startDate": "2026-08-01", "endDate": "2026-08-31"},
                "results": results,
            }
            manifest_path = root / "manifest.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            analysis = analyze_manifest(
                manifest,
                manifest_path,
                zero_sales_min_spend=Decimal("50"),
            )
            self.assertEqual(len(analysis["cohorts"]), 2)
            jpy = next(item for item in analysis["cohorts"] if item["currencyBucket"] == "JPY")
            self.assertEqual(jpy["metrics"]["ctr"], "0.100000")
            self.assertEqual(jpy["metrics"]["spend"], "1100")
            self.assertEqual(len(analysis["zeroSalesCandidates"]), 1)
            serialized = json.dumps(analysis)
            self.assertNotIn("111111", serialized)
            self.assertIn("***1111", serialized)

    def test_invalid_gzip_is_rejected_with_safe_validation_error(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "bad.json.gz"
            path.write_bytes(b"\x1f\x8bnot-valid-gzip")
            with self.assertRaisesRegex(ValueError, "invalid gzip"):
                read_report_rows(path)

    def test_report_writer_rejects_path_like_ids(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaises(ValueError):
                write_report_file(Path(temporary), "../escape", b"data")

    def test_missing_sales_column_is_unknown_not_zero_sales(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = [{"campaignId": "1", "impressions": 100, "clicks": 10, "cost": "50"}]
            report_file = write_report_file(root, "missing-sales", gzip.compress(json.dumps(rows).encode()))
            spec = {"adProduct": "SPONSORED_PRODUCTS", "reportTypeId": "customReport"}
            result = self.result("one", "111111", "JPY", report_file.name, spec)
            manifest = {"schemaVersion": 1, "results": [result]}
            manifest_path = root / "manifest.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            analysis = analyze_manifest(manifest, manifest_path, zero_sales_min_spend=Decimal("1"))
            self.assertIsNone(analysis["cohorts"][0]["metrics"]["sales"])
            self.assertIsNone(analysis["cohorts"][0]["metrics"]["roas"])
            self.assertEqual(analysis["zeroSalesCandidates"], [])

    def test_30_day_custom_sales_columns_are_aggregated(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = [{"campaignId": "1", "cost": "25", "sales30d": "100", "purchases30d": 2}]
            report_file = write_report_file(root, "window-30d", gzip.compress(json.dumps(rows).encode()))
            spec = {"adProduct": "SPONSORED_PRODUCTS", "reportTypeId": "customReport"}
            result = self.result("one", "111111", "JPY", report_file.name, spec)
            result["attribution"] = "30d"
            manifest = {"schemaVersion": 1, "results": [result]}
            manifest_path = root / "manifest.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            analysis = analyze_manifest(manifest, manifest_path)
            metrics = analysis["cohorts"][0]["metrics"]
            self.assertEqual(metrics["sales"], "100")
            self.assertEqual(metrics["orders"], "2")
            self.assertEqual(metrics["roas"], "4.000000")

    @staticmethod
    def result(connection, profile_id, currency, filename, spec):
        return {
            "status": "ok",
            "connection": connection,
            "account": {
                "profileId": profile_id,
                "region": "FE" if currency == "JPY" else "NA",
                "countryCode": "JP" if currency == "JPY" else "US",
                "currencyCode": currency,
                "timezone": "Asia/Tokyo" if currency == "JPY" else "America/Los_Angeles",
                "accountInfo": {"name": "Synthetic Account"},
            },
            "period": {"startDate": "2026-08-01", "endDate": "2026-08-31"},
            "spec": spec,
            "attribution": "14d",
            "file": filename,
        }


if __name__ == "__main__":
    unittest.main()

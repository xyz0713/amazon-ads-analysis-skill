from __future__ import annotations

import hashlib
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterable, Mapping

from .accounts import mask_profile_id
from .config import utc_now
from .reporting import read_report_rows, report_files


@dataclass
class Totals:
    impressions: Decimal = Decimal(0)
    clicks: Decimal = Decimal(0)
    spend: Decimal = Decimal(0)
    sales: Decimal = Decimal(0)
    orders: Decimal = Decimal(0)
    units: Decimal = Decimal(0)
    rows: int = 0
    impressions_present: bool = False
    clicks_present: bool = False
    spend_present: bool = False
    sales_present: bool = False
    orders_present: bool = False
    units_present: bool = False

    def add_row(self, row: Mapping[str, Any]) -> None:
        impressions, present = _metric(row, ("impressions",))
        self.impressions += impressions
        self.impressions_present |= present
        clicks, present = _metric(row, ("clicks",))
        self.clicks += clicks
        self.clicks_present |= present
        spend, present = _metric(row, ("cost", "spend"))
        self.spend += spend
        self.spend_present |= present
        sales, present = _window_metric(row, ("sales",))
        self.sales += sales
        self.sales_present |= present
        orders, present = _window_metric(row, ("purchases", "orders"))
        self.orders += orders
        self.orders_present |= present
        units, present = _window_metric(row, ("unitsSoldClicks", "unitsSold"))
        self.units += units
        self.units_present |= present
        self.rows += 1

    def as_dict(self) -> dict[str, Any]:
        return {
            "rows": self.rows,
            "impressions": _number(self.impressions) if self.impressions_present else None,
            "clicks": _number(self.clicks) if self.clicks_present else None,
            "spend": _number(self.spend) if self.spend_present else None,
            "sales": _number(self.sales) if self.sales_present else None,
            "orders": _number(self.orders) if self.orders_present else None,
            "units": _number(self.units) if self.units_present else None,
            "ctr": _ratio(self.clicks, self.impressions)
            if self.clicks_present and self.impressions_present
            else None,
            "cpc": _ratio(self.spend, self.clicks)
            if self.spend_present and self.clicks_present
            else None,
            "cvr": _ratio(self.orders, self.clicks)
            if self.orders_present and self.clicks_present
            else None,
            "acos": _ratio(self.spend, self.sales)
            if self.spend_present and self.sales_present
            else None,
            "roas": _ratio(self.sales, self.spend)
            if self.sales_present and self.spend_present
            else None,
        }


def _decimal(value: Any) -> Decimal:
    if value in (None, ""):
        return Decimal(0)
    if isinstance(value, bool):
        raise ValueError("Boolean values are not valid metrics.")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Report contains a non-numeric metric.") from exc
    if not number.is_finite() or number < 0:
        raise ValueError("Report contains a negative or non-finite metric.")
    return number


def _metric(row: Mapping[str, Any], keys: Iterable[str]) -> tuple[Decimal, bool]:
    for key in keys:
        if key in row:
            return _decimal(row[key]), True
    return Decimal(0), False


def _window_metric(row: Mapping[str, Any], prefixes: Iterable[str]) -> tuple[Decimal, bool]:
    for prefix in prefixes:
        if prefix in row:
            return _decimal(row[prefix]), True
        candidates = sorted(
            key
            for key in row
            if key.startswith(prefix)
            and key[len(prefix):].removesuffix("d").isdigit()
            and key.endswith("d")
        )
        if candidates:
            return _decimal(row[candidates[0]]), True
    return Decimal(0), False


def _number(value: Decimal) -> str:
    return format(value.normalize() if value else Decimal(0), "f")


def _ratio(numerator: Decimal, denominator: Decimal) -> str | None:
    if denominator == 0:
        return None
    return format((numerator / denominator).quantize(Decimal("0.000001")), "f")


def _entity_key(row: Mapping[str, Any]) -> tuple[str, ...]:
    values = []
    for key in (
        "campaignId", "adGroupId", "keywordId", "targetingId", "advertisedAsin",
        "searchTerm", "placementClassification",
    ):
        value = row.get(key)
        if value not in (None, ""):
            values.append(f"{key}={value}")
    return tuple(values) or ("aggregate",)


def _safe_account_label(result: Mapping[str, Any], show_profile_ids: bool) -> dict[str, Any]:
    account = result.get("account", {})
    profile_id = str(account.get("profileId", ""))
    connection = str(result.get("connection", ""))
    label = profile_id if show_profile_ids else mask_profile_id(profile_id)
    return {
        "selector": f"{connection}:{label}",
        "profileKey": hashlib.sha256(f"{account.get('region')}:{profile_id}".encode("utf-8")).hexdigest()[:12],
        "region": account.get("region"),
        "countryCode": account.get("countryCode"),
        "currencyCode": account.get("currencyCode"),
        "timezone": account.get("timezone"),
        "accountName": account.get("accountInfo", {}).get("name") if isinstance(account.get("accountInfo"), dict) else None,
    }


def analyze_manifest(
    manifest: Mapping[str, Any],
    manifest_path: Path,
    *,
    zero_sales_min_spend: Decimal = Decimal(0),
    show_profile_ids: bool = False,
) -> dict[str, Any]:
    results = manifest.get("results")
    if not isinstance(results, list):
        raise ValueError("Manifest results must be a list.")

    manifest_dir = manifest_path.resolve().parent
    cohort_totals: dict[tuple[str, str, str, str], Totals] = defaultdict(Totals)
    account_totals: dict[tuple[str, str, str, str, str], Totals] = defaultdict(Totals)
    entity_totals: dict[tuple[str, str, str, str, str, tuple[str, ...]], Totals] = defaultdict(Totals)
    account_labels: dict[tuple[str, str], dict[str, Any]] = {}

    for result, report_path in report_files(manifest_dir, results):
        account = result.get("account", {})
        profile_id = str(account.get("profileId", ""))
        connection = str(result.get("connection", ""))
        region = str(account.get("region", ""))
        currency = account.get("currencyCode")
        # Unknown currency is isolated per account so monetary totals cannot be mixed accidentally.
        profile_key = hashlib.sha256(f"{region}:{profile_id}".encode("utf-8")).hexdigest()[:12]
        currency_bucket = str(currency) if currency else f"UNKNOWN:{region}:{profile_key}"
        spec = result.get("spec", {})
        ad_product = str(spec.get("adProduct", "unknown"))
        report_type = str(spec.get("reportTypeId", "unknown"))
        attribution = str(result.get("attribution", "unspecified"))
        cohort_key = (currency_bucket, ad_product, report_type, attribution)
        account_key = (connection, profile_id, ad_product, report_type, attribution)
        account_labels[(connection, profile_id)] = _safe_account_label(result, show_profile_ids)
        rows = read_report_rows(report_path)
        for row in rows:
            cohort_totals[cohort_key].add_row(row)
            account_totals[account_key].add_row(row)
            entity_totals[(*account_key, _entity_key(row))].add_row(row)

    cohorts = []
    for (currency, ad_product, report_type, attribution), totals in sorted(cohort_totals.items()):
        cohorts.append(
            {
                "currencyBucket": currency,
                "adProduct": ad_product,
                "reportTypeId": report_type,
                "attribution": attribution,
                "metrics": totals.as_dict(),
            }
        )

    accounts = []
    for (connection, profile_id, ad_product, report_type, attribution), totals in sorted(account_totals.items()):
        accounts.append(
            {
                "account": account_labels[(connection, profile_id)],
                "adProduct": ad_product,
                "reportTypeId": report_type,
                "attribution": attribution,
                "metrics": totals.as_dict(),
            }
        )

    zero_sales = []
    for key, totals in sorted(entity_totals.items(), key=lambda item: item[1].spend, reverse=True):
        connection, profile_id, ad_product, report_type, attribution, entity = key
        if (
            totals.sales_present
            and totals.spend_present
            and totals.sales == 0
            and totals.spend >= zero_sales_min_spend
            and totals.spend > 0
        ):
            zero_sales.append(
                {
                    "account": account_labels[(connection, profile_id)],
                    "adProduct": ad_product,
                    "reportTypeId": report_type,
                    "attribution": attribution,
                    "entity": list(entity),
                    "metrics": totals.as_dict(),
                }
            )

    status_counts: dict[str, int] = defaultdict(int)
    failures = []
    for result in results:
        status = str(result.get("status", "unknown"))
        status_counts[status] += 1
        if status not in {"ok", "no_data"}:
            failures.append(
                {
                    "account": _safe_account_label(result, show_profile_ids),
                    "status": status,
                    "error": result.get("error"),
                    "period": result.get("period"),
                    "reportTypeId": result.get("spec", {}).get("reportTypeId") if isinstance(result.get("spec"), dict) else None,
                }
            )

    return {
        "schemaVersion": 1,
        "generatedAt": utc_now(),
        "sourceManifest": str(manifest_path),
        "requestedPeriod": manifest.get("requestedPeriod"),
        "statusCounts": dict(sorted(status_counts.items())),
        "cohorts": cohorts,
        "accounts": accounts,
        "zeroSalesCandidates": zero_sales,
        "failures": failures,
        "limitations": [
            "Monetary metrics are never combined across currency buckets.",
            "Unknown currencies are isolated per profile.",
            "Daily dates use each profile's marketplace timezone.",
            "Attribution windows and report types remain separate.",
            "Recommendations require business context and are not causal conclusions.",
        ],
    }

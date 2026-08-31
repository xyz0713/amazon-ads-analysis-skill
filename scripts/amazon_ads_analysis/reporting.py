from __future__ import annotations

import gzip
import io
import json
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping, Protocol

from .api import AmazonAdsClient, ApiError


MAX_COMPRESSED_BYTES = 67_108_864
MAX_DECOMPRESSED_BYTES = 268_435_456
MAX_ROWS = 1_000_000


PRESETS: dict[str, dict[str, Any]] = {
    "sp-campaigns": {
        "adProduct": "SPONSORED_PRODUCTS",
        "reportTypeId": "spCampaigns",
        "groupBy": ["campaign"],
        "columns": [
            "date", "campaignId", "campaignName", "campaignStatus", "campaignBudgetCurrencyCode",
            "impressions", "clicks", "cost", "sales14d", "purchases14d", "unitsSoldClicks14d",
        ],
        "timeUnit": "DAILY",
        "format": "GZIP_JSON",
        "attribution": "14d",
    },
    "sp-targeting": {
        "adProduct": "SPONSORED_PRODUCTS",
        "reportTypeId": "spTargeting",
        "groupBy": ["targeting"],
        "columns": [
            "date", "campaignId", "campaignName", "adGroupId", "adGroupName", "keywordId",
            "targeting", "keywordType", "matchType", "impressions", "clicks", "cost",
            "sales14d", "purchases14d", "unitsSoldClicks14d",
        ],
        "timeUnit": "DAILY",
        "format": "GZIP_JSON",
        "attribution": "14d",
    },
    "sp-search-terms": {
        "adProduct": "SPONSORED_PRODUCTS",
        "reportTypeId": "spSearchTerm",
        "groupBy": ["searchTerm"],
        "columns": [
            "date", "campaignId", "campaignName", "adGroupId", "adGroupName", "keywordId",
            "keyword", "searchTerm", "matchType", "impressions", "clicks", "cost",
            "sales14d", "purchases14d", "unitsSoldClicks14d",
        ],
        "timeUnit": "DAILY",
        "format": "GZIP_JSON",
        "attribution": "14d",
    },
    "sp-placement": {
        "adProduct": "SPONSORED_PRODUCTS",
        "reportTypeId": "spCampaigns",
        "groupBy": ["campaign", "campaignPlacement"],
        "columns": [
            "startDate", "endDate", "campaignId", "campaignName", "placementClassification",
            "impressions", "clicks", "cost", "sales14d", "purchases14d",
        ],
        "timeUnit": "SUMMARY",
        "format": "GZIP_JSON",
        "attribution": "14d",
    },
    "sb-campaigns": {
        "adProduct": "SPONSORED_BRANDS",
        "reportTypeId": "sbCampaigns",
        "groupBy": ["campaign"],
        "columns": [
            "date", "campaignId", "campaignName", "impressions", "clicks", "cost",
            "sales", "purchases", "unitsSold",
        ],
        "timeUnit": "DAILY",
        "format": "GZIP_JSON",
        "attribution": "provider_default",
    },
    "sb-targeting": {
        "adProduct": "SPONSORED_BRANDS",
        "reportTypeId": "sbTargeting",
        "groupBy": ["targeting"],
        "columns": [
            "date", "campaignId", "campaignName", "adGroupId", "adGroupName", "keywordId",
            "keywordText", "matchType", "impressions", "clicks", "cost", "sales", "purchases", "unitsSold",
        ],
        "timeUnit": "DAILY",
        "format": "GZIP_JSON",
        "attribution": "provider_default",
    },
    "sb-placement": {
        "adProduct": "SPONSORED_BRANDS",
        "reportTypeId": "sbCampaignPlacement",
        "groupBy": ["campaignPlacement"],
        "columns": [
            "startDate", "endDate", "campaignId", "campaignName", "placementClassification",
            "impressions", "clicks", "cost", "sales", "purchases", "unitsSold",
        ],
        "timeUnit": "SUMMARY",
        "format": "GZIP_JSON",
        "attribution": "provider_default",
    },
    "sd-campaigns": {
        "adProduct": "SPONSORED_DISPLAY",
        "reportTypeId": "sdCampaigns",
        "groupBy": ["campaign"],
        "columns": [
            "date", "campaignId", "campaignName", "impressions", "clicks", "cost",
            "sales", "purchases", "unitsSold",
        ],
        "timeUnit": "DAILY",
        "format": "GZIP_JSON",
        "attribution": "provider_default",
    },
    "sd-targeting": {
        "adProduct": "SPONSORED_DISPLAY",
        "reportTypeId": "sdTargeting",
        "groupBy": ["targeting"],
        "columns": [
            "date", "campaignId", "campaignName", "adGroupId", "adGroupName", "targetingId",
            "targetingExpression", "impressions", "clicks", "cost", "sales", "purchases", "unitsSold",
        ],
        "timeUnit": "DAILY",
        "format": "GZIP_JSON",
        "attribution": "provider_default",
    },
}

_IDENTIFIER = re.compile(r"\A[a-zA-Z][a-zA-Z0-9]{0,127}\Z")


class ReportBackend(Protocol):
    def collect(
        self,
        profile_id: str,
        request_body: Mapping[str, Any],
        *,
        timeout_seconds: int,
    ) -> tuple[str, bytes]: ...


class ReportingV3Backend:
    def __init__(self, client: AmazonAdsClient) -> None:
        self.client = client

    def collect(
        self,
        profile_id: str,
        request_body: Mapping[str, Any],
        *,
        timeout_seconds: int,
    ) -> tuple[str, bytes]:
        created = self.client.create_report(profile_id, request_body)
        report_id = str(created["reportId"])
        status = self.client.wait_for_report(profile_id, report_id, timeout_seconds=timeout_seconds)
        location = status.get("url") or status.get("location")
        if not isinstance(location, str):
            raise ApiError("Completed report did not include a download URL.", category="report_failed")
        return report_id, self.client.download_report(location, max_bytes=MAX_COMPRESSED_BYTES)


@dataclass(frozen=True)
class DateChunk:
    start_date: str
    end_date: str


def split_date_range(start_date: str, end_date: str, maximum_days: int = 31) -> list[DateChunk]:
    try:
        start = date.fromisoformat(start_date)
        end = date.fromisoformat(end_date)
    except ValueError as exc:
        raise ValueError("Dates must use YYYY-MM-DD format.") from exc
    if end < start:
        raise ValueError("end-date must not be before start-date.")
    chunks: list[DateChunk] = []
    cursor = start
    while cursor <= end:
        chunk_end = min(end, cursor + timedelta(days=maximum_days - 1))
        chunks.append(DateChunk(cursor.isoformat(), chunk_end.isoformat()))
        cursor = chunk_end + timedelta(days=1)
    return chunks


def load_spec(preset: str | None, spec_path: Path | None) -> dict[str, Any]:
    if (preset is None) == (spec_path is None):
        raise ValueError("Choose exactly one of --preset or --spec.")
    if preset is not None:
        if preset not in PRESETS:
            raise ValueError(f"Unknown report preset: {preset}")
        return dict(PRESETS[preset])
    try:
        value = json.loads(spec_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("Custom report specification must be valid JSON.") from exc
    if not isinstance(value, dict):
        raise ValueError("Custom report specification must be a JSON object.")
    return value


def validate_spec(spec: Mapping[str, Any]) -> dict[str, Any]:
    allowed = {"adProduct", "reportTypeId", "groupBy", "columns", "timeUnit", "format", "filters", "attribution"}
    unknown = set(spec) - allowed
    if unknown:
        raise ValueError(f"Unknown report specification field(s): {', '.join(sorted(unknown))}")
    result = dict(spec)
    if result.get("adProduct") not in {"SPONSORED_PRODUCTS", "SPONSORED_BRANDS", "SPONSORED_DISPLAY"}:
        raise ValueError("Unsupported adProduct.")
    report_type = result.get("reportTypeId")
    if not isinstance(report_type, str) or not _IDENTIFIER.fullmatch(report_type):
        raise ValueError("Invalid reportTypeId.")
    for field in ("groupBy", "columns"):
        values = result.get(field)
        if not isinstance(values, list) or not values or not all(isinstance(v, str) and _IDENTIFIER.fullmatch(v) for v in values):
            raise ValueError(f"{field} must be a non-empty list of API identifiers.")
        result[field] = list(dict.fromkeys(values))
    conversion_windows: set[str] = set()
    for family, prefixes in {
        "sales": ("sales",),
        "orders": ("purchases", "orders"),
        "units": ("unitsSoldClicks", "unitsSold"),
    }.items():
        matches = []
        for column in result["columns"]:
            for prefix in prefixes:
                suffix = column[len(prefix):] if column.startswith(prefix) else ""
                if column == prefix or (suffix.endswith("d") and suffix[:-1].isdigit()):
                    matches.append(column)
                    conversion_windows.add("provider_default" if column == prefix else suffix)
                    break
        if len(matches) > 1:
            raise ValueError(
                f"Custom report columns contain multiple {family} attribution fields; choose exactly one."
            )
    if len(conversion_windows) > 1:
        raise ValueError(
            "Conversion metric columns use inconsistent attribution windows; use one window across sales, orders, and units."
        )
    if result.get("timeUnit") not in {"DAILY", "SUMMARY"}:
        raise ValueError("timeUnit must be DAILY or SUMMARY.")
    if result.get("format") != "GZIP_JSON":
        raise ValueError("Only GZIP_JSON report format is supported.")
    filters = result.get("filters")
    if filters is not None:
        if not isinstance(filters, list):
            raise ValueError("filters must be a list.")
        cleaned_filters = []
        for item in filters:
            if not isinstance(item, dict) or set(item) != {"field", "values"}:
                raise ValueError("Each filter must contain only field and values.")
            field = item.get("field")
            values = item.get("values")
            if not isinstance(field, str) or not _IDENTIFIER.fullmatch(field):
                raise ValueError("Filter field is invalid.")
            if not isinstance(values, list) or not values or not all(isinstance(v, str) and len(v) <= 128 for v in values):
                raise ValueError("Filter values must be a non-empty list of short strings.")
            cleaned_filters.append({"field": field, "values": values})
        result["filters"] = cleaned_filters
    declared_attribution = result.pop("attribution", None)
    derived_attribution = next(iter(conversion_windows), None)
    if declared_attribution is not None and (
        not isinstance(declared_attribution, str) or len(declared_attribution) > 64
    ):
        raise ValueError("attribution must be a short string when provided.")
    if (
        declared_attribution is not None
        and derived_attribution is not None
        and declared_attribution != derived_attribution
    ):
        raise ValueError("Declared attribution does not match the conversion metric columns.")
    result["_attribution"] = declared_attribution or derived_attribution or "unspecified"
    return result


def create_request_body(spec: Mapping[str, Any], chunk: DateChunk, label: str) -> dict[str, Any]:
    configuration = {key: value for key, value in spec.items() if not key.startswith("_")}
    safe_label = re.sub(r"[^a-zA-Z0-9._-]+", "-", label)[:64]
    return {
        "name": f"amazon-ads-analysis-{safe_label}-{chunk.start_date}-{chunk.end_date}",
        "startDate": chunk.start_date,
        "endDate": chunk.end_date,
        "configuration": configuration,
    }


def write_report_file(output_dir: Path, report_id: str, content: bytes) -> Path:
    if re.fullmatch(r"[a-zA-Z0-9-]{1,128}", report_id) is None:
        raise ValueError("Report ID is unsafe for a local filename.")
    if output_dir.exists() and output_dir.is_symlink():
        raise ValueError("Refusing a symlinked report output directory.")
    output_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name == "posix":
        output_dir.chmod(0o700)
    destination = output_dir / f"report-{report_id}.json.gz"
    if destination.exists():
        raise FileExistsError(f"Refusing to overwrite existing report file: {destination}")
    descriptor, temporary = tempfile.mkstemp(prefix=".report-", dir=output_dir)
    temporary_path = Path(temporary)
    try:
        if os.name == "posix":
            os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, destination)
        if os.name == "posix":
            destination.chmod(0o600)
    except Exception:
        temporary_path.unlink(missing_ok=True)
        raise
    return destination


def read_report_rows(path: Path) -> list[dict[str, Any]]:
    try:
        compressed_size = path.stat().st_size
    except OSError as exc:
        raise ValueError(f"Could not read report file: {path}") from exc
    if compressed_size > MAX_COMPRESSED_BYTES:
        raise ValueError("Report file exceeds the compressed byte limit.")
    raw = path.read_bytes()
    try:
        if raw.startswith(b"\x1f\x8b"):
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
                decoded = stream.read(MAX_DECOMPRESSED_BYTES + 1)
        else:
            decoded = raw
    except OSError as exc:
        raise ValueError("Report file contains invalid gzip data.") from exc
    if len(decoded) > MAX_DECOMPRESSED_BYTES:
        raise ValueError("Report file exceeds the decompressed byte limit.")
    try:
        text = decoded.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("Report file is not valid UTF-8.") from exc
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        rows = []
        for line in text.splitlines():
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError("Report file contains invalid JSON.") from exc
            rows.append(item)
    else:
        if isinstance(value, list):
            rows = value
        elif isinstance(value, dict):
            rows = next((value[key] for key in ("rows", "data", "records") if isinstance(value.get(key), list)), None)
            if rows is None:
                raise ValueError("Report JSON object does not contain a supported row list.")
        else:
            raise ValueError("Report document must contain JSON rows.")
    if len(rows) > MAX_ROWS:
        raise ValueError("Report row count exceeds the configured limit.")
    if not all(isinstance(row, dict) for row in rows):
        raise ValueError("Report contains a non-object row.")
    return rows


def report_files(manifest_dir: Path, results: Iterable[Mapping[str, Any]]) -> Iterable[tuple[Mapping[str, Any], Path]]:
    for result in results:
        if result.get("status") not in {"ok", "no_data"}:
            continue
        relative = result.get("file")
        if not isinstance(relative, str):
            continue
        path = (manifest_dir / relative).resolve()
        if manifest_dir.resolve() not in path.parents:
            raise ValueError("Manifest report path escapes its directory.")
        yield result, path

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from .api import AmazonAdsClient, safe_error_record
from .config import ConfigError, utc_now


@dataclass(frozen=True)
class SelectedAccount:
    account: dict[str, Any]
    connection: str
    region: str

    @property
    def profile_id(self) -> str:
        return str(self.account["profileId"])

    @property
    def selector(self) -> str:
        return f"{self.connection}:{self.profile_id}"


def _profile_account(profile: Mapping[str, Any], connection: str, region: str) -> dict[str, Any]:
    profile_id = str(profile.get("profileId", ""))
    if not profile_id.isdigit():
        raise ConfigError("Amazon profiles response contained an invalid profileId.")
    info = profile.get("accountInfo") if isinstance(profile.get("accountInfo"), dict) else {}
    return {
        "profileId": profile_id,
        "region": region,
        "countryCode": _optional_string(profile.get("countryCode")),
        "currencyCode": _optional_string(profile.get("currencyCode")),
        "timezone": _optional_string(profile.get("timezone")),
        "accountInfo": {
            "id": _optional_string(info.get("id")),
            "name": _optional_string(info.get("name")),
            "type": _optional_string(info.get("type")),
            "marketplaceStringId": _optional_string(info.get("marketplaceStringId")),
        },
        "bindings": [{"connection": connection, "region": region, "sources": ["profiles"]}],
        "lastSeenAt": utc_now(),
    }


def _manager_linked_account(linked: Mapping[str, Any], connection: str, region: str) -> dict[str, Any]:
    profile_id = str(linked.get("profileId", ""))
    if not profile_id.isdigit():
        raise ConfigError("Amazon manager account response contained an invalid profileId.")
    return {
        "profileId": profile_id,
        "region": region,
        "countryCode": None,
        "currencyCode": None,
        "timezone": None,
        "accountInfo": {
            "id": _optional_string(linked.get("accountId")),
            "name": _optional_string(linked.get("accountName")),
            "type": _optional_string(linked.get("accountType")),
            "marketplaceStringId": _optional_string(linked.get("marketplaceId")),
        },
        "bindings": [{"connection": connection, "region": region, "sources": ["managerAccounts"]}],
        "lastSeenAt": utc_now(),
    }


def _optional_string(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def discover_connection_accounts(
    connection: str,
    clients: Mapping[str, AmazonAdsClient],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], set[tuple[str, str]]]:
    discovered: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    successful_scopes: set[tuple[str, str]] = set()
    for region, client in clients.items():
        try:
            for profile in client.list_profiles():
                discovered.append(_profile_account(profile, connection, region))
            successful_scopes.add((region, "profiles"))
        except Exception as exc:
            failures.append(
                {"connection": connection, "region": region, "operation": "profiles", **safe_error_record(exc)}
            )
        try:
            for manager in client.list_manager_accounts():
                linked_accounts = manager.get("linkedAccounts", [])
                if not isinstance(linked_accounts, list):
                    raise ConfigError("Amazon manager account response contained invalid linkedAccounts.")
                for linked in linked_accounts:
                    if isinstance(linked, dict) and linked.get("profileId") not in (None, ""):
                        discovered.append(_manager_linked_account(linked, connection, region))
            successful_scopes.add((region, "managerAccounts"))
        except Exception as exc:
            failures.append(
                {"connection": connection, "region": region, "operation": "managerAccounts", **safe_error_record(exc)}
            )
    return discovered, failures, successful_scopes


def remove_refreshed_bindings(
    accounts: Iterable[Mapping[str, Any]],
    connection: str,
    successful_scopes: set[tuple[str, str]],
) -> list[dict[str, Any]]:
    """Drop only binding sources that were successfully refreshed.

    Failed discovery scopes retain their old cache entries, while a successful empty
    response correctly removes stale access.
    """
    preserved: list[dict[str, Any]] = []
    for raw in accounts:
        account = dict(raw)
        bindings = []
        for raw_binding in raw.get("bindings", []):
            if not isinstance(raw_binding, Mapping):
                continue
            binding = dict(raw_binding)
            if binding.get("connection") != connection:
                bindings.append(binding)
                continue
            region = str(binding.get("region", ""))
            sources = [
                source
                for source in binding.get("sources", [])
                if (region, str(source)) not in successful_scopes
            ]
            if sources:
                binding["sources"] = sources
                bindings.append(binding)
        if bindings:
            account["bindings"] = bindings
            preserved.append(account)
    return preserved


def remove_connection_bindings(
    accounts: Iterable[Mapping[str, Any]], connection: str
) -> list[dict[str, Any]]:
    preserved: list[dict[str, Any]] = []
    for raw in accounts:
        account = dict(raw)
        bindings = [
            dict(binding)
            for binding in raw.get("bindings", [])
            if isinstance(binding, Mapping) and binding.get("connection") != connection
        ]
        if bindings:
            account["bindings"] = bindings
            preserved.append(account)
    return preserved


def merge_accounts(accounts: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for raw in accounts:
        profile_id = str(raw.get("profileId", ""))
        region = str(raw.get("region", ""))
        key = (region, profile_id)
        if key not in merged:
            merged[key] = {
                "profileId": profile_id,
                "region": region,
                "countryCode": raw.get("countryCode"),
                "currencyCode": raw.get("currencyCode"),
                "timezone": raw.get("timezone"),
                "accountInfo": dict(raw.get("accountInfo", {})),
                "bindings": [],
                "lastSeenAt": raw.get("lastSeenAt") or utc_now(),
            }
        current = merged[key]
        current["lastSeenAt"] = max(
            str(current.get("lastSeenAt") or ""), str(raw.get("lastSeenAt") or "")
        ) or utc_now()
        for field in ("countryCode", "currencyCode", "timezone"):
            if current.get(field) is None and raw.get(field) is not None:
                current[field] = raw[field]
        current_info = current["accountInfo"]
        raw_info = raw.get("accountInfo", {})
        if isinstance(raw_info, Mapping):
            for field in ("id", "name", "type", "marketplaceStringId"):
                if current_info.get(field) is None and raw_info.get(field) is not None:
                    current_info[field] = raw_info[field]
        existing_bindings = {
            (binding["connection"], binding["region"]): binding for binding in current["bindings"]
        }
        for binding in raw.get("bindings", []):
            if not isinstance(binding, Mapping):
                continue
            binding_key = (str(binding.get("connection")), str(binding.get("region")))
            existing = existing_bindings.get(binding_key)
            if existing is None:
                new_binding = {
                    "connection": binding_key[0],
                    "region": binding_key[1],
                    "sources": sorted(set(binding.get("sources", []))),
                }
                current["bindings"].append(new_binding)
                existing_bindings[binding_key] = new_binding
            else:
                existing["sources"] = sorted(set(existing.get("sources", [])) | set(binding.get("sources", [])))
    result = list(merged.values())
    for account in result:
        account["bindings"].sort(key=lambda item: (item["connection"], item["region"]))
    result.sort(key=lambda item: (item["region"], item["profileId"]))
    return result


def select_accounts(
    account_cache: Mapping[str, Any],
    selectors: Iterable[str],
) -> list[SelectedAccount]:
    accounts = account_cache.get("accounts", [])
    if not isinstance(accounts, list):
        raise ConfigError("Account cache is invalid.")
    by_profile = {str(account.get("profileId")): account for account in accounts if isinstance(account, dict)}
    selected: dict[tuple[str, str], SelectedAccount] = {}
    for selector in selectors:
        if ":" in selector:
            connection, profile_id = selector.split(":", 1)
        else:
            connection, profile_id = "", selector
        account = by_profile.get(profile_id)
        if account is None:
            raise ConfigError(f"Account selector is not present in the synced cache: {selector}")
        bindings = account.get("bindings", [])
        candidates = [
            binding
            for binding in bindings
            if isinstance(binding, dict) and (not connection or binding.get("connection") == connection)
        ]
        if not candidates:
            raise ConfigError(f"Connection cannot access the selected profile: {selector}")
        binding = sorted(candidates, key=lambda item: (str(item["connection"]), str(item["region"])))[0]
        key = (str(account["region"]), profile_id)
        selected[key] = SelectedAccount(
            account=dict(account),
            connection=str(binding["connection"]),
            region=str(binding["region"]),
        )
    return sorted(selected.values(), key=lambda item: (item.region, item.profile_id))


def mask_profile_id(profile_id: str) -> str:
    return f"***{profile_id[-4:]}" if len(profile_id) > 4 else "****"

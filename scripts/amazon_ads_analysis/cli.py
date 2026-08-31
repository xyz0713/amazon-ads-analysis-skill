from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import time
import urllib.parse
import webbrowser
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Iterable, Mapping

from .accounts import (
    SelectedAccount,
    discover_connection_accounts,
    mask_profile_id,
    merge_accounts,
    remove_connection_bindings,
    remove_refreshed_bindings,
    select_accounts,
)
from .analysis import analyze_manifest
from .api import AmazonAdsClient, ApiError, OAuthClient, safe_error_record
from .config import (
    ConfigError,
    ConfigStore,
    EnvSecretStore,
    FileSecretStore,
    KeyringSecretStore,
    OAUTH_ENDPOINTS,
    utc_now,
    validate_name,
    validate_regions,
    write_private_json,
)
from .reporting import (
    PRESETS,
    ReportingV3Backend,
    create_request_body,
    load_spec,
    read_report_rows,
    split_date_range,
    validate_spec,
    write_report_file,
)


EXIT_OK = 0
EXIT_INPUT = 2
EXIT_PARTIAL = 3
EXIT_ALL_FAILED = 4


class StrictArgumentParser(argparse.ArgumentParser):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)


def build_parser() -> argparse.ArgumentParser:
    parser = StrictArgumentParser(
        prog="amazon_ads.py",
        description="Read-only Amazon Ads reporting across multiple accounts.",
    )
    parser.add_argument(
        "--config-home",
        type=Path,
        help="Override the credential/config directory (secrets must remain outside the repository).",
    )
    parser.add_argument(
        "--allow-file-secret-store",
        action="store_true",
        help="Explicitly allow the POSIX mode-0600 local-file secret backend.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    connections = commands.add_parser("connections", help="Manage named OAuth connections.")
    connection_commands = connections.add_subparsers(dest="connections_command", required=True)

    connection_commands.add_parser("list", help="List connection metadata without secrets.")
    add = connection_commands.add_parser("add", help="Add a named connection; secrets are prompted interactively.")
    add.add_argument("--name", required=True)
    add.add_argument("--client-id", required=True, help="Public LwA client ID.")
    add.add_argument("--oauth-region", choices=sorted(OAUTH_ENDPOINTS), default="FE")
    add.add_argument("--regions", default="NA,EU,FE", help="Comma-separated Ads API regions.")
    add.add_argument("--redirect-uri", default="http://localhost:8765/callback")
    add.add_argument("--secret-backend", choices=("keyring", "file", "env"), default="keyring")
    add.add_argument("--client-secret-env")
    add.add_argument("--refresh-token-env")
    add.add_argument("--replace", action="store_true")

    remove = connection_commands.add_parser("remove", help="Remove a connection and its stored secrets.")
    remove.add_argument("--name", required=True)

    authorize = connection_commands.add_parser("authorize", help="Run Amazon OAuth and store a refresh token.")
    authorize.add_argument("--name", required=True)
    authorize.add_argument("--no-browser", action="store_true")
    authorize.add_argument("--timeout", type=int, default=300)

    accounts = commands.add_parser("accounts", help="Discover and group advertiser profiles.")
    account_commands = accounts.add_subparsers(dest="accounts_command", required=True)
    sync = account_commands.add_parser("sync", help="Discover profiles in each configured region.")
    sync.add_argument("--connection", action="append", help="Connection to sync; repeat as needed.")
    listing = account_commands.add_parser("list", help="List cached profiles.")
    listing.add_argument("--show-profile-ids", action="store_true")
    listing.add_argument("--json", action="store_true")

    groups = account_commands.add_parser("groups", help="Manage reusable account groups.")
    group_commands = groups.add_subparsers(dest="groups_command", required=True)
    group_set = group_commands.add_parser("set", help="Create or replace a group.")
    group_set.add_argument("--name", required=True)
    group_set.add_argument("--account", action="append", required=True)
    group_list = group_commands.add_parser("list", help="List groups.")
    group_list.add_argument("--show-profile-ids", action="store_true")
    group_remove = group_commands.add_parser("remove", help="Remove a group.")
    group_remove.add_argument("--name", required=True)

    reports = commands.add_parser("reports", help="Plan and collect Reporting v3 reports.")
    report_commands = reports.add_subparsers(dest="reports_command", required=True)
    report_commands.add_parser("presets", help="List bundled report presets.")
    for name, help_text in (("plan", "Show target accounts and jobs without API calls."), ("collect", "Collect reports and write a manifest.")):
        report = report_commands.add_parser(name, help=help_text)
        report_spec = report.add_mutually_exclusive_group(required=True)
        report_spec.add_argument("--preset", choices=sorted(PRESETS))
        report_spec.add_argument("--spec", type=Path)
        targets = report.add_mutually_exclusive_group(required=True)
        targets.add_argument("--account", action="append")
        targets.add_argument("--group")
        targets.add_argument("--all", action="store_true")
        report.add_argument("--start-date", required=True)
        report.add_argument("--end-date", required=True)
        report.add_argument("--show-profile-ids", action="store_true")
        report.add_argument("--max-accounts", type=int, default=50)
        report.add_argument("--max-jobs", type=int, default=250)
        if name == "collect":
            report.add_argument("--output-dir", type=Path, required=True)
            report.add_argument("--timeout", type=int, default=10_800)
            report.add_argument("--yes", action="store_true", help="Required with --all.")
            report.add_argument("--dry-run", action="store_true")

    analyze = commands.add_parser("analyze", help="Aggregate a collection manifest without mixing currencies.")
    analyze.add_argument("--manifest", type=Path, required=True)
    analyze.add_argument("--output", type=Path, required=True)
    analyze.add_argument("--zero-sales-min-spend", default="0")
    analyze.add_argument("--show-profile-ids", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "reports" and args.reports_command == "presets":
            return _print_presets()
        store = ConfigStore(args.config_home) if args.config_home else ConfigStore()
        if args.command == "connections":
            return _connections(args, store)
        if args.command == "accounts":
            return _accounts(args, store)
        if args.command == "reports":
            return _reports(args, store)
        if args.command == "analyze":
            return _analyze(args)
        parser.error("Unknown command")
    except (ConfigError, ApiError, ValueError, FileExistsError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_INPUT
    return EXIT_INPUT


def _connections(args: argparse.Namespace, store: ConfigStore) -> int:
    if args.connections_command == "list":
        data = store.load()
        rows = []
        for name, connection in sorted(data["connections"].items()):
            rows.append(
                {
                    "name": name,
                    "oauthRegion": connection["oauth_region"],
                    "apiRegions": connection["regions"],
                    "secretBackend": connection["secret_backend"],
                    "redirectUri": connection["redirect_uri"],
                }
            )
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return EXIT_OK
    if args.connections_command == "add":
        return _add_connection(args, store)
    if args.connections_command == "remove":
        cache = store.load_accounts()
        secret_store = store.secret_store(args.name, args.allow_file_secret_store)
        for key in ("client_secret", "refresh_token"):
            secret_store.delete(args.name, key)
        store.remove_connection(args.name)
        remaining_accounts = remove_connection_bindings(cache["accounts"], args.name)
        remaining_failures = [
            failure for failure in cache["failures"] if failure.get("connection") != args.name
        ]
        store.save_accounts(remaining_accounts, remaining_failures)
        print(f"Removed connection {args.name!r}.")
        return EXIT_OK
    if args.connections_command == "authorize":
        return _authorize(args, store)
    raise ConfigError("Unknown connections command.")


def _add_connection(args: argparse.Namespace, store: ConfigStore) -> int:
    name = validate_name(args.name, "connection name")
    regions = validate_regions([part.strip() for part in args.regions.split(",") if part.strip()])
    connection: dict[str, Any] = {
        "client_id": args.client_id.strip(),
        "oauth_region": args.oauth_region,
        "regions": regions,
        "redirect_uri": args.redirect_uri,
        "secret_backend": args.secret_backend,
        "created_at": utc_now(),
    }
    existing_connection = store.load()["connections"].get(name)
    if existing_connection is not None and not args.replace:
        raise ConfigError(f"Connection {name!r} already exists; use --replace to update it.")
    if existing_connection and existing_connection.get("secret_backend") != args.secret_backend:
        raise ConfigError("Changing secret backends requires removing and re-adding the connection.")
    if args.secret_backend == "env":
        if not args.client_secret_env or not args.refresh_token_env:
            raise ConfigError("The env backend requires --client-secret-env and --refresh-token-env.")
        connection["client_secret_env"] = args.client_secret_env
        connection["refresh_token_env"] = args.refresh_token_env
        ConfigStore._validate_connection(connection)
        EnvSecretStore(connection)
        store.add_connection(name, connection, replace=args.replace)
        print(f"Added environment-backed connection {name!r}; secret values were not read or stored.")
        return EXIT_OK

    # Validate before prompting or changing any existing secret material.
    ConfigStore._validate_connection(connection)
    if not sys.stdin.isatty():
        raise ConfigError("Interactive secret input requires a TTY. Use the env backend for non-interactive setup.")
    if args.secret_backend == "keyring":
        secret_store = KeyringSecretStore(store.home)
    else:
        secret_store = FileSecretStore(store.home, args.allow_file_secret_store)
    client_secret = getpass.getpass("Amazon LwA Client Secret: ").strip()
    if not client_secret:
        raise ConfigError("Client Secret cannot be empty.")
    refresh_token = getpass.getpass("Existing Refresh Token (leave blank to authorize next): ").strip()
    old_connection = existing_connection
    old_client_secret = secret_store.get(name, "client_secret") if old_connection else None
    old_refresh_token = secret_store.get(name, "refresh_token") if old_connection else None
    secret_store.set(name, "client_secret", client_secret)
    if refresh_token:
        secret_store.set(name, "refresh_token", refresh_token)
    try:
        store.add_connection(name, connection, replace=args.replace)
    except Exception:
        if old_connection is None:
            secret_store.delete(name, "client_secret")
            secret_store.delete(name, "refresh_token")
        else:
            if old_client_secret:
                secret_store.set(name, "client_secret", old_client_secret)
            if old_refresh_token:
                secret_store.set(name, "refresh_token", old_refresh_token)
        raise
    print(f"Added connection {name!r}. Secret values were stored outside the repository.")
    if not refresh_token:
        print(f"Next: python3 scripts/amazon_ads.py connections authorize --name {name}")
    return EXIT_OK


def _authorize(args: argparse.Namespace, store: ConfigStore) -> int:
    connection = store.connection(args.name)
    if connection["secret_backend"] == "env":
        raise ConfigError("The env backend cannot be updated by this CLI; set the refresh-token environment variable externally.")
    secret_store = store.secret_store(args.name, args.allow_file_secret_store)
    client_secret = secret_store.get(args.name, "client_secret")
    if not client_secret:
        raise ConfigError("Connection is missing its Client Secret; re-run interactive setup.")
    oauth = OAuthClient(
        client_id=connection["client_id"],
        client_secret=client_secret,
        oauth_region=connection["oauth_region"],
        redirect_uri=connection["redirect_uri"],
    )
    start = oauth.authorization_start()
    print("Open this Amazon authorization URL in a trusted browser:")
    print(start.url)
    code = _receive_oauth_code(
        connection["redirect_uri"],
        start.state,
        args.timeout,
        authorization_url=start.url,
        no_browser=args.no_browser,
    )
    refresh_token = oauth.exchange_code(code, start.code_verifier)
    secret_store.set(args.name, "refresh_token", refresh_token)
    print(f"Authorization completed for connection {args.name!r}; no token was printed.")
    return EXIT_OK


def _receive_oauth_code(
    redirect_uri: str,
    expected_state: str,
    timeout: int,
    *,
    authorization_url: str,
    no_browser: bool,
) -> str:
    parts = urllib.parse.urlsplit(redirect_uri)
    if parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1"}:
        port = parts.port or 80
        expected_path = parts.path or "/"
        result: dict[str, str] = {}

        class CallbackHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                callback = urllib.parse.urlsplit(self.path)
                query = urllib.parse.parse_qs(callback.query)
                if callback.path != expected_path:
                    self.send_response(404)
                    self.end_headers()
                    return
                result["state"] = query.get("state", [""])[0]
                result["code"] = query.get("code", [""])[0]
                result["error"] = query.get("error", [""])[0]
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"Amazon Ads authorization received. You may close this window.")

            def log_message(self, format: str, *values: Any) -> None:
                return None

        server = HTTPServer((parts.hostname, port), CallbackHandler)
        server.timeout = 1
        deadline = time.monotonic() + max(30, timeout)
        try:
            if not no_browser:
                webbrowser.open(authorization_url, new=1, autoraise=True)
            while "code" not in result and "error" not in result and time.monotonic() < deadline:
                server.handle_request()
        finally:
            server.server_close()
        if result.get("error"):
            raise ConfigError("Amazon authorization was denied or failed.")
        if not result.get("code"):
            raise ConfigError("Timed out waiting for the OAuth callback.")
        if result.get("state") != expected_state:
            raise ConfigError("OAuth state validation failed.")
        return result["code"]

    if not sys.stdin.isatty():
        raise ConfigError("A non-loopback redirect URI requires an interactive TTY for the returned URL.")
    if not no_browser:
        webbrowser.open(authorization_url, new=1, autoraise=True)
    callback_url = getpass.getpass(
        "Paste the full returned redirect URL (input is hidden; do not paste it into chat): "
    ).strip()
    callback = urllib.parse.urlsplit(callback_url)
    query = urllib.parse.parse_qs(callback.query)
    if query.get("state", [""])[0] != expected_state:
        raise ConfigError("OAuth state validation failed.")
    code = query.get("code", [""])[0]
    if not code:
        raise ConfigError("Returned redirect URL did not include an authorization code.")
    return code


def _client_for(store: ConfigStore, connection_name: str, region: str, allow_file: bool) -> AmazonAdsClient:
    connection = store.connection(connection_name)
    secrets_value = store.secrets(connection_name, allow_file)
    if region not in connection["regions"]:
        raise ConfigError(f"Connection {connection_name!r} is not enabled for region {region}.")
    return AmazonAdsClient(
        client_id=connection["client_id"],
        client_secret=secrets_value.client_secret,
        refresh_token=secrets_value.refresh_token,
        oauth_region=connection["oauth_region"],
        api_region=region,
    )


def _accounts(args: argparse.Namespace, store: ConfigStore) -> int:
    if args.accounts_command == "sync":
        config = store.load()
        names = args.connection or sorted(config["connections"])
        if not names:
            raise ConfigError("No connections are configured.")
        existing = store.load_accounts()["accounts"]
        discovered: list[dict[str, Any]] = list(existing)
        failures: list[dict[str, Any]] = []
        for name in names:
            try:
                connection = store.connection(name)
            except Exception as exc:
                failures.append(
                    {"connection": name, "region": None, "operation": "connection", **safe_error_record(exc)}
                )
                continue
            clients = {}
            for region in connection["regions"]:
                try:
                    clients[region] = _client_for(
                        store, name, region, args.allow_file_secret_store
                    )
                except Exception as exc:
                    failures.append(
                        {
                            "connection": name,
                            "region": region,
                            "operation": "connection",
                            **safe_error_record(exc),
                        }
                    )
            new_accounts, new_failures, successful_scopes = discover_connection_accounts(name, clients)
            discovered = remove_refreshed_bindings(discovered, name, successful_scopes)
            discovered.extend(new_accounts)
            failures.extend(new_failures)
        merged = merge_accounts(discovered)
        store.save_accounts(merged, failures)
        print(f"Synced {len(merged)} unique profile(s); {len(failures)} discovery operation(s) failed.")
        return EXIT_PARTIAL if failures else EXIT_OK
    if args.accounts_command == "list":
        cache = store.load_accounts()
        if args.json:
            value = cache if args.show_profile_ids else _masked_account_cache(cache)
            print(json.dumps(value, ensure_ascii=False, indent=2))
            return EXIT_OK
        for account in cache["accounts"]:
            profile = str(account["profileId"])
            profile_label = profile if args.show_profile_ids else mask_profile_id(profile)
            bindings = ",".join(binding["connection"] for binding in account.get("bindings", []))
            info = account.get("accountInfo", {})
            print(
                "\t".join(
                    [
                        profile_label,
                        str(account.get("region") or "-"),
                        str(account.get("countryCode") or "-"),
                        str(account.get("currencyCode") or "-"),
                        str(info.get("name") or "-"),
                        bindings,
                    ]
                )
            )
        if cache.get("failures"):
            print(f"warning: {len(cache['failures'])} discovery operation(s) failed", file=sys.stderr)
            return EXIT_PARTIAL
        return EXIT_OK
    if args.accounts_command == "groups":
        if args.groups_command == "set":
            select_accounts(store.load_accounts(), args.account)
            store.set_group(args.name, args.account)
            print(f"Saved group {args.name!r} with {len(set(args.account))} selector(s).")
            return EXIT_OK
        if args.groups_command == "list":
            groups = store.load()["groups"]
            if not args.show_profile_ids:
                groups = {
                    name: [_mask_selector(selector) for selector in selectors]
                    for name, selectors in groups.items()
                }
            print(json.dumps(groups, ensure_ascii=False, indent=2))
            return EXIT_OK
        if args.groups_command == "remove":
            store.remove_group(args.name)
            print(f"Removed group {args.name!r}.")
            return EXIT_OK
    raise ConfigError("Unknown accounts command.")


def _masked_account_cache(cache: Mapping[str, Any]) -> dict[str, Any]:
    result = json.loads(json.dumps(cache))
    for account in result.get("accounts", []):
        account["profileId"] = mask_profile_id(str(account.get("profileId", "")))
    return result


def _mask_selector(selector: str) -> str:
    if ":" not in selector:
        return mask_profile_id(selector)
    connection, profile_id = selector.split(":", 1)
    return f"{connection}:{mask_profile_id(profile_id)}"


def _resolve_targets(args: argparse.Namespace, store: ConfigStore) -> list[SelectedAccount]:
    cache = store.load_accounts()
    if args.all:
        selectors = []
        for account in cache["accounts"]:
            bindings = account.get("bindings", [])
            if bindings:
                selectors.append(f"{bindings[0]['connection']}:{account['profileId']}")
    elif args.group:
        groups = store.load()["groups"]
        selectors = groups.get(args.group)
        if selectors is None:
            raise ConfigError(f"Unknown account group: {args.group}")
    else:
        selectors = args.account
    selected = select_accounts(cache, selectors)
    if len(selected) > args.max_accounts:
        raise ConfigError(
            f"Selection contains {len(selected)} accounts, above --max-accounts={args.max_accounts}."
        )
    if not selected:
        raise ConfigError("No accounts were selected.")
    return selected


def _reports(args: argparse.Namespace, store: ConfigStore) -> int:
    if args.reports_command == "presets":
        return _print_presets()
    selected = _resolve_targets(args, store)
    spec = validate_spec(load_spec(args.preset, args.spec))
    chunks = split_date_range(args.start_date, args.end_date, maximum_days=31)
    job_count = len(selected) * len(chunks)
    if job_count > args.max_jobs:
        raise ConfigError(
            f"Plan contains {job_count} report jobs, above --max-jobs={args.max_jobs}. Split the request or raise the limit explicitly."
        )
    _print_plan(selected, spec, chunks, args.show_profile_ids)
    if args.reports_command == "plan" or getattr(args, "dry_run", False):
        return EXIT_OK
    if args.all and not args.yes:
        raise ConfigError("Collecting every authorized account requires --all --yes.")
    return _collect(args, store, selected, spec, chunks)


def _print_presets() -> int:
    rows = {
        name: {
            "adProduct": spec["adProduct"],
            "reportTypeId": spec["reportTypeId"],
            "groupBy": spec["groupBy"],
            "attribution": spec["attribution"],
        }
        for name, spec in sorted(PRESETS.items())
    }
    print(json.dumps(rows, ensure_ascii=False, indent=2))
    return EXIT_OK


def _print_plan(
    selected: Iterable[SelectedAccount],
    spec: Mapping[str, Any],
    chunks: Iterable[Any],
    show_profile_ids: bool,
) -> None:
    selected_list = list(selected)
    chunks_list = list(chunks)
    print(
        f"Plan: {len(selected_list)} account(s) × {len(chunks_list)} period chunk(s) "
        f"= {len(selected_list) * len(chunks_list)} report job(s); {spec['reportTypeId']}."
    )
    for account in selected_list:
        profile = account.profile_id if show_profile_ids else mask_profile_id(account.profile_id)
        metadata = account.account
        print(
            f"- {account.connection}:{profile} region={account.region} "
            f"currency={metadata.get('currencyCode') or 'unknown'} timezone={metadata.get('timezone') or 'unknown'}"
        )


def _collect(
    args: argparse.Namespace,
    store: ConfigStore,
    selected: list[SelectedAccount],
    spec: Mapping[str, Any],
    chunks: list[Any],
) -> int:
    output_dir = args.output_dir.expanduser().resolve()
    manifest_path = output_dir / "manifest.json"
    if manifest_path.exists():
        raise FileExistsError(f"Refusing to overwrite existing manifest: {manifest_path}")
    clients: dict[tuple[str, str], AmazonAdsClient] = {}
    results: list[dict[str, Any]] = []
    label = args.preset or str(spec["reportTypeId"])
    for account in selected:
        key = (account.connection, account.region)
        try:
            client = clients.get(key)
            if client is None:
                client = _client_for(store, account.connection, account.region, args.allow_file_secret_store)
                clients[key] = client
        except Exception as exc:
            for chunk in chunks:
                results.append(_failed_result(account, spec, chunk, exc))
            continue
        backend = ReportingV3Backend(client)
        for chunk in chunks:
            result = _base_result(account, spec, chunk)
            try:
                request_body = create_request_body(spec, chunk, label)
                report_id, content = backend.collect(
                    account.profile_id,
                    request_body,
                    timeout_seconds=max(60, args.timeout),
                )
                report_path = write_report_file(output_dir, report_id, content)
                row_count = len(read_report_rows(report_path))
                result.update(
                    {
                        "status": "ok" if row_count else "no_data",
                        "reportId": report_id,
                        "file": report_path.relative_to(output_dir).as_posix(),
                        "rowCount": row_count,
                    }
                )
            except Exception as exc:
                error = safe_error_record(exc)
                status = "unsupported" if error.get("http_status") == 400 else error["category"]
                result.update({"status": status, "error": error})
            results.append(result)
    manifest = {
        "schemaVersion": 1,
        "backend": "amazon-reporting-v3",
        "createdAt": utc_now(),
        "requestedPeriod": {"startDate": args.start_date, "endDate": args.end_date},
        "accountCount": len(selected),
        "jobCount": len(results),
        "results": results,
    }
    write_private_json(manifest_path, manifest)
    successes = sum(result["status"] in {"ok", "no_data"} for result in results)
    print(f"Manifest: {manifest_path}")
    print(f"Completed {successes}/{len(results)} report job(s).")
    if successes == len(results):
        return EXIT_OK
    if successes:
        return EXIT_PARTIAL
    return EXIT_ALL_FAILED


def _base_result(account: SelectedAccount, spec: Mapping[str, Any], chunk: Any) -> dict[str, Any]:
    clean_spec = {key: value for key, value in spec.items() if not key.startswith("_")}
    return {
        "connection": account.connection,
        "account": account.account,
        "period": {"startDate": chunk.start_date, "endDate": chunk.end_date},
        "spec": clean_spec,
        "attribution": spec.get("_attribution", "unspecified"),
    }


def _failed_result(account: SelectedAccount, spec: Mapping[str, Any], chunk: Any, exc: Exception) -> dict[str, Any]:
    result = _base_result(account, spec, chunk)
    error = safe_error_record(exc)
    result.update({"status": error["category"], "error": error})
    return result


def _analyze(args: argparse.Namespace) -> int:
    output_path = args.output.expanduser().resolve()
    if output_path.exists():
        raise FileExistsError(f"Refusing to overwrite existing analysis: {output_path}")
    try:
        threshold = Decimal(args.zero_sales_min_spend)
    except InvalidOperation as exc:
        raise ValueError("--zero-sales-min-spend must be numeric.") from exc
    if threshold < 0:
        raise ValueError("--zero-sales-min-spend cannot be negative.")
    try:
        manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("Manifest must be readable JSON.") from exc
    if not isinstance(manifest, dict) or manifest.get("schemaVersion") != 1:
        raise ValueError("Manifest schema is unsupported.")
    analysis = analyze_manifest(
        manifest,
        args.manifest,
        zero_sales_min_spend=threshold,
        show_profile_ids=args.show_profile_ids,
    )
    write_private_json(output_path, analysis)
    print(f"Analysis: {output_path}")
    print(json.dumps({"statusCounts": analysis["statusCounts"], "cohorts": len(analysis["cohorts"])}, indent=2))
    return EXIT_PARTIAL if analysis["failures"] else EXIT_OK

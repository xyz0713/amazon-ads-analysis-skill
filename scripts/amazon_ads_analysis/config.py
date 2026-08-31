from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import stat
import tempfile
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping


REGION_ENDPOINTS = {
    "NA": "https://advertising-api.amazon.com",
    "EU": "https://advertising-api-eu.amazon.com",
    "FE": "https://advertising-api-fe.amazon.com",
}

OAUTH_ENDPOINTS = {
    "NA": {
        "authorize": "https://www.amazon.com/ap/oa",
        "token": "https://api.amazon.com/auth/o2/token",
    },
    "EU": {
        "authorize": "https://eu.account.amazon.com/ap/oa",
        "token": "https://api.amazon.co.uk/auth/o2/token",
    },
    "FE": {
        "authorize": "https://apac.account.amazon.com/ap/oa",
        "token": "https://api.amazon.co.jp/auth/o2/token",
    },
}

_NAME_RE = re.compile(r"\A[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}\Z")
_ENV_RE = re.compile(r"\A[A-Z_][A-Z0-9_]{0,127}\Z")


class ConfigError(RuntimeError):
    pass


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def app_home() -> Path:
    override = os.environ.get("AMAZON_ADS_ANALYSIS_HOME")
    if override:
        return Path(os.path.abspath(Path(override).expanduser()))
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return Path(os.path.abspath(base / "amazon-ads-analysis"))


def validate_name(name: str, label: str = "name") -> str:
    if not _NAME_RE.fullmatch(name):
        raise ConfigError(
            f"{label} must be 1-64 characters using letters, digits, dot, underscore, or hyphen."
        )
    return name


def validate_regions(regions: list[str]) -> list[str]:
    normalized = list(dict.fromkeys(region.upper() for region in regions))
    unknown = sorted(set(normalized) - set(REGION_ENDPOINTS))
    if unknown:
        raise ConfigError(f"Unsupported Amazon Ads region(s): {', '.join(unknown)}")
    if not normalized:
        raise ConfigError("At least one Amazon Ads API region is required.")
    return normalized


def _ensure_private_dir(path: Path) -> None:
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        if current.is_symlink():
            raise ConfigError(f"Refusing symlinked configuration directory component: {current}")
    try:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.name == "posix":
            path.chmod(0o700)
    except OSError as exc:
        raise ConfigError(
            f"Could not create a private config directory at {path}. Use --config-home with a writable private path."
        ) from exc


def _assert_private_file(path: Path) -> None:
    if path.is_symlink():
        raise ConfigError(f"Refusing symlinked configuration file: {path}")
    if os.name == "posix":
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            raise ConfigError(f"Configuration file must not be accessible by group/other: {path}")


def read_private_json(path: Path, default: Mapping[str, Any]) -> dict[str, Any]:
    if not path.exists():
        return dict(default)
    _assert_private_file(path)
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags)
        with os.fdopen(descriptor, "r", encoding="utf-8") as handle:
            value = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"Could not read valid configuration JSON from {path}.") from exc
    if not isinstance(value, dict):
        raise ConfigError(f"Configuration root must be a JSON object: {path}")
    return value


def write_private_json(path: Path, value: Mapping[str, Any]) -> None:
    _ensure_private_dir(path.parent)
    if path.exists() and path.is_symlink():
        raise ConfigError(f"Refusing symlinked configuration file: {path}")
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary_path = Path(temporary)
    try:
        if os.name == "posix":
            os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
        if os.name == "posix":
            path.chmod(0o600)
    except Exception:
        try:
            temporary_path.unlink(missing_ok=True)
        finally:
            raise


@dataclass(frozen=True)
class SecretValues:
    client_secret: str
    refresh_token: str


class SecretStore:
    def get(self, connection: str, key: str) -> str | None:
        raise NotImplementedError

    def set(self, connection: str, key: str, value: str) -> None:
        raise NotImplementedError

    def delete(self, connection: str, key: str) -> None:
        raise NotImplementedError


class KeyringSecretStore(SecretStore):
    def __init__(self, home: Path) -> None:
        try:
            import keyring
        except ImportError as exc:
            raise ConfigError(
                "OS keychain support is unavailable. Install requirements.txt or explicitly choose the file/env backend."
            ) from exc
        backend = keyring.get_keyring()
        if getattr(backend, "priority", 0) <= 0:
            raise ConfigError(
                "No usable OS keychain backend was found. Configure a keyring backend or explicitly choose file/env storage."
            )
        self._keyring = keyring
        namespace = hashlib.sha256(str(home).encode("utf-8")).hexdigest()[:16]
        self._service = f"amazon-ads-analysis:{namespace}"

    def _username(self, connection: str, key: str) -> str:
        return f"{connection}:{key}"

    def get(self, connection: str, key: str) -> str | None:
        return self._keyring.get_password(self._service, self._username(connection, key))

    def set(self, connection: str, key: str, value: str) -> None:
        if not value:
            raise ConfigError("Secret values cannot be empty.")
        self._keyring.set_password(self._service, self._username(connection, key), value)

    def delete(self, connection: str, key: str) -> None:
        try:
            self._keyring.delete_password(self._service, self._username(connection, key))
        except Exception as exc:
            # Some backends raise when an entry does not exist. Do not include provider details.
            if self.get(connection, key) is not None:
                raise ConfigError("Could not remove a secret from the OS keychain.") from exc


class FileSecretStore(SecretStore):
    def __init__(self, home: Path, allow_file_store: bool) -> None:
        if not allow_file_store:
            raise ConfigError(
                "Local-file secret storage requires the explicit --allow-file-secret-store option."
            )
        if os.name != "posix":
            raise ConfigError(
                "Local-file secret storage is supported only where POSIX file permissions can be enforced."
            )
        self._path = home / "credentials.json"

    def _load(self) -> dict[str, Any]:
        data = read_private_json(self._path, {"version": 1, "connections": {}})
        if set(data) != {"version", "connections"} or data.get("version") != 1:
            raise ConfigError("Secret file has an unsupported schema.")
        if not isinstance(data.get("connections"), dict):
            raise ConfigError("Secret file connections must be an object.")
        return data

    def get(self, connection: str, key: str) -> str | None:
        value = self._load()["connections"].get(connection, {}).get(key)
        return value if isinstance(value, str) and value else None

    def set(self, connection: str, key: str, value: str) -> None:
        if not value:
            raise ConfigError("Secret values cannot be empty.")
        data = self._load()
        entry = data["connections"].setdefault(connection, {})
        entry[key] = value
        write_private_json(self._path, data)

    def delete(self, connection: str, key: str) -> None:
        data = self._load()
        entry = data["connections"].get(connection)
        if isinstance(entry, dict):
            entry.pop(key, None)
            if not entry:
                data["connections"].pop(connection, None)
            write_private_json(self._path, data)


class EnvSecretStore(SecretStore):
    def __init__(self, connection_config: Mapping[str, Any]) -> None:
        self._names = {
            "client_secret": connection_config.get("client_secret_env"),
            "refresh_token": connection_config.get("refresh_token_env"),
        }
        for key, name in self._names.items():
            if not isinstance(name, str) or not _ENV_RE.fullmatch(name):
                raise ConfigError(f"A valid environment variable name is required for {key}.")

    def get(self, connection: str, key: str) -> str | None:
        value = os.environ.get(self._names[key])
        return value if value else None

    def set(self, connection: str, key: str, value: str) -> None:
        raise ConfigError("Environment-backed secrets must be set outside this CLI.")

    def delete(self, connection: str, key: str) -> None:
        return None


class ConfigStore:
    _TOP_LEVEL = {"version", "connections", "groups"}
    _CONNECTION_FIELDS = {
        "client_id",
        "oauth_region",
        "regions",
        "redirect_uri",
        "secret_backend",
        "client_secret_env",
        "refresh_token_env",
        "created_at",
    }

    def __init__(self, home: Path | None = None) -> None:
        self.home = Path(os.path.abspath(Path(home).expanduser())) if home else app_home()
        _ensure_private_dir(self.home)
        self.path = self.home / "config.json"
        self.accounts_path = self.home / "accounts.json"

    def load(self) -> dict[str, Any]:
        data = read_private_json(
            self.path,
            {"version": 1, "connections": {}, "groups": {}},
        )
        if set(data) - self._TOP_LEVEL or data.get("version") != 1:
            raise ConfigError("Config file has an unsupported schema or unknown fields.")
        if not isinstance(data.get("connections"), dict) or not isinstance(data.get("groups"), dict):
            raise ConfigError("Config connections and groups must be objects.")
        for name, connection in data["connections"].items():
            validate_name(name, "connection name")
            if not isinstance(connection, dict) or set(connection) - self._CONNECTION_FIELDS:
                raise ConfigError(f"Connection {name!r} has unknown or invalid fields.")
            self._validate_connection(connection)
        for name, selectors in data["groups"].items():
            validate_name(name, "group name")
            if not isinstance(selectors, list) or not all(isinstance(v, str) for v in selectors):
                raise ConfigError(f"Group {name!r} must contain account selector strings.")
        return data

    def save(self, data: Mapping[str, Any]) -> None:
        write_private_json(self.path, data)

    def add_connection(self, name: str, connection: Mapping[str, Any], replace: bool = False) -> None:
        validate_name(name, "connection name")
        connection_copy = dict(connection)
        self._validate_connection(connection_copy)
        data = self.load()
        if name in data["connections"] and not replace:
            raise ConfigError(f"Connection {name!r} already exists; use --replace to update it.")
        data["connections"][name] = connection_copy
        self.save(data)

    def remove_connection(self, name: str) -> dict[str, Any]:
        data = self.load()
        connection = data["connections"].pop(name, None)
        if connection is None:
            raise ConfigError(f"Unknown connection: {name}")
        for group, selectors in list(data["groups"].items()):
            data["groups"][group] = [s for s in selectors if not s.startswith(f"{name}:")]
        self.save(data)
        return connection

    def connection(self, name: str) -> dict[str, Any]:
        connection = self.load()["connections"].get(name)
        if connection is None:
            raise ConfigError(f"Unknown connection: {name}")
        return dict(connection)

    def secret_store(self, name: str, allow_file_store: bool = False) -> SecretStore:
        connection = self.connection(name)
        backend = connection["secret_backend"]
        if backend == "keyring":
            return KeyringSecretStore(self.home)
        if backend == "file":
            return FileSecretStore(self.home, allow_file_store)
        if backend == "env":
            return EnvSecretStore(connection)
        raise ConfigError(f"Unsupported secret backend for connection {name!r}.")

    def secrets(self, name: str, allow_file_store: bool = False) -> SecretValues:
        store = self.secret_store(name, allow_file_store)
        client_secret = store.get(name, "client_secret")
        refresh_token = store.get(name, "refresh_token")
        if not client_secret or not refresh_token:
            raise ConfigError(
                f"Connection {name!r} is missing credentials. Use the interactive authorize/setup command; do not paste secrets into chat."
            )
        return SecretValues(client_secret=client_secret, refresh_token=refresh_token)

    def set_group(self, name: str, selectors: list[str]) -> None:
        validate_name(name, "group name")
        if not selectors:
            raise ConfigError("An account group cannot be empty.")
        data = self.load()
        data["groups"][name] = list(dict.fromkeys(selectors))
        self.save(data)

    def remove_group(self, name: str) -> None:
        data = self.load()
        if data["groups"].pop(name, None) is None:
            raise ConfigError(f"Unknown account group: {name}")
        self.save(data)

    def load_accounts(self) -> dict[str, Any]:
        data = read_private_json(
            self.accounts_path,
            {"version": 1, "synced_at": None, "accounts": [], "failures": []},
        )
        allowed = {"version", "synced_at", "accounts", "failures"}
        if set(data) - allowed or data.get("version") != 1:
            raise ConfigError("Account cache has an unsupported schema or unknown fields.")
        if not isinstance(data.get("accounts"), list) or not isinstance(data.get("failures"), list):
            raise ConfigError("Account cache entries must be lists.")
        return data

    def save_accounts(self, accounts: list[dict[str, Any]], failures: list[dict[str, Any]]) -> None:
        write_private_json(
            self.accounts_path,
            {
                "version": 1,
                "synced_at": utc_now(),
                "accounts": accounts,
                "failures": failures,
            },
        )

    @staticmethod
    def _validate_connection(connection: Mapping[str, Any]) -> None:
        client_id = connection.get("client_id")
        if not isinstance(client_id, str) or not client_id.strip():
            raise ConfigError("Connection client_id is required.")
        oauth_region = connection.get("oauth_region")
        if oauth_region not in OAUTH_ENDPOINTS:
            raise ConfigError("Connection oauth_region must be NA, EU, or FE.")
        regions = connection.get("regions")
        if not isinstance(regions, list):
            raise ConfigError("Connection regions must be a list.")
        validate_regions(regions)
        redirect_uri = connection.get("redirect_uri")
        if not isinstance(redirect_uri, str):
            raise ConfigError("redirect_uri must use HTTPS or a loopback HTTP address.")
        try:
            redirect = urllib.parse.urlsplit(redirect_uri)
            port = redirect.port
        except ValueError as exc:
            raise ConfigError("redirect_uri is invalid.") from exc
        host = redirect.hostname
        loopback = host == "localhost"
        if host and not loopback:
            try:
                loopback = ipaddress.ip_address(host).is_loopback
            except ValueError:
                loopback = False
        valid_scheme = redirect.scheme == "https" or (redirect.scheme == "http" and loopback)
        if (
            not valid_scheme
            or not host
            or redirect.username is not None
            or redirect.password is not None
            or redirect.fragment
            or port is not None and not (1 <= port <= 65535)
        ):
            raise ConfigError("redirect_uri must use HTTPS or an exact loopback HTTP host without userinfo/fragment.")
        backend = connection.get("secret_backend")
        if backend not in {"keyring", "file", "env"}:
            raise ConfigError("secret_backend must be keyring, file, or env.")
        if backend == "env":
            for field in ("client_secret_env", "refresh_token_env"):
                value = connection.get(field)
                if not isinstance(value, str) or not _ENV_RE.fullmatch(value):
                    raise ConfigError(f"{field} must name an uppercase environment variable.")
        elif "client_secret_env" in connection or "refresh_token_env" in connection:
            raise ConfigError("Environment variable fields are valid only for the env secret backend.")

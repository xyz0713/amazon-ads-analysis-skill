from __future__ import annotations

import base64
import hashlib
import json
import random
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Mapping, MutableMapping, Protocol

from .config import ConfigError, OAUTH_ENDPOINTS, REGION_ENDPOINTS


class ApiError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None, category: str = "api_error") -> None:
        super().__init__(message)
        self.status = status
        self.category = category


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes


class Transport(Protocol):
    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout: float,
        max_bytes: int,
    ) -> HttpResponse: ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None


class UrlLibTransport:
    def __init__(self) -> None:
        self._opener = urllib.request.build_opener(_NoRedirect)

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout: float,
        max_bytes: int,
    ) -> HttpResponse:
        request = urllib.request.Request(url, data=body, headers=dict(headers), method=method)
        try:
            response = self._opener.open(request, timeout=timeout)
            return self._read_response(response, max_bytes)
        except urllib.error.HTTPError as exc:
            return self._read_response(exc, max_bytes)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ApiError("Network request failed before receiving a response.", category="network") from exc

    @staticmethod
    def _read_response(response: Any, max_bytes: int) -> HttpResponse:
        raw_length = response.headers.get("Content-Length")
        if raw_length and raw_length.isdigit() and int(raw_length) > max_bytes:
            raise ApiError("Remote response exceeded the configured byte limit.", category="response_too_large")
        body = response.read(max_bytes + 1)
        if len(body) > max_bytes:
            raise ApiError("Remote response exceeded the configured byte limit.", category="response_too_large")
        headers = {str(key).lower(): str(value) for key, value in response.headers.items()}
        return HttpResponse(status=int(response.status), headers=headers, body=body)


def _safe_json(response: HttpResponse, operation: str) -> dict[str, Any] | list[Any]:
    try:
        value = json.loads(response.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ApiError(f"{operation} returned invalid JSON.", status=response.status, category="invalid_json") from exc
    if not isinstance(value, (dict, list)):
        raise ApiError(f"{operation} returned an unexpected JSON value.", status=response.status, category="invalid_json")
    return value


def _retry_after(headers: Mapping[str, str], attempt: int, maximum: float) -> float:
    value = headers.get("retry-after")
    if value:
        if value.isdigit():
            return min(maximum, max(0.0, float(value)))
        try:
            when = parsedate_to_datetime(value)
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            return min(maximum, max(0.0, (when - datetime.now(timezone.utc)).total_seconds()))
        except (TypeError, ValueError, OverflowError):
            pass
    base = min(maximum, 2.0 * (2**attempt))
    return min(maximum, base + random.uniform(0, min(1.0, base / 4)))


class SafeHttpClient:
    def __init__(
        self,
        transport: Transport | None = None,
        *,
        timeout: float = 30.0,
        retries: int = 4,
        max_retry_delay: float = 60.0,
    ) -> None:
        self.transport = transport or UrlLibTransport()
        self.timeout = timeout
        self.retries = retries
        self.max_retry_delay = max_retry_delay

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
        max_bytes: int = 1_048_576,
        retry_transient: bool = True,
    ) -> HttpResponse:
        for attempt in range(self.retries + 1):
            response = self.transport.request(
                method,
                url,
                headers=headers or {},
                body=body,
                timeout=self.timeout,
                max_bytes=max_bytes,
            )
            transient = response.status == 429 or 500 <= response.status <= 599
            if not (retry_transient and transient and attempt < self.retries):
                return response
            time.sleep(_retry_after(response.headers, attempt, self.max_retry_delay))
        raise AssertionError("retry loop must return")


@dataclass(frozen=True)
class OAuthStart:
    url: str
    state: str
    code_verifier: str


class OAuthClient:
    def __init__(
        self,
        client_id: str,
        client_secret: str,
        oauth_region: str,
        redirect_uri: str,
        http: SafeHttpClient | None = None,
    ) -> None:
        if oauth_region not in OAUTH_ENDPOINTS:
            raise ApiError("Unsupported OAuth region.", category="configuration")
        self.client_id = client_id
        self._client_secret = client_secret
        self.oauth_region = oauth_region
        self.redirect_uri = redirect_uri
        self.http = http or SafeHttpClient()

    def authorization_start(self) -> OAuthStart:
        state = secrets.token_urlsafe(32)
        code_verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(code_verifier.encode("ascii")).digest()
        ).rstrip(b"=").decode("ascii")
        query = urllib.parse.urlencode(
            {
                "client_id": self.client_id,
                "scope": "advertising::campaign_management",
                "response_type": "code",
                "redirect_uri": self.redirect_uri,
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        return OAuthStart(
            url=f"{OAUTH_ENDPOINTS[self.oauth_region]['authorize']}?{query}",
            state=state,
            code_verifier=code_verifier,
        )

    def exchange_code(self, code: str, code_verifier: str) -> str:
        payload = urllib.parse.urlencode(
            {
                "grant_type": "authorization_code",
                "code": code,
                "client_id": self.client_id,
                "client_secret": self._client_secret,
                "redirect_uri": self.redirect_uri,
                "code_verifier": code_verifier,
            }
        ).encode("ascii")
        response = self.http.request(
            "POST",
            OAUTH_ENDPOINTS[self.oauth_region]["token"],
            headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
            body=payload,
            max_bytes=65_536,
        )
        if response.status != 200:
            raise ApiError("OAuth code exchange failed.", status=response.status, category="auth_failed")
        value = _safe_json(response, "OAuth code exchange")
        refresh_token = value.get("refresh_token") if isinstance(value, dict) else None
        if not isinstance(refresh_token, str) or not refresh_token:
            raise ApiError("OAuth response did not contain a refresh token.", category="auth_failed")
        return refresh_token


class AmazonAdsClient:
    _REPORT_ID = re.compile(r"\A[a-zA-Z0-9-]{1,128}\Z")
    _S3_HOST = re.compile(
        r"\A[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]\.s3(?:\.dualstack\.[a-z0-9-]+|-accelerate(?:\.dualstack)?|[.-][a-z0-9-]+)?\.amazonaws\.com\Z"
    )

    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        refresh_token: str,
        oauth_region: str,
        api_region: str,
        http: SafeHttpClient | None = None,
    ) -> None:
        if oauth_region not in OAUTH_ENDPOINTS or api_region not in REGION_ENDPOINTS:
            raise ApiError("Unsupported Amazon region.", category="configuration")
        self.client_id = client_id
        self._client_secret = client_secret
        self._refresh_token = refresh_token
        self.oauth_region = oauth_region
        self.api_region = api_region
        self.base_url = REGION_ENDPOINTS[api_region]
        self.http = http or SafeHttpClient()
        self._access_token: str | None = None
        self._access_token_expires_at = 0.0

    def _refresh_access_token(self) -> str:
        payload = urllib.parse.urlencode(
            {
                "grant_type": "refresh_token",
                "client_id": self.client_id,
                "client_secret": self._client_secret,
                "refresh_token": self._refresh_token,
            }
        ).encode("ascii")
        response = self.http.request(
            "POST",
            OAUTH_ENDPOINTS[self.oauth_region]["token"],
            headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
            body=payload,
            max_bytes=65_536,
        )
        if response.status != 200:
            raise ApiError("LwA access-token refresh failed.", status=response.status, category="auth_failed")
        value = _safe_json(response, "LwA token refresh")
        token = value.get("access_token") if isinstance(value, dict) else None
        if not isinstance(token, str) or not token:
            raise ApiError("LwA token refresh returned an invalid response.", category="auth_failed")
        expires_in = value.get("expires_in", 3600) if isinstance(value, dict) else 3600
        try:
            lifetime = max(60, int(expires_in))
        except (TypeError, ValueError):
            lifetime = 3600
        self._access_token = token
        self._access_token_expires_at = time.monotonic() + lifetime - min(300, lifetime // 4)
        return token

    def _token(self, force: bool = False) -> str:
        if force or not self._access_token or time.monotonic() >= self._access_token_expires_at:
            return self._refresh_access_token()
        return self._access_token

    def _ads_json(
        self,
        method: str,
        path: str,
        *,
        profile_id: str | None = None,
        body: Mapping[str, Any] | None = None,
        accept: str = "application/json",
        content_type: str | None = None,
        accepted_statuses: set[int] | None = None,
        max_bytes: int = 1_048_576,
    ) -> tuple[HttpResponse, dict[str, Any] | list[Any]]:
        self._assert_allowed(method, path)
        encoded = json.dumps(body, separators=(",", ":")).encode("utf-8") if body is not None else None
        for auth_attempt in range(2):
            headers: MutableMapping[str, str] = {
                "Authorization": f"Bearer {self._token(force=auth_attempt == 1)}",
                "Amazon-Advertising-API-ClientId": self.client_id,
                "Accept": accept,
            }
            if profile_id is not None:
                if not str(profile_id).isdigit():
                    raise ApiError("profileId must contain digits only.", category="configuration")
                headers["Amazon-Advertising-API-Scope"] = str(profile_id)
            if content_type:
                headers["Content-Type"] = content_type
            response = self.http.request(
                method,
                f"{self.base_url}{path}",
                headers=headers,
                body=encoded,
                max_bytes=max_bytes,
            )
            if response.status == 401 and auth_attempt == 0:
                continue
            allowed = accepted_statuses or {200}
            if response.status not in allowed:
                category = {
                    400: "invalid_request",
                    401: "auth_failed",
                    403: "forbidden",
                    404: "not_found",
                    429: "rate_limited",
                }.get(response.status, "provider_failed")
                raise ApiError(
                    f"Amazon Ads API request failed with HTTP {response.status}.",
                    status=response.status,
                    category=category,
                )
            return response, _safe_json(response, "Amazon Ads API")
        raise AssertionError("authentication loop must return")

    @staticmethod
    def _assert_allowed(method: str, path: str) -> None:
        allowed = (
            method == "GET" and path.startswith("/v2/profiles")
        ) or (
            method == "GET" and path == "/managerAccounts"
        ) or (
            method == "POST" and path == "/reporting/reports"
        ) or (
            method == "GET" and re.fullmatch(r"/reporting/reports/[a-zA-Z0-9-]{1,128}", path)
        )
        if not allowed:
            raise ApiError("HTTP operation is outside the read-only reporting allowlist.", category="blocked_operation")

    def list_profiles(self) -> list[dict[str, Any]]:
        query = urllib.parse.urlencode({"accessLevel": "view", "apiProgram": "report"})
        _, value = self._ads_json("GET", f"/v2/profiles?{query}", max_bytes=16_777_216)
        if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
            raise ApiError("Profiles endpoint returned an invalid list.", category="invalid_json")
        return value

    def list_manager_accounts(self) -> list[dict[str, Any]]:
        _, value = self._ads_json("GET", "/managerAccounts", max_bytes=16_777_216)
        if not isinstance(value, dict):
            raise ApiError("Manager accounts endpoint returned an invalid object.", category="invalid_json")
        accounts = value.get("managerAccounts", [])
        if not isinstance(accounts, list) or not all(isinstance(item, dict) for item in accounts):
            raise ApiError("Manager accounts response contained an invalid list.", category="invalid_json")
        return accounts

    def create_report(self, profile_id: str, request_body: Mapping[str, Any]) -> dict[str, Any]:
        response, value = self._ads_json(
            "POST",
            "/reporting/reports",
            profile_id=profile_id,
            body=request_body,
            accept="application/vnd.createasyncreportresponse.v3+json",
            content_type="application/vnd.createasyncreportrequest.v3+json",
            accepted_statuses={200, 202, 425},
        )
        if not isinstance(value, dict):
            raise ApiError("Report creation returned an invalid object.", category="invalid_json")
        report_id = value.get("reportId")
        if response.status == 425 and not report_id:
            detail = value.get("detail", "")
            match = re.search(r"duplicate of\s*:\s*([a-zA-Z0-9-]{1,128})", str(detail), re.I)
            report_id = match.group(1) if match else None
        if not isinstance(report_id, str) or not self._REPORT_ID.fullmatch(report_id):
            raise ApiError("Report creation did not return a valid report ID.", category="provider_failed")
        result = dict(value)
        result["reportId"] = report_id
        return result

    def get_report(self, profile_id: str, report_id: str) -> dict[str, Any]:
        if not self._REPORT_ID.fullmatch(report_id):
            raise ApiError("Invalid report ID.", category="configuration")
        _, value = self._ads_json(
            "GET",
            f"/reporting/reports/{report_id}",
            profile_id=profile_id,
            accept="application/vnd.getasyncreportresponse.v3+json",
        )
        if not isinstance(value, dict):
            raise ApiError("Report status returned an invalid object.", category="invalid_json")
        return value

    def wait_for_report(
        self,
        profile_id: str,
        report_id: str,
        *,
        timeout_seconds: int = 10_800,
        initial_interval: float = 15.0,
        max_interval: float = 60.0,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_seconds
        interval = initial_interval
        while True:
            status = self.get_report(profile_id, report_id)
            state = str(status.get("status", "")).upper()
            if state == "COMPLETED":
                return status
            if state in {"FAILURE", "FAILED", "CANCELLED"}:
                raise ApiError("Amazon Ads report generation failed.", category="report_failed")
            if state not in {"PENDING", "PROCESSING"}:
                raise ApiError("Amazon Ads report returned an unknown status.", category="provider_failed")
            if time.monotonic() + interval > deadline:
                raise ApiError("Amazon Ads report generation timed out.", category="timeout")
            time.sleep(interval)
            interval = min(max_interval, interval * 1.5)

    def download_report(self, url: str, *, max_bytes: int = 67_108_864) -> bytes:
        self._assert_download_url(url)
        response = self.http.request(
            "GET",
            url,
            headers={"Accept": "application/octet-stream"},
            max_bytes=max_bytes,
            retry_transient=True,
        )
        if response.status != 200:
            raise ApiError("Report download failed.", status=response.status, category="report_failed")
        return response.body

    @classmethod
    def _assert_download_url(cls, url: str) -> None:
        if not isinstance(url, str) or len(url) > 8192:
            raise ApiError("Report download URL is invalid.", category="unsafe_download")
        parts = urllib.parse.urlsplit(url)
        host = (parts.hostname or "").lower()
        if (
            parts.scheme != "https"
            or not host
            or parts.username is not None
            or parts.password is not None
            or parts.fragment
            or (parts.port is not None and parts.port != 443)
            or cls._S3_HOST.fullmatch(host) is None
            or ".." in host
        ):
            raise ApiError("Report download URL is outside the S3 allowlist.", category="unsafe_download")


def safe_error_record(exc: Exception) -> dict[str, Any]:
    if isinstance(exc, ApiError):
        return {"category": exc.category, "http_status": exc.status, "message": str(exc)}
    if isinstance(exc, ConfigError):
        return {"category": "configuration", "http_status": None, "message": str(exc)}
    if isinstance(exc, (ValueError, OSError)):
        return {"category": "local_validation", "http_status": None, "message": "Local input or file validation failed."}
    return {"category": "unexpected", "http_status": None, "message": "Unexpected local error."}

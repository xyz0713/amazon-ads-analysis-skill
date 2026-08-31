import json
import unittest

from amazon_ads_analysis.api import AmazonAdsClient, ApiError, HttpResponse, SafeHttpClient


class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, *, headers, body, timeout, max_bytes):
        self.calls.append(
            {"method": method, "url": url, "headers": dict(headers), "body": body, "max_bytes": max_bytes}
        )
        return self.responses.pop(0)


def response(status, value, headers=None):
    body = value if isinstance(value, bytes) else json.dumps(value).encode("utf-8")
    return HttpResponse(status=status, headers=headers or {}, body=body)


class ApiTests(unittest.TestCase):
    def client(self, responses):
        transport = FakeTransport(responses)
        http = SafeHttpClient(transport, retries=0, max_retry_delay=0)
        client = AmazonAdsClient(
            client_id="public-client-id",
            client_secret="client-secret-value",
            refresh_token="refresh-token-value",
            oauth_region="FE",
            api_region="FE",
            http=http,
        )
        return client, transport

    def test_profiles_have_no_scope_and_reports_are_scoped(self):
        client, transport = self.client(
            [
                response(200, {"access_token": "access-token-value", "expires_in": 3600}),
                response(200, [{"profileId": 123}]),
                response(200, {"reportId": "report-123", "status": "PENDING"}),
            ]
        )
        profiles = client.list_profiles()
        self.assertEqual(profiles[0]["profileId"], 123)
        request = {
            "name": "safe-report",
            "startDate": "2026-08-01",
            "endDate": "2026-08-02",
            "configuration": {
                "adProduct": "SPONSORED_PRODUCTS",
                "reportTypeId": "spCampaigns",
                "groupBy": ["campaign"],
                "columns": ["impressions"],
                "timeUnit": "DAILY",
                "format": "GZIP_JSON",
            },
        }
        client.create_report("123", request)
        self.assertNotIn("Amazon-Advertising-API-Scope", transport.calls[1]["headers"])
        self.assertEqual(transport.calls[2]["headers"]["Amazon-Advertising-API-Scope"], "123")
        serialized_calls = repr(transport.calls[1:])
        self.assertNotIn("client-secret-value", serialized_calls)
        self.assertNotIn("refresh-token-value", serialized_calls)
        self.assertEqual(transport.calls[1]["max_bytes"], 16_777_216)

    def test_read_only_allowlist_blocks_mutation(self):
        client, _ = self.client([])
        with self.assertRaisesRegex(ApiError, "read-only reporting allowlist"):
            client._ads_json("PUT", "/sp/campaigns/123", profile_id="123")

    def test_download_rejects_untrusted_hosts_before_network(self):
        client, transport = self.client([])
        for url in (
            "http://bucket.s3.amazonaws.com/report",
            "https://127.0.0.1/report",
            "https://amazonaws.com.evil.example/report",
            "https://user:pass@bucket.s3.amazonaws.com/report",
        ):
            with self.assertRaises(ApiError):
                client.download_report(url)
        self.assertEqual(transport.calls, [])

    def test_report_download_never_sends_ads_authorization_headers(self):
        client, transport = self.client([response(200, b"report-bytes")])
        content = client.download_report("https://safe-bucket.s3.amazonaws.com/report.json.gz?signature=example")
        self.assertEqual(content, b"report-bytes")
        headers = transport.calls[0]["headers"]
        self.assertNotIn("Authorization", headers)
        self.assertNotIn("Amazon-Advertising-API-ClientId", headers)
        self.assertNotIn("Amazon-Advertising-API-Scope", headers)

    def test_401_refreshes_once_without_exposing_secret(self):
        client, transport = self.client(
            [
                response(200, {"access_token": "first-token", "expires_in": 3600}),
                response(401, {"message": "unauthorized"}),
                response(200, {"access_token": "second-token", "expires_in": 3600}),
                response(200, []),
            ]
        )
        self.assertEqual(client.list_profiles(), [])
        self.assertEqual(len(transport.calls), 4)


if __name__ == "__main__":
    unittest.main()

# Setup and authentication

Use this reference only for installation, Amazon Ads API access, OAuth, or credential troubleshooting.

## Prerequisites

Each user must have their own approved Amazon Ads API application and authorization. Installing this skill does not grant Amazon Ads API access. Do not share a developer application's Client Secret or advertiser Refresh Token through GitHub, chat, tickets, screenshots, or sample fixtures.

For the strongest read-only boundary, authorize a dedicated Amazon user with Viewer or the minimum custom reporting permission. The Amazon OAuth scope can permit more than reporting, so this skill additionally restricts its HTTP client to profile discovery, manager-account discovery, Reporting v3 job creation, report polling, and report downloads.

Official references, checked 2026-08-31:

- [Amazon Ads API access](https://advertising.amazon.com/about-api)
- [Authorization overview](https://d3a0d0y2hgofx6.cloudfront.net/ja-jp/guides/account-management/authorization/overview.html)
- [Authorization grants](https://d3a0d0y2hgofx6.cloudfront.net/ja-jp/guides/account-management/authorization/authorization-grants.html)
- [Access tokens](https://d3a0d0y2hgofx6.cloudfront.net/ja-jp/guides/account-management/authorization/access-tokens.html)

## Secret backends

Choose one backend per named connection:

- `keyring` (default): OS keychain via the optional Python `keyring` package.
- `env`: references two externally managed environment-variable names. The config stores names, never values. Use for CI or managed runtimes.
- `file`: an explicit POSIX-only fallback stored outside the repository with directory mode `0700` and file mode `0600`. Every command using it requires `--allow-file-secret-store`.

The CLI does not auto-load `.env` files and has no options that accept a Client Secret or token value as an argument. Non-interactive setup must use the `env` backend.

## Add a named connection

The Client ID is public application metadata and may be passed as an argument. The Client Secret and optional existing Refresh Token are read with hidden TTY prompts.

```bash
python3 scripts/amazon_ads.py connections add \
  --name agency-jp \
  --client-id amzn1.application-oa2-client.EXAMPLE \
  --oauth-region FE \
  --regions FE
```

The default redirect URI is `http://localhost:8765/callback`. Register the exact URI in the Amazon developer application, or provide an already registered HTTPS/loopback URI with `--redirect-uri`.

For environment-managed secrets:

```bash
python3 scripts/amazon_ads.py connections add \
  --name agency-global \
  --client-id amzn1.application-oa2-client.EXAMPLE \
  --oauth-region NA \
  --regions NA,EU,FE \
  --secret-backend env \
  --client-secret-env AMAZON_ADS_AGENCY_GLOBAL_CLIENT_SECRET \
  --refresh-token-env AMAZON_ADS_AGENCY_GLOBAL_REFRESH_TOKEN
```

## Authorize

```bash
python3 scripts/amazon_ads.py connections authorize --name agency-jp
```

The browser flow uses a random OAuth `state` and PKCE S256 verifier. The authorization code is held only in memory and exchanged immediately. The access token is also memory-only. A Refresh Token remains valid until authorization is revoked by the Amazon user.

Authorization and token endpoints depend on the OAuth region, but a resulting token can be used with profiles in all Amazon Ads API regions authorized to that user.

## Troubleshooting without exposing credentials

Report only the operation, safe error category, HTTP status, connection alias, API region, masked profile ID, report type, date range, and provider request ID when available. Never include request headers, form bodies, callback URLs, presigned download URLs, or provider response bodies in diagnostics.


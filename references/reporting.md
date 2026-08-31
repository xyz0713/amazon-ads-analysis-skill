# Report collection

Use this reference for report presets, Reporting v3, date ranges, polling, manifests, or collection failures.

## Read-only API boundary

The HTTP client allows only:

- `GET /v2/profiles`
- `GET /managerAccounts`
- `POST /reporting/reports` (creates an asynchronous reporting job; it does not mutate campaigns)
- `GET /reporting/reports/{reportId}`
- unauthenticated download from an allowlisted HTTPS Amazon S3 host

No generic authenticated request method or advertising-entity mutation endpoint is exposed.

Official references, checked 2026-08-31:

- [Reporting v3 workflow](https://d3a0d0y2hgofx6.cloudfront.net/ja-jp/guides/reporting/v3/get-started.html)
- [Sponsored Ads report types](https://d3a0d0y2hgofx6.cloudfront.net/ja-jp/guides/reporting/v3/report-types.html)
- [Rate limiting](https://d3a0d0y2hgofx6.cloudfront.net/ja-jp/reference/concepts/rate-limiting.html)

## Presets

List the installed specifications:

```bash
python3 scripts/amazon_ads.py reports presets
```

Initial presets cover SP campaign, targeting, search-term, and placement reports; SB campaign, targeting, and placement reports; and SD campaign and targeting reports. Amazon enables report types and columns by product/account capability. A `400` for one profile/type is recorded as `unsupported`, while other jobs continue.

Sponsored Brands Reporting v3 may omit legacy campaigns that are not multi-ad-group enabled. State this limitation whenever an SB result appears incomplete.

Custom specifications are allowed only through a local JSON file and are validated against a narrow schema. They cannot change API hosts, methods, paths, output locations, or credential behavior. Use at most one sales, orders, and units field per specification, and keep the attribution window consistent across those families (for example, do not mix `sales30d` with `purchases7d`). If `attribution` declares a numeric window, it must match the selected conversion columns. A missing conversion column is treated as unknown rather than zero.

## Plan before collection

```bash
python3 scripts/amazon_ads.py reports plan \
  --preset sp-campaigns \
  --group japan-brands \
  --start-date 2026-08-01 \
  --end-date 2026-08-31
```

The planner shows the account count, masked selectors, region, currency, timezone, report type, and number of jobs without calling Amazon.

## Collection and period splitting

```bash
python3 scripts/amazon_ads.py reports collect \
  --preset sp-campaigns \
  --group japan-brands \
  --start-date 2026-07-01 \
  --end-date 2026-08-31 \
  --output-dir reports/japan-2026-08
```

The collector splits requests into periods of at most 31 inclusive days. Dates are interpreted as local marketplace dates for each profile. It polls with a bounded interval for up to three hours by default, follows `Retry-After` for `429`, and retries only `429`/`5xx` responses with bounded delay.

The default safety ceilings are 50 accounts and 250 report jobs per invocation. Split larger backfills or raise `--max-accounts` / `--max-jobs` explicitly after reviewing the dry-run plan.

Report files and the manifest are private (`0600` on POSIX) and are never overwritten. The manifest contains report IDs and safe failures, but not tokens, headers, response bodies, authorization codes, or presigned URLs.

Exit codes:

- `0`: all requested jobs succeeded (including valid no-data reports)
- `2`: configuration or input error
- `3`: partial success
- `4`: every report job failed

## Backend lifecycle

Collection is separated from analysis through a small reporting-backend interface. The initial backend uses Reporting v3. Amazon has announced reporting-platform changes, so verify the current Developer Portal before future releases and replace the backend without changing account selection or KPI aggregation.

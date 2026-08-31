---
name: amazon-ads-analysis-skill
description: Fetch and analyze Amazon Ads reporting data across one or many advertiser profiles using read-only API workflows. Use for Sponsored Products, Sponsored Brands, or Sponsored Display delivery analysis, multi-account comparisons, profile discovery, and account-scoped report exports; do not use for bid, budget, campaign, targeting, or creative mutations.
metadata:
  short-description: Multi-account Amazon Ads reporting and analysis
---

# Amazon Ads Analysis

Use the bundled CLI for deterministic authentication, account discovery, report collection, and KPI aggregation. Keep this skill read-only: it may create asynchronous reporting jobs, but must not call endpoints that mutate advertising entities.

## Safety invariants

- Never request that a user paste a Client Secret, Refresh Token, access token, or authorization code into chat. Run the interactive credential commands instead.
- Never print secrets, include them in command-line arguments, write them into the repository, or attach authenticated headers to report download URLs.
- Resolve and show the exact account selectors, regions, report types, and date range before a multi-account collection. Require explicit `--yes` for `--all`.
- Treat each `profileId` as an independent API scope. Continue other accounts when one account or report type fails, and preserve a safe per-account error in the manifest.
- Do not combine monetary totals across currencies. Keep marketplace timezone, currency, region, attribution fields, and report type visible in results.
- Retry only throttling and transient server failures. Respect `Retry-After`, use bounded backoff, and never retry authentication or validation failures blindly.

## Route the task

- For installation, named connections, OAuth, or secret storage, read [references/setup.md](references/setup.md).
- For multiple logins, profiles, manager accounts, groups, or account selection, read [references/accounts.md](references/accounts.md).
- For report types, date limits, collection, polling, and manifests, read [references/reporting.md](references/reporting.md).
- For KPI calculation, cross-account comparisons, and recommendation rules, read [references/analysis.md](references/analysis.md).

## Workflow

1. Inspect available connections and cached accounts with `python3 scripts/amazon_ads.py connections list` and `python3 scripts/amazon_ads.py accounts list`.
2. If setup or access changed, use the interactive connection/OAuth commands and then sync accounts. Do not handle secret values yourself.
3. Resolve the requested account selectors. Ask only when materially different accounts remain ambiguous; otherwise use an explicitly named group or selector.
4. Collect a supported preset or a validated report specification. Split requests into supported periods and process accounts independently.
5. Analyze the generated manifest with the bundled analyzer. Cite the manifest path, report IDs, date range, account count, successful/failed account count, currencies, and row count.
6. Separate observations from recommendations. Do not imply causality from aggregate advertising metrics alone.

## CLI entrypoint

Run `python3 scripts/amazon_ads.py --help`. The config root defaults to the platform user-config directory and can be overridden for isolated testing with `AMAZON_ADS_ANALYSIS_HOME`.

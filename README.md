# Amazon Ads Analysis Skill

A read-only Codex skill for collecting and analyzing Amazon Ads reports across multiple advertiser accounts, marketplaces, regions, and OAuth authorizations.

Requires Python 3.10 or newer.

## What it supports

- Multiple named Amazon OAuth connections
- Multiple `profileId` values per connection
- NA, EU, and FE Amazon Ads API regions
- Manager-account-linked profile discovery
- Sponsored Products, Sponsored Brands, and Sponsored Display report presets
- Account groups and explicit multi-account selection
- Per-account failure isolation and reproducible collection manifests
- CTR, CPC, CVR, ACOS, and ROAS aggregation without mixing currencies

This project intentionally does not implement bid, budget, campaign, targeting, or creative changes.

## Install

Clone this repository as an `amazon-ads-analysis-skill` skill directory, then optionally install OS-keychain support:

```bash
python3 -m pip install -r requirements.txt
python3 scripts/amazon_ads.py --help
```

The default secret backend is the OS keychain. A permission-restricted local secret file is available only when explicitly enabled for environments without a usable keychain.

## First-time setup

```bash
python3 scripts/amazon_ads.py connections add --name primary --client-id YOUR_PUBLIC_CLIENT_ID --oauth-region FE --regions FE
python3 scripts/amazon_ads.py connections authorize --name primary
python3 scripts/amazon_ads.py accounts sync --connection primary
python3 scripts/amazon_ads.py accounts list
```

The connection commands prompt for secrets without placing them in shell history. See [references/setup.md](references/setup.md) for the required Amazon Ads API approval and redirect URI configuration.

## Collect and analyze

```bash
python3 scripts/amazon_ads.py reports collect \
  --preset sp-campaigns \
  --account primary:1234567890 \
  --start-date 2026-08-01 \
  --end-date 2026-08-30 \
  --output-dir reports/run-001

python3 scripts/amazon_ads.py analyze \
  --manifest reports/run-001/manifest.json \
  --output reports/run-001/analysis.json
```

Use `accounts groups set` to maintain reusable account sets. Collection across every authorized account requires both `--all` and `--yes`.

## Security

- Credentials are stored outside the repository.
- Access tokens remain in memory.
- Presigned report URLs are host-validated and are never logged to manifests.
- Local secret files require an explicit opt-in and mode `0600` on POSIX systems.
- Generated reports and local account caches are ignored by Git.

Review the generated manifest before sharing it; advertiser names and performance data may be commercially sensitive.

This is an independent open-source project and is not an official Amazon product or certification. Each user remains responsible for Amazon Ads API approval, applicable policies, and data handling.

## License

MIT

# Multiple accounts and profiles

Use this reference for profile discovery, separate logins, manager accounts, account groups, and selection behavior.

## Identity model

- A **connection** is one OAuth authorization principal and its secret backend.
- A **profile** represents one advertiser account in one marketplace.
- A **binding** records that a connection can access a profile in an API region.
- An **account group** is a reusable set of `connection:profileId` selectors.

Store `profileId` as a string. The cache deduplicates the same `(region, profileId)` discovered through profiles, manager accounts, or multiple connections, while retaining every usable binding. This prevents double counting when two OAuth principals can see the same advertiser.

Official references, checked 2026-08-31:

- [Profiles](https://d3a0d0y2hgofx6.cloudfront.net/ja-jp/guides/account-management/authorization/profiles.html)
- [Manager accounts](https://d3a0d0y2hgofx6.cloudfront.net/ja-jp/guides/account-management/authorization/manager-accounts.html)
- [API regions and marketplaces](https://d3a0d0y2hgofx6.cloudfront.net/ja-jp/reference/api-overview.html)

## Discovery

`accounts sync` queries both `/v2/profiles?accessLevel=view&apiProgram=report` and `/managerAccounts` in every enabled region. Profiles are region-specific even though manager accounts can link marketplaces globally.

```bash
python3 scripts/amazon_ads.py accounts sync --connection agency-jp
python3 scripts/amazon_ads.py accounts sync --connection agency-eu --connection agency-na
```

The profile endpoint can return up to 5,000 profiles. A manager-account response includes at most 50 linked accounts per manager account. Discovery failures are retained per connection, region, and operation; successfully discovered profiles remain usable. Previously cached profiles are not deleted solely because one later sync fails.

## Inspect and group

Profile IDs are masked by default:

```bash
python3 scripts/amazon_ads.py accounts list
python3 scripts/amazon_ads.py accounts list --show-profile-ids
python3 scripts/amazon_ads.py accounts groups set \
  --name japan-brands \
  --account agency-jp:1234567890 \
  --account agency-jp:2345678901
python3 scripts/amazon_ads.py accounts groups list
```

Use full profile IDs only in local command arguments and private manifests. Do not paste them into public issues or examples.

## Selection rules

- Prefer an explicit `--account` selector or named `--group`.
- Use `--all` only when the user actually requested every authorized account; collection additionally requires `--yes`.
- A report plan masks profile IDs unless `--show-profile-ids` is explicitly requested.
- If one profile has multiple bindings, explicit `connection:profileId` selects the principal. A bare profile ID uses a deterministic available binding.
- The collector processes accounts independently. One `403`, unsupported report type, or report timeout does not discard successful accounts.

## Regional and financial boundaries

NA, EU, and FE profiles must be called through their matching API host. Currency and marketplace timezone belong to the profile. Unknown currency is isolated per profile, and different currencies are never combined automatically.


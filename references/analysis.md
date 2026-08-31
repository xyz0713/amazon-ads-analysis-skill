# Analysis rules

Use this reference for KPI definitions, cross-account comparison, anomaly interpretation, and recommendations.

## Required evidence

Always report:

- manifest path and generation time
- requested and actual period chunks
- selected account count and report-job count
- successful, no-data, unsupported, failed, and timed-out counts
- report type and attribution field/window
- currency buckets and unknown-currency profiles
- total row count and material limitations

## KPI definitions

Aggregate numerators and denominators before calculating ratios:

- CTR = clicks / impressions
- CPC = spend / clicks
- CVR = purchases / clicks
- ACOS = spend / attributed sales
- ROAS = attributed sales / spend

Use decimal arithmetic for money. When a denominator is zero, return `null`, not zero or infinity. Never average row-level CTR, CPC, CVR, ACOS, or ROAS.

Sponsored Products presets use explicit 14-day sales and purchase fields. Sponsored Brands and Sponsored Display use their provider-defined sales/purchase columns. Keep these attribution definitions in separate cohorts.

## Cross-account rules

- Do not sum money, ACOS, or ROAS across currencies without an explicit, sourced FX conversion layer. This skill does not provide one.
- Unknown currency is isolated per profile.
- Treat daily dates as profile-local dates. Do not infer an hourly sequence or compare same-looking dates as one UTC interval.
- Include ad product and report type in entity keys so SP/SB/SD IDs cannot collide.
- Deduplicate overlapping profile access before analysis.

## Recommendations

The analyzer identifies spend with zero attributed sales as a review candidate, not an automatic pause instruction. Check attribution delay, retail availability, inventory, branded/non-branded intent, placement, match type, search-term relevance, budget strategy, and business margin before recommending a change.

This skill is read-only. If the user asks to change bids, budgets, targeting, campaigns, or creatives, provide a reviewable recommendation but do not execute a mutation.

Avoid causal wording from aggregate reports. Prefer statements such as “associated with,” “concentrated in,” or “requires validation.”

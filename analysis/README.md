# analysis/ — Bedrock cost LOG-ANALYSIS engine (aim3311-code-talk)

Attributes Amazon Bedrock dollars **per user / per agent / per model / per tier** by
reading the model-invocation logs (and reconciling against the CUR). **LIVE-ONLY**: every
segment queries real AWS — there are no fixtures and no fallback. An empty log group / CUR
is shown as empty, never as synthetic data.

- **frontier** = Claude Sonnet 5 (`us.anthropic.claude-sonnet-5`).
- Kimi K2.5 (`moonshotai.kimi-k2.5`, in-region) is classified **efficient** but kept as its own per-model entry.
- **efficient** = Nova 2 Lite (`us.amazon.nova-2-lite-v1:0`)

Self-contained: does NOT import the repo's `shared/` package. `boto3` is lazy-imported.
Requires AWS credentials — export `AWS_PROFILE` before running. Region `us-west-2`; the CUR
lives in the `cur_2_0` Glue database (us-west-2) — all Athena settings are env-overridable
(see `config.py`).

## Prerequisites

```bash
export AWS_PROFILE=<your-profile>     # e.g. yiwenzhg+demo_marketing_dept_account-admin
# (internal accounts also need a valid Midway session: mwinit -f)
```

## How to run

All commands are run from the **repo root**. `--segment` selects what runs; the headline
dollar tables print whenever **B** runs.

### Run everything

```bash
# FAST plane (A, B) — the headline deliverable (default):
uv run python analysis/run_analysis.py

# FULL pipeline (A, B, C, D, E) incl. the optional CUR/billing plane:
uv run python analysis/run_analysis.py --segment ALL
```

### Run a single section

```bash
# A — CloudWatch usage metrics (tokens/invocations per tier per day; cross-check)
uv run python analysis/run_analysis.py --segment A

# B — invocation-log attribution + LIST/CALIBRATED dollars (THE HEADLINE)
uv run python analysis/run_analysis.py --segment B

# C — CUR / Athena billing plane (authoritative billed cost)
uv run python analysis/run_analysis.py --segment C

# D — attribution of billed cost by IAM principal (agent / user / model)
uv run python analysis/run_analysis.py --segment D

# E — reconcile estimate (A) vs billed (C) + gap decomposition
uv run python analysis/run_analysis.py --segment E
```

### Scope a time window or billing period

```bash
# A / B / C / D accept an ISO-UTC half-open window [start, end):
uv run python analysis/run_analysis.py --segment B \
  --window-start 2026-11-03T00:00:00Z --window-end 2026-11-05T00:00:00Z

# C / D / E accept a CUR billing period (YYYY-MM); defaults to the current UTC month:
uv run python analysis/run_analysis.py --segment C --billing-period 2026-11
```

Defaults when no scope is given: **A** → last 32 UTC days; **B** → last 31 days; **C/D** → current UTC month (all days).

### Segment dependencies (for standalone runs)

Each segment writes `checkpoints/seg_<letter>.json` so the next can run standalone.
Independent: **A, B, C, D** (each queries AWS directly). **E** reads the **A, B, and C**
checkpoints, so run those first (or just use `--segment ALL`).

## Attribution model

Everything keys off the **IAM principal** on the call — no resource tags, no application
inference profiles:

```
arn:aws:sts::<acct>:assumed-role/<agent-role>/<session>
  <agent-role> = aim3311-{qa,sre}-federated-role | aim3311-summarizer-role   -> AGENT
  <session>    = federated user's email (agents) | service session            -> USER
```

- **Logs plane (B):** `requestMetadata` (`project`, `app`, `agent`, `model`, `tier`, `user`,
  `team`, `routing`) gives per-user/agent/model/**team** splits; the mandatory filter is
  `project = 'aim3311'`. `team` is logs-only (a Cognito session tag) — it is **not** in the CUR.
- **Per-project (A, B):** Amazon Bedrock Projects. B reads the log record's top-level
  `projectArn`, and A reads the CloudWatch `ProjectId` dimension. Calls that don't name a
  project (the account's `default` project) show as **`null`**. Traffic in a named project is
  in scope even for non-demo models. Those models fall in tier `unpriced` at $0, because
  `pricing_list.csv` has no rate for them. This is unrelated to `requestMetadata.project`.
- **Log group (B):** `AIM3311_INVOCATION_LOG_GROUP` if set. Otherwise B uses the log group
  from the account's Bedrock invocation-logging configuration, then the CDK output, then
  `/aws/bedrock/aim3311-invocation-logs`.
- **Billing plane (D):** attributes the authoritative CUR cost by parsing
  `line_item_iam_principal` (agent = role, user = session email) and `line_item_usage_type`
  (model). No per-team here — that lives in the logs.

## Files

| File | What it does |
|------|--------------|
| `run_analysis.py` | Entry point. Runs the chosen segments live and prints the headline dollar tables (from B). |
| `common.py` | Checkpoint I/O, `DemoMode` (live-only), token→cost math, `load_pricing`, formatting helpers. Tiers: `frontier` / `efficient`. |
| `config.py` | Env-driven config: region/account, model IDs (incl. Kimi K2.5 → efficient) + system/global profiles, log group, Athena/CUR settings, CUR usage-type classification, LIST-rate + calibration loaders, `normalize_tier`. |
| `pricing.csv` | Per-1,000-token LIST-price **placeholders** (used by C recompute + E estimate). |
| `pricing_list.csv` | Per-1,000,000-token routing-aware LIST-price **placeholders** (B pricing; us = global × 1.10). |
| `calibration/calibration_2026-09_v2.json` | Charged/list ratios per tier (frontier 0.36, efficient 0.24). Corrects a LIST estimate → actual charge. |
| `segments/seg_a_usage_metrics.py` | **A** — CloudWatch AWS/Bedrock per-tier-per-day metrics (cross-check source). |
| `segments/seg_b_invocation_logs.py` | **B** — Logs Insights → per-user/agent/model/tier/team + per-identity token totals **and LIST/CALIBRATED dollars**. THE HEADLINE. |
| `segments/seg_c_cur_athena.py` | **C** — CUR 2.0 via Athena billing plane. **OPTIONAL/best-effort.** |
| `segments/seg_d_attribution.py` | **D** — IAM-principal-native attribution of billed CUR cost (agent/user/model). **OPTIONAL/best-effort.** |
| `segments/seg_e_reconcile.py` | **E** — reconcile estimate (A) vs billed (C) + gap decomposition. **OPTIONAL/best-effort.** |
| `checkpoints/` | Each segment writes `seg_<letter>.json` so the next can run standalone. |

## IMPORTANT caveats

1. **LIST prices are placeholders.** Both `pricing.csv` and `pricing_list.csv` carry
   LIST-PRICE PLACEHOLDERS. The **calibration ratios** (`calibration/*.json`) are what
   correct a LIST estimate → the actual invoice.
2. **The log plane (A/B) is the PRIMARY deliverable.** The CUR/Athena plane (C/D/E) is
   OPTIONAL/best-effort: it depends on the CUR export, and recent usage can take hours-to-a-day
   to land in the bill. Some models (e.g. Kimi K2.5) may not appear in the CUR at all yet.
3. **E does not model the LIST→charged discount as a gap**, so its "unexplained remainder"
   is dominated by that calibration discount — not a true reconciliation error.

"""
seg_c_cur_athena.py: Segment C — CUR / ATHENA (billing plane). OPTIONAL/best-effort.

The slow, authoritative plane. Reads the Cost and Usage Report (CUR 2.0) via Athena
to get authoritative unblended cost per usage type per day, rolled up per model tier
across all FOUR token types. Tags never filter the bill: billed totals come from ALL
demo rows (demo account, Bedrock product codes, demo model usage types), tagged or not.

############################# CAVEAT ########################################
The log path (seg_a/b/b2) is the PRIMARY, must-work deliverable. This CUR/Athena
path is OPTIONAL/best-effort: the demo account may have NO CUR export, and the
CUR usage-type strings for Claude Sonnet 5 / Nova 2 Lite are PLACEHOLDERS (see
config.CUR_USAGE_TYPE_TIER) that MUST be validated against a real CUR 2.0 export
before this segment's dollar figures are trusted.
############################################################################

LIVE-ONLY: partition-scoped Athena query over the CUR. No rows -> reported as empty,
never fixtures.

Writes checkpoints/seg_c.json. boto3 imported lazily.
"""

from __future__ import annotations

from common import (
    MODEL_TIERS,
    TOKEN_TYPES,
    DemoMode,
    banner,
    load_pricing,
    save_checkpoint,
    usd,
)
from config import (
    ATHENA_DATABASE,
    ATHENA_REGION,
    ATHENA_S3_OUTPUT,
    ATHENA_TABLE,
    AWS_ACCOUNT_ID,
    CUR_USAGE_TYPE_TIER,
    PROJECT_TAG_KEY,
    classify_cur_usage_type,
    cur_amount_to_tokens,
    cur_tag_sql,
)

BEDROCK_PRODUCT_CODES = ("AmazonBedrock", "AmazonBedrockService")
DEMO_USAGE_TYPE_FRAGMENTS = tuple(CUR_USAGE_TYPE_TIER.keys())  # PLACEHOLDERS
USAGE_TYPE_TOKEN_FRAGMENT = {
    "input": "input-tokens", "output": "output-tokens",
    "cache_read": "cache-read-input-token-count", "cache_write": "cache-write-input-token-count",
}


def _demo_usage_type_filter() -> str:
    likes = " OR ".join(f"line_item_usage_type LIKE '%{frag}%'" for frag in DEMO_USAGE_TYPE_FRAGMENTS)
    return f"({likes})"


def _months_between(start, end) -> list[str]:
    """All billing_period partitions (YYYY-MM) a [start, end] window spans, inclusive."""
    months, y, m = [], start.year, start.month
    while (y, m) <= (end.year, end.month):
        months.append(f"{y:04d}-{m:02d}")
        m, y = (1, y + 1) if m == 12 else (m + 1, y)
    return months


def _build_athena_sql(billing_periods: list[str], window: tuple[str, str] | None = None) -> str:
    """CUR query over one or more billing_period partitions. When `window` (start, end) is
    given, additionally restrict to that half-open [start, end) sub-month timestamp range
    (same semantics as B2); otherwise return every day in the billing period(s)."""
    product_list = ", ".join(f"'{p}'" for p in BEDROCK_PRODUCT_CODES)
    bp_list = ", ".join(f"'{b}'" for b in billing_periods)
    window_clause = ""
    if window:
        start_sql, end_sql = window
        window_clause = (
            f"\n          AND line_item_usage_start_date >= TIMESTAMP '{start_sql}'"
            f"\n          AND line_item_usage_start_date <  TIMESTAMP '{end_sql}'"
        )
    return f"""
        SELECT
            CAST(date(line_item_usage_start_date) AS varchar) AS day,
            hour(line_item_usage_start_date) AS hour,
            line_item_usage_type,
            line_item_resource_id,
            {cur_tag_sql(PROJECT_TAG_KEY)} AS tag_project,
            {cur_tag_sql("team")} AS tag_team,
            COUNT(*)                      AS line_items,
            SUM(line_item_usage_amount)   AS usage_amount,
            SUM(line_item_unblended_cost) AS unblended_cost
        FROM {ATHENA_DATABASE}.{ATHENA_TABLE}
        WHERE billing_period IN ({bp_list})
          AND line_item_usage_account_id = '{AWS_ACCOUNT_ID}'
          AND line_item_product_code IN ({product_list})
          AND {_demo_usage_type_filter()}{window_clause}
        GROUP BY 1, 2, 3, 4, 5, 6
        ORDER BY day, hour, line_item_usage_type
    """.strip()


def _classify_usage_type(usage_type: str):
    """Classify into (tier, token_type, cross_region). Tries the real CUR fragments
    first (placeholders), then the synthetic fixture format ':<tier>-<fragment>'."""
    tier, token_type, routing = classify_cur_usage_type(usage_type)
    if tier is not None and token_type is not None:
        return tier, token_type, routing == "global"
    cross_region = usage_type.endswith("-cross-region-global")
    ftier = next((t for t in MODEL_TIERS if f":{t}-" in usage_type), None)
    ftoken = next((tt for tt, frag in USAGE_TYPE_TOKEN_FRAGMENT.items() if frag in usage_type), None)
    return ftier, ftoken, cross_region


def _run_athena(sql: str):
    import time

    import boto3
    client = boto3.client("athena", region_name=ATHENA_REGION)
    exec_id = client.start_query_execution(
        QueryString=sql, QueryExecutionContext={"Database": ATHENA_DATABASE},
        ResultConfiguration={"OutputLocation": ATHENA_S3_OUTPUT})["QueryExecutionId"]
    while True:
        state = client.get_query_execution(QueryExecutionId=exec_id)["QueryExecution"]["Status"]["State"]
        if state in ("SUCCEEDED", "FAILED", "CANCELLED"):
            break
        time.sleep(1)
    if state != "SUCCEEDED":
        raise RuntimeError(f"Athena query {exec_id} ended in state {state}")
    records, header = [], None
    for page in client.get_paginator("get_query_results").paginate(QueryExecutionId=exec_id):
        for r in page["ResultSet"]["Rows"]:
            values = [c.get("VarCharValue", "") for c in r["Data"]]
            if header is None:
                header = values
                continue
            records.append(dict(zip(header, values)))
    return exec_id, records


def _fetch_live_rows(billing_periods: list[str], window: tuple[str, str] | None = None):
    exec_id, records = _run_athena(_build_athena_sql(billing_periods, window))
    rows = [{
        "day": rec["day"][:10],
        "hour": int(rec["hour"]) if rec.get("hour") not in (None, "") else None,
        "line_item_usage_type": rec["line_item_usage_type"],
        "line_item_resource_id": rec.get("line_item_resource_id", "") or "",
        "tag_project": rec.get("tag_project", "") or "",
        "tag_team": rec.get("tag_team", "") or "",
        "line_items": int(rec.get("line_items") or 0),
        "usage_amount": float(rec["usage_amount"] or 0),
        "unblended_cost": float(rec["unblended_cost"] or 0),
    } for rec in records]
    return exec_id, rows


def run(mode: DemoMode, billing_period: str | None = None,
        window_start: str | None = None, window_end: str | None = None) -> dict:
    """Execute segment C (CUR/Athena billing plane). OPTIONAL/best-effort.

    Scope: a [window_start, window_end) sub-month range (like B2) when both are given --
    the spanned billing_period partitions are queried and restricted to that timestamp
    range. Otherwise the whole billing_period (--billing-period YYYY-MM, else the current
    UTC month) is scanned. LIVE-ONLY: empty result -> empty, never fixtures."""
    print(banner("Segment C: CUR / Athena (billing plane) [OPTIONAL/best-effort]"))
    print(f"Mode: {mode.describe()}")
    from datetime import datetime, timezone

    window = None
    if window_start and window_end:
        start = datetime.fromisoformat(window_start.replace("Z", "+00:00"))
        end = datetime.fromisoformat(window_end.replace("Z", "+00:00"))
        billing_periods = _months_between(start, end)
        window = (start.strftime("%Y-%m-%d %H:%M:%S"), end.strftime("%Y-%m-%d %H:%M:%S"))
        billing_period = ",".join(billing_periods)
    else:
        # No window: whole month, defaulting to the current UTC month (where recent
        # traffic lands).
        if not billing_period:
            billing_period = datetime.now(timezone.utc).strftime("%Y-%m")
        billing_periods = [billing_period]

    source = "live-athena"
    athena_query_id = None
    print(f"  scope: billing_period(s)={billing_periods}"
          + (f"  window=[{window[0]} .. {window[1]})" if window else "  (all days)"))
    rows = []
    try:
        athena_query_id, rows = _fetch_live_rows(billing_periods, window)
    except Exception as exc:
        print(f"  [warn] live Athena failed ({exc}).")
    if not rows:
        print("  [warn] Athena returned no rows.")

    live_units = source.startswith("live-athena")
    for row in rows:
        row["usage_amount"] = cur_amount_to_tokens(row["usage_amount"], live=live_units)

    pricing = load_pricing()
    per_tier = {t: {tt: {"billed_cost": 0.0, "usage_amount": 0, "recomputed_cost": 0.0}
                    for tt in TOKEN_TYPES} for t in MODEL_TIERS}
    per_tier_token_routing = {
        t: {tt: {"us": {"tokens": 0, "billed": 0.0}, "global": {"tokens": 0, "billed": 0.0}}
            for tt in TOKEN_TYPES} for t in MODEL_TIERS}
    cross_region_cost = in_region_cost = 0.0
    billed_days: set[str] = set()
    unclassified_rows = 0

    for row in rows:
        billed_days.add(row["day"])
        tier, token_type, cross_region = _classify_usage_type(row["line_item_usage_type"])
        if tier is None or token_type is None:
            unclassified_rows += 1
            continue
        cell = per_tier[tier][token_type]
        cell["billed_cost"] += row["unblended_cost"]
        cell["usage_amount"] += int(round(row["usage_amount"]))
        cell["recomputed_cost"] += pricing.cost_for_usage(tier, token_type, row["usage_amount"])
        routing = "global" if cross_region else "us"
        rcell = per_tier_token_routing[tier][token_type][routing]
        rcell["tokens"] += int(round(row["usage_amount"]))
        rcell["billed"] += row["unblended_cost"]
        if cross_region:
            cross_region_cost += row["unblended_cost"]
        else:
            in_region_cost += row["unblended_cost"]

    per_tier_totals = {}
    grand_billed = grand_recomputed = 0.0
    grand_tokens = {tt: 0 for tt in TOKEN_TYPES}
    for tier, tt_map in per_tier.items():
        tb = sum(c["billed_cost"] for c in tt_map.values())
        tr = sum(c["recomputed_cost"] for c in tt_map.values())
        tk = {tt: tt_map[tt]["usage_amount"] for tt in TOKEN_TYPES}
        per_tier_totals[tier] = {"billed_cost": tb, "recomputed_cost": tr, "tokens": tk}
        grand_billed += tb; grand_recomputed += tr
        for tt in TOKEN_TYPES:
            grand_tokens[tt] += tk[tt]

    payload = {
        "source": source, "billing_period": billing_period,
        "athena_query_id": athena_query_id,
        "billed_days": sorted(billed_days), "num_billed_days": len(billed_days),
        "per_tier": per_tier, "per_tier_totals": per_tier_totals,
        "totals": {"billed_cost": grand_billed, "recomputed_cost": grand_recomputed, "tokens": grand_tokens},
        "cross_region_cost": cross_region_cost, "in_region_cost": in_region_cost,
        "per_tier_token_routing": per_tier_token_routing,
        "usage_amount_unit": "tokens", "unclassified_rows": unclassified_rows,
        "caveat": "OPTIONAL/best-effort CUR path; usage-type strings are PLACEHOLDERS.",
    }
    save_checkpoint("c", payload)
    _print_summary(payload)
    return payload


def _print_summary(payload: dict) -> None:
    print(f"\n  source            : {payload['source']}")
    print(f"  billing period    : {payload['billing_period']}")
    print(f"  billed days       : {payload['num_billed_days']}")
    print("\n  authoritative billed cost by tier (all four token types):")
    for tier in MODEL_TIERS:
        t = payload["per_tier_totals"][tier]
        print(f"    {tier:<12} {usd(t['billed_cost'])}")
        for tt in TOKEN_TYPES:
            cell = payload["per_tier"][tier][tt]
            print(f"      {tt:<14} tokens={cell['usage_amount']:>14,}  billed={usd(cell['billed_cost'])}")
    tot = payload["totals"]
    print(f"\n    {'TOTAL billed':<28} {usd(tot['billed_cost'])}")
    print(f"    {'  in-region (us) billed':<28} {usd(payload['in_region_cost'])}")
    print(f"    {'  cross-region-global billed':<28} {usd(payload['cross_region_cost'])}")
    if payload["unclassified_rows"]:
        print(f"\n  [warn] {payload['unclassified_rows']} row(s) could not be classified.")
    print("\n  checkpoint        : checkpoints/seg_c.json")

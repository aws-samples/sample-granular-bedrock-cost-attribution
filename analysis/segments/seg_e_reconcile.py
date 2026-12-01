"""
seg_e_reconcile.py: Segment E — RECONCILE + GAPS. OPTIONAL/best-effort.

Holds two numbers for the same month:
  * ESTIMATE : fast-plane cost = usage tokens (seg_a) priced with pricing.csv.
  * BILLED   : authoritative CUR cost (seg_c), delayed (tail days may not land).

They do NOT match. This segment computes the RESIDUAL (estimate - billed) and
attributes it to the documented seeded causes:
  gap 1  usage>billing for the unlanded CUR days   (estimate ABOVE billed)
  gap 4  cross-region discount: global rows billed ~9% below the in-region rate,
         so an in-region estimate over-prices them (estimate ABOVE billed)
  gap 3  four-token-type effect: how much is missed summing only input+output
  gap 2  unattributable requests: a caveat on per-team reconciliation, not a $ gap

############################# CAVEAT ########################################
OPTIONAL/best-effort. Reconciliation depends on the CUR path (seg_c), whose
usage-type strings are PLACEHOLDERS. The live reconciliation / proof / forward
test of the source engine is intentionally NOT ported here (requires a real CUR
export + locked predictions); only the offline answer-key reconciliation is.
############################################################################

Reads checkpoints/seg_a.json, seg_c.json (and seg_b.json for the gap-2 caveat).
Writes checkpoints/seg_e.json.
"""

from __future__ import annotations

from common import (
    MODEL_TIERS,
    TOKEN_TYPES,
    DemoMode,
    banner,
    load_checkpoint,
    load_pricing,
    save_checkpoint,
    usd,
)

CROSS_REGION_PRICE_FACTOR = 1.0 / 1.1
CW_METRIC_NAMES = {
    "input": "InputTokenCount", "output": "OutputTokenCount",
    "cache_read": "CacheReadInputTokenCount", "cache_write": "CacheWriteInputTokenCount",
}


def _sum_tokens(rows, only_days=None):
    out = {tier: {tt: 0 for tt in TOKEN_TYPES} for tier in MODEL_TIERS}
    for row in rows:
        if only_days is not None and row["date"] not in only_days:
            continue
        tier = row["model_tier"]
        out.setdefault(tier, {tt: 0 for tt in TOKEN_TYPES})
        for tt in TOKEN_TYPES:
            out[tier][tt] += int(row[CW_METRIC_NAMES[tt]])
    return out


def _estimate_cost(pricing, tokens_by_tier) -> float:
    total = 0.0
    for tier in MODEL_TIERS:
        for tt in TOKEN_TYPES:
            total += pricing.cost_for_usage(tier, tt, tokens_by_tier[tier].get(tt, 0))
    return total


def run(mode: DemoMode, billing_period: str | None = None) -> dict:
    """Execute segment E (offline reconciliation + gaps). OPTIONAL/best-effort."""
    print(banner("Segment E: reconcile + gaps (estimate vs billed) [OPTIONAL/best-effort]"))
    print(f"Mode: {mode.describe()}")

    seg_a = load_checkpoint("a")
    seg_c = load_checkpoint("c")
    pricing = load_pricing()

    daily_rows = seg_a["daily_rows"]
    billed_days = set(seg_c["billed_days"])
    all_days = set(seg_a["days"])
    unlanded_days = sorted(all_days - billed_days)

    tokens_all = _sum_tokens(daily_rows)
    tokens_landed = _sum_tokens(daily_rows, only_days=billed_days)
    estimate_all = _estimate_cost(pricing, tokens_all)
    estimate_landed = _estimate_cost(pricing, tokens_landed)
    billed = float(seg_c["totals"]["billed_cost"])

    residual = estimate_all - billed
    gap1_unlanded_estimate = estimate_all - estimate_landed
    cross_region_billed = float(seg_c.get("cross_region_cost", 0.0))
    gap4_cross_region_discount = cross_region_billed * (1.0 / CROSS_REGION_PRICE_FACTOR - 1.0)
    explained = gap1_unlanded_estimate + gap4_cross_region_discount
    unexplained = residual - explained

    est_inout = est_cache = 0.0
    for tier in MODEL_TIERS:
        for tt in ("input", "output"):
            est_inout += pricing.cost_for_usage(tier, tt, tokens_all[tier].get(tt, 0))
        for tt in ("cache_read", "cache_write"):
            est_cache += pricing.cost_for_usage(tier, tt, tokens_all[tier].get(tt, 0))

    try:
        seg_b = load_checkpoint("b")
        unattributable_requests = int(seg_b["unattributed_team"]["requests"])
        attribution_coverage = float(seg_b["attribution_coverage"])
    except Exception:
        unattributable_requests = attribution_coverage = None

    payload = {
        "billing_period": seg_c.get("billing_period"),
        "estimate_all_days": estimate_all, "estimate_landed_days": estimate_landed,
        "billed": billed, "residual": residual, "unlanded_days": unlanded_days,
        "causes": {"gap1_unlanded_estimate": gap1_unlanded_estimate,
                   "gap4_cross_region_discount": gap4_cross_region_discount},
        "explained": explained, "unexplained": unexplained,
        "gap3_four_token": {"estimate_input_output_only": est_inout,
                            "estimate_cache_read_write": est_cache,
                            "missed_if_ignored": est_cache},
        "gap2_caveat": {"unattributable_requests": unattributable_requests,
                        "attribution_coverage": attribution_coverage},
    }
    save_checkpoint("e", payload)
    _print_summary(payload)
    return payload


def _print_summary(payload: dict) -> None:
    print("\n  NOTE: 'estimate' is log/metric-DERIVED (tokens x pricing.csv placeholders),")
    print("        NOT invoice-accurate. 'billed' is the CUR (also placeholder usage types).")
    print("\n  Reconciliation table:")
    print(f"    {'estimate (all days)':<34}{usd(payload['estimate_all_days']):>14}")
    print(f"    {'billed (CUR, landed days)':<34}{usd(payload['billed']):>14}")
    print(f"    {'residual (estimate - billed)':<34}{usd(payload['residual']):>14}")
    print("    " + "-" * 48)
    c = payload["causes"]
    print(f"    {'+ gap1 unlanded-days estimate':<34}{usd(c['gap1_unlanded_estimate']):>14}")
    print(f"    {'+ gap4 cross-region discount':<34}{usd(c['gap4_cross_region_discount']):>14}")
    print(f"    {'= explained residual':<34}{usd(payload['explained']):>14}")
    print(f"    {'unexplained remainder':<34}{usd(payload['unexplained']):>14}")
    g3 = payload["gap3_four_token"]
    print("\n  gap 3: four-token-type trap (on the estimate):")
    print(f"    input+output only         : {usd(g3['estimate_input_output_only'])}")
    print(f"    cache-read+cache-write    : {usd(g3['estimate_cache_read_write'])}")
    print(f"    MISSED if you ignore cache: {usd(g3['missed_if_ignored'])}")
    g2 = payload["gap2_caveat"]
    if g2["attribution_coverage"] is not None:
        print("\n  gap 2: attribution caveat (per-team reconciliation):")
        print(f"    {g2['unattributable_requests']:,} unattributable requests; "
              f"coverage {g2['attribution_coverage']:.2%}")
    print(f"\n  unlanded days (in metrics, not yet in CUR): {payload['unlanded_days']}")
    print("\n  checkpoint : checkpoints/seg_e.json")

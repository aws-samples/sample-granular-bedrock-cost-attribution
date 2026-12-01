#!/usr/bin/env python3
"""
run_analysis.py: entry point for the aim3311-code-talk Bedrock cost LOG-ANALYSIS engine.

Reads Bedrock model-invocation logs and attributes dollars per USER, per AGENT/APP,
per MODEL and per TIER (an app with no real agent, e.g. llm-summarizer, is reported
AS an agent -- there is no separate per-app table). Two tiers: frontier = Claude Sonnet 5,
efficient = Nova 2 Lite. The mandatory filter is requestMetadata.project = 'aim3311'.

LIVE-ONLY: every segment queries real AWS (CloudWatch, Logs Insights, Athena) using the
ambient boto3 session (export AWS_PROFILE). There are NO fixtures and no fallback -- an empty
log group / CUR is shown as empty, never as synthetic data.

Segments:
    A  usage metrics   (CloudWatch AWS/Bedrock)            [cross-check source]
    B  invocation logs (per-user/agent/model attribution + LIST/CALIBRATED $)  PRIMARY / headline
    C  CUR / Athena    (billing plane)                     OPTIONAL/best-effort
    D  attribution join (IAM-principal-native)             OPTIONAL/best-effort
    E  reconcile + gaps (estimate vs billed)               OPTIONAL/best-effort

Usage (requires AWS creds):
    uv run python analysis/run_analysis.py                       # FAST plane (A,B) headline
    uv run python analysis/run_analysis.py --segment ALL
    uv run python analysis/run_analysis.py --segment B --window-start ... --window-end ...
"""

from __future__ import annotations

import argparse
import sys

from common import DemoMode, banner, load_checkpoint, usd  # noqa: F401
from segments import (
    seg_a_usage_metrics,
    seg_b_invocation_logs,
    seg_c_cur_athena,
    seg_d_attribution,
    seg_e_reconcile,
)

# Default run: fast usage plane (the PRIMARY deliverable). B carries the per-dimension
# LIST/CALIBRATED dollars (the headline), so there is no separate B2.
FAST_PLANE = ("A", "B")
# Full pipeline including the OPTIONAL/best-effort CUR path.
ALL_SEGMENTS = ("A", "B", "C", "D", "E")


def _run_segment(letter: str, mode: DemoMode, args) -> None:
    if letter == "A":
        seg_a_usage_metrics.run(mode, window_start=args.window_start, window_end=args.window_end)
    elif letter == "B":
        seg_b_invocation_logs.run(mode, window_start=args.window_start, window_end=args.window_end)
    elif letter == "C":
        seg_c_cur_athena.run(mode, billing_period=args.billing_period,
                             window_start=args.window_start, window_end=args.window_end)
    elif letter == "D":
        seg_d_attribution.run(mode, billing_period=args.billing_period,
                              window_start=args.window_start, window_end=args.window_end)
    elif letter == "E":
        seg_e_reconcile.run(mode, billing_period=args.billing_period)


def _print_headline() -> None:
    """Print the headline per-user / per-agent/app / per-model / per-tier dollar
    tables from seg B's checkpoint (the deliverable)."""
    try:
        b = load_checkpoint("b")
    except Exception as exc:
        print(f"  [warn] no seg_b checkpoint to summarize ({exc}).")
        return
    f = lambda x: f"{x:,.6f}"
    print(banner("HEADLINE: dollars by project / agent/app / model / team / user"))
    print(f"  source: {b['source']}   list rates: PLACEHOLDERS   "
          f"ratio: " + ", ".join(f"{t}={b['per_tier_ratio'][t]:.4f}" for t in b['per_tier_ratio']))
    t = b["totals"]
    print(f"  TOTAL: requests={t['requests']:,}  list=${f(t['list_usd'])}  calibrated=${f(t['calibrated_usd'])}")
    names = b.get("project_names") or {}
    for title, key in (("PER PROJECT (null = no named Bedrock project)", "per_project"),
                       ("PER AGENT/APP", "per_agent"), ("PER MODEL", "per_model"),
                       ("PER TEAM", "per_team"), ("PER USER", "per_user")):
        table = b.get(key, {})
        labels = {k: seg_b_invocation_logs.dim_label(k, names) for k in table}
        w = max([30, *(len(v) + 2 for v in labels.values())])
        print(f"\n  {title}:")
        print(f"    {'key':<{w}}{'requests':>10}{'list $':>16}{'calibrated $':>16}")
        for k in sorted(table, key=lambda k: -table[k]["calibrated_usd"]):
            v = table[k]
            print(f"    {labels[k]:<{w}}{v['requests']:>10,}{f(v['list_usd']):>16}{f(v['calibrated_usd']):>16}")


def parse_args(argv=None):
    p = argparse.ArgumentParser(
        prog="run_analysis.py",
        description="aim3311-code-talk: attribute Bedrock dollars per user/agent/model from logs.")
    p.add_argument("--segment", choices=(*ALL_SEGMENTS, "FAST", "ALL"), default="FAST",
                   help="Which segment(s) to run. FAST=A,B (default); ALL=A,B,C,D,E.")
    p.add_argument("--billing-period", default=None, help="(C/D/E) CUR billing period YYYY-MM.")
    p.add_argument("--window-start", default=None, help="(A/B/C/D) ISO UTC window start.")
    p.add_argument("--window-end", default=None, help="(A/B/C/D) ISO UTC window end.")
    # The analysis is LIVE-ONLY (no fixtures). --live is accepted for backwards
    # compatibility but is a no-op; there is no offline mode.
    p.add_argument("--live", action="store_true", help="(no-op; the tool is always live)")
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    mode = DemoMode(live=True)

    segments = {"FAST": FAST_PLANE, "ALL": ALL_SEGMENTS}.get(args.segment, (args.segment,))
    print(banner(f"Run: segments {', '.join(segments)}  |  {mode.describe()}"))
    for letter in segments:
        _run_segment(letter, mode, args)

    # The headline tables come from B; print them whenever B ran.
    if "B" in segments:
        _print_headline()
    return 0


if __name__ == "__main__":
    sys.exit(main())

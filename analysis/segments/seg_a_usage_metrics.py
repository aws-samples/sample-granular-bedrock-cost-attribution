"""
seg_a_usage_metrics.py: Segment A — USAGE METRICS (CloudWatch AWS/Bedrock).

Fast usage plane, part 1. Pulls AWS/Bedrock CloudWatch metrics for the two model
tiers and rolls them up per tier per day: Invocations + the four token-count
metrics. This is a cross-check source for seg B2's logs-derived dollars.

LIVE-ONLY: cloudwatch.get_metric_data over the demo ModelIds (system inference
profiles + agent profile IDs). No datapoints -> reported as empty, never fixtures.

Per-PROJECT (Amazon Bedrock Projects) uses the (ProjectId, ModelId) series. Named projects
are counted for every model; project = null is demo-model traffic outside a named project
(the `default` project plus anything from before Projects), i.e. the model's total minus
its named-project series.

Writes checkpoints/seg_a.json. boto3 is imported lazily.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from common import (
    MODEL_TIERS,
    TOKEN_TYPES,
    DemoMode,
    banner,
    save_checkpoint,
)
from config import (
    TIER_MODEL_ID,
    TIER_MODEL_ID_GLOBAL,
    bedrock_project_names,
    demo_profile_arn_metadata,
    named_project_id,
)

CW_NAMESPACE = "AWS/Bedrock"
CW_METRIC_NAMES = {
    "invocations": "Invocations",
    "input": "InputTokenCount",
    "output": "OutputTokenCount",
    "cache_read": "CacheReadInputTokenCount",
    "cache_write": "CacheWriteInputTokenCount",
}

# System-profile ids per tier (direct-to-model calls, e.g. the summarizer).
TIER_SYSTEM_MODEL_IDS: dict[str, list[str]] = {
    tier: [m for m in (TIER_MODEL_ID[tier], TIER_MODEL_ID_GLOBAL[tier])
           if m and not m.startswith("generic.")] or [TIER_MODEL_ID[tier]]
    for tier in MODEL_TIERS
}


def _profile_dimensions() -> dict[str, dict]:
    """Agent application-inference-profile CloudWatch ModelId (= 12-char ARN suffix)
    -> {tier, agent, routing}. Empty offline (no profile ARNs configured)."""
    out: dict[str, dict] = {}
    for arn, meta in demo_profile_arn_metadata().items():
        pid = arn.rsplit("/", 1)[-1]
        out[pid] = {"tier": meta["tier"], "agent": meta["agent"], "routing": meta["routing"]}
    return out


def _period_for(start: datetime, end: datetime) -> int:
    """Finest CloudWatch period valid for the window, so short windows aren't swallowed by a
    daily bucket. 1-minute data is kept 15 days and 5-minute data 63 days; beyond that, hourly.
    Datapoints are re-bucketed by day in Python, so the period only affects resolution."""
    age, span = datetime.now(timezone.utc) - start, end - start
    if age <= timedelta(days=15) and span <= timedelta(days=2):
        return 60
    if age <= timedelta(days=63) and span <= timedelta(days=10):
        return 300
    return 3600


def _build_metric_data_queries(period: int) -> tuple[list[dict], dict[str, dict]]:
    """Build MetricDataQueries: PRIMARY = agent profile IDs; SECONDARY = system
    profile ids. Sum stat; results routed back by colon-free query Id."""
    queries: list[dict] = []
    id_map: dict[str, dict] = {}
    qid = 0

    def add(model_id: str, meta: dict):
        nonlocal qid
        for key, metric_name in CW_METRIC_NAMES.items():
            qk = f"q{qid}"
            id_map[qk] = {**meta, "key": key}
            queries.append({
                "Id": qk,
                "Label": f"{meta['tier']} {key}",
                "MetricStat": {
                    "Metric": {
                        "Namespace": CW_NAMESPACE,
                        "MetricName": metric_name,
                        "Dimensions": [{"Name": "ModelId", "Value": model_id}],
                    },
                    "Period": period,
                    "Stat": "Sum",
                },
                "ReturnData": True,
            })
            qid += 1

    for pid, meta in _profile_dimensions().items():
        add(pid, {"tier": meta["tier"], "agent": meta["agent"], "model_id": pid,
                  "routing": meta["routing"], "source": "profile"})
    for tier, ids in TIER_SYSTEM_MODEL_IDS.items():
        for mid in ids:
            routing = "global" if mid.startswith("global.") else "us"
            add(mid, {"tier": tier, "agent": None, "model_id": mid,
                      "routing": routing, "source": "system"})
    return queries, id_map


def _empty_usage() -> dict:
    return {k: 0 for k in ("invocations", *TOKEN_TYPES)}


def _fetch_projects(client, start: datetime, end: datetime, period: int, model_totals: dict) -> dict:
    """{project id | None: usage} from the (ProjectId, ModelId) series. ListMetrics only
    returns series with data in roughly the last two weeks."""
    pairs = set()
    for page in client.get_paginator("list_metrics").paginate(
            Namespace=CW_NAMESPACE, MetricName="Invocations", Dimensions=[{"Name": "ProjectId"}]):
        for m in page["Metrics"]:
            d = {x["Name"]: x["Value"] for x in m["Dimensions"]}
            if set(d) == {"ProjectId", "ModelId"} and named_project_id(d["ProjectId"]):
                pairs.add((d["ProjectId"], d["ModelId"]))

    queries, id_map = [], {}
    for pid, model_id in sorted(pairs):
        for key, metric_name in CW_METRIC_NAMES.items():
            qk = f"p{len(queries)}"
            id_map[qk] = (pid, model_id, key)
            queries.append({"Id": qk, "ReturnData": True, "MetricStat": {
                "Metric": {"Namespace": CW_NAMESPACE, "MetricName": metric_name,
                           "Dimensions": [{"Name": "ProjectId", "Value": pid},
                                          {"Name": "ModelId", "Value": model_id}]},
                "Period": period, "Stat": "Sum"}})

    per_project: dict = {}
    named_by_model: dict = {}
    for i in range(0, len(queries), 500):  # GetMetricData max 500 queries per call
        kwargs = {"MetricDataQueries": queries[i:i + 500], "StartTime": start, "EndTime": end}
        while True:
            resp = client.get_metric_data(**kwargs)
            for r in resp.get("MetricDataResults", []):
                pid, model_id, key = id_map[r["Id"]]
                total = int(sum(r.get("Values", [])))
                per_project.setdefault(pid, _empty_usage())[key] += total
                named_by_model.setdefault(model_id, _empty_usage())[key] += total
            if not resp.get("NextToken"):
                break
            kwargs["NextToken"] = resp["NextToken"]

    # ListMetrics finds series active in the last ~2 weeks; drop ones with nothing in the window.
    per_project = {k: v for k, v in per_project.items() if any(v.values())}
    null = _empty_usage()
    for model_id, tot in model_totals.items():
        named = named_by_model.get(model_id, {})
        for k in null:
            null[k] += max(0, int(tot.get(k, 0)) - named.get(k, 0))
    if any(null.values()):
        per_project[None] = null
    return per_project


def _fetch_live(start: datetime, end: datetime, period: int):
    """cloudwatch.get_metric_data -> (daily_rows, breakdown, system_dims, per_project)."""
    import boto3

    from config import AWS_REGION
    client = boto3.client("cloudwatch", region_name=AWS_REGION)
    queries, id_map = _build_metric_data_queries(period)
    acc: dict[tuple[str, str], dict[str, float]] = {}
    bd: dict[tuple[str, str, str], dict[str, float]] = {}
    sysbd: dict[tuple[str, str, str], dict[str, float]] = {}
    model_totals: dict[str, dict[str, float]] = {}
    next_token = None
    while True:
        kwargs = {"MetricDataQueries": queries, "StartTime": start,
                  "EndTime": end, "ScanBy": "TimestampAscending"}
        if next_token:
            kwargs["NextToken"] = next_token
        resp = client.get_metric_data(**kwargs)
        for result in resp.get("MetricDataResults", []):
            meta = id_map[result["Id"]]
            tier, key = meta["tier"], meta["key"]
            total = sum(result.get("Values", []))
            mt = model_totals.setdefault(meta["model_id"], {})
            mt[key] = mt.get(key, 0.0) + total
            for ts, value in zip(result.get("Timestamps", []), result.get("Values", [])):
                day_iso = ts.astimezone(timezone.utc).date().isoformat()
                acc.setdefault((tier, day_iso), {}).setdefault(key, 0.0)
                acc[(tier, day_iso)][key] += value
                if meta["source"] == "system":
                    sk = (tier, meta["routing"], day_iso)
                    sysbd.setdefault(sk, {}).setdefault(key, 0.0)
                    sysbd[sk][key] += value
            if meta["source"] == "profile" and total:
                agent = meta["agent"] or "-"
                bkey = (agent, tier, meta["routing"])
                bd.setdefault(bkey, {}).setdefault(key, 0.0)
                bd[bkey][key] += total
        next_token = resp.get("NextToken")
        if not next_token:
            break
    rows: list[dict] = []
    for (tier, day_iso), bucket in sorted(acc.items()):
        rows.append({
            "date": day_iso, "namespace": CW_NAMESPACE, "model_tier": tier,
            CW_METRIC_NAMES["invocations"]: int(bucket.get("invocations", 0)),
            CW_METRIC_NAMES["input"]: int(bucket.get("input", 0)),
            CW_METRIC_NAMES["output"]: int(bucket.get("output", 0)),
            CW_METRIC_NAMES["cache_read"]: int(bucket.get("cache_read", 0)),
            CW_METRIC_NAMES["cache_write"]: int(bucket.get("cache_write", 0)),
        })
    breakdown = {
        f"{agent}|{tier}|{routing}": {
            "agent": agent, "tier": tier, "routing": routing,
            "invocations": int(v.get("invocations", 0)),
            **{tt: int(v.get(tt, 0)) for tt in TOKEN_TYPES},
        }
        for (agent, tier, routing), v in sorted(bd.items())
    }
    system_dims = {
        f"{tier}|{routing}|{day}": {
            "tier": tier, "routing": routing, "day": day,
            "invocations": int(v.get("invocations", 0)),
            **{tt: int(v.get(tt, 0)) for tt in TOKEN_TYPES},
        }
        for (tier, routing, day), v in sorted(sysbd.items())
    }
    return rows, breakdown, system_dims, _fetch_projects(client, start, end, period, model_totals)


def run(mode: DemoMode, window_start: str | None = None, window_end: str | None = None) -> dict:
    """Execute segment A. Returns the checkpoint payload (also persisted).

    Scope: a [window_start, window_end) ISO-UTC range when both are given, else the 32 UTC
    days ending at the end of today."""
    print(banner("Segment A: usage metrics (CloudWatch AWS/Bedrock)"))
    print(f"Mode: {mode.describe()}")
    # LIVE-ONLY: query CloudWatch; empty/errors are reported as empty, never fixtures.
    source = "live-cloudwatch"
    breakdown: dict = {}
    system_dims: dict = {}
    if window_start and window_end:
        start = datetime.fromisoformat(window_start.replace("Z", "+00:00"))
        end = datetime.fromisoformat(window_end.replace("Z", "+00:00"))
    else:
        now = datetime.now(timezone.utc)
        end = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        start = end - timedelta(days=32)
    period = _period_for(start, end)
    print(f"  window: {start.isoformat()} .. {end.isoformat()}  (CloudWatch period {period}s)")
    rows = []
    per_project: dict = {}
    try:
        rows, breakdown, system_dims, per_project = _fetch_live(start, end, period)
    except Exception as exc:
        print(f"  [warn] live CloudWatch call failed ({exc}).")
    if not rows:
        print("  [warn] CloudWatch returned no datapoints.")

    per_tier = {t: {k: 0 for k in ("invocations", *TOKEN_TYPES)} for t in MODEL_TIERS}
    days: set[str] = set()
    for row in rows:
        tier = row["model_tier"]
        per_tier.setdefault(tier, {k: 0 for k in ("invocations", *TOKEN_TYPES)})
        days.add(row["date"])
        per_tier[tier]["invocations"] += row[CW_METRIC_NAMES["invocations"]]
        for tt in TOKEN_TYPES:
            per_tier[tier][tt] += row[CW_METRIC_NAMES[tt]]
    grand = {k: 0 for k in ("invocations", *TOKEN_TYPES)}
    for tt_totals in per_tier.values():
        for k, v in tt_totals.items():
            grand[k] += v

    payload = {
        "source": source, "namespace": CW_NAMESPACE,
        "window_start": start.isoformat(), "window_end": end.isoformat(), "period_s": period,
        "num_days": len(days), "days": sorted(days),
        "per_project": per_project,
        "project_names": bedrock_project_names() if any(k is not None for k in per_project) else {},
        "per_tier": per_tier, "totals": grand,
        "per_agent_routing": breakdown, "system_dims": system_dims,
        "daily_rows": rows,
    }
    save_checkpoint("a", payload)
    _print_summary(payload)
    return payload


def _print_summary(payload: dict) -> None:
    print(f"\n  source        : {payload['source']}")
    print(f"  days observed : {payload['num_days']}")
    names = payload.get("project_names") or {}
    projects = payload.get("per_project") or {}
    labels = {k: "null" if k is None else (f"{k} ({names[k]})" if k in names else k) for k in projects}
    w = max([12, *(len(v) + 2 for v in labels.values())])
    print("\n  per-project usage (Bedrock Projects; named projects = all models,"
          " null = demo models outside a named project):")
    print(f"    {'project':<{w}}{'invocations':>14}{'input':>16}{'output':>16}{'cache_read':>16}{'cache_write':>16}")
    for k, t in sorted(projects.items(), key=lambda kv: -kv[1]["invocations"]):
        print(f"    {labels[k]:<{w}}{t['invocations']:>14,}{t['input']:>16,}"
              f"{t['output']:>16,}{t['cache_read']:>16,}{t['cache_write']:>16,}")
    print("\n  per-tier usage (fast plane):")
    print(f"    {'tier':<12}{'invocations':>14}{'input':>16}{'output':>16}{'cache_read':>16}{'cache_write':>16}")
    for tier, t in payload["per_tier"].items():
        print(f"    {tier:<12}{t['invocations']:>14,}{t['input']:>16,}"
              f"{t['output']:>16,}{t['cache_read']:>16,}{t['cache_write']:>16,}")
    g = payload["totals"]
    print(f"    {'TOTAL':<12}{g['invocations']:>14,}{g['input']:>16,}"
          f"{g['output']:>16,}{g['cache_read']:>16,}{g['cache_write']:>16,}")
    print("\n  checkpoint    : checkpoints/seg_a.json")

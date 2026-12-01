"""
seg_b_invocation_logs.py: Segment B — INVOCATION LOGS (attribution).

THE HEADLINE segment. The model-invocation logs give the ATTRIBUTION dimensions
this demo cares about: per-USER, per-AGENT/APP, per-MODEL, per-TIER, per-TEAM and
per-identity token totals (plus request counts), across all four token types. An
app with no real agent (e.g. llm-summarizer) is reported AS an agent, so there is
no separate per-app table. Blank-team records roll into an UNATTRIBUTED bucket.

Each bucket also carries LIST and CALIBRATED dollars, priced per (tier, routing):
LIST = tokens x routing-aware rate (pricing_list.csv); CALIBRATED = LIST x the
per-tier charged/list ratio (calibration/*.json). Pricing is linear in tokens, so
pricing at this aggregation equals per-request pricing.

requestMetadata keys parsed/grouped on: project, app, agent, model, tier, user,
team, routing, env. The mandatory demo filter is project = 'aim3311'.

Per-PROJECT (Amazon Bedrock Projects) comes from the record's top-level projectArn, not
requestMetadata. Calls in the account's `default` project are reported as null. Traffic in a
named project is in scope even when it isn't one of the demo models.

Attribution shapes:
  * agents (product_qa_agent, sre_agent): modelId = application-inference-profile
    ARN; identity = per-user federated session.
  * llm-summarizer: modelId = system profile (us.amazon.nova-2-lite-v1:0),
    agent='none', app='llm-summarizer'; attributed by its IAM principal.

LIVE-ONLY: CloudWatch Logs Insights over the Bedrock log group. No rows -> reported as
empty, never fixtures.

Writes checkpoints/seg_b.json. boto3 imported lazily.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from common import (
    MODEL_TIERS,
    TOKEN_TYPES,
    UNATTRIBUTED,
    DemoMode,
    banner,
    save_checkpoint,
)
from config import (
    AWS_REGION,
    PROJECT_TAG_VALUE,
    bedrock_project_names,
    demo_model_ids,
    demo_modelid_to_tier,
    invocation_log_group,
    named_project_id,
    normalize_tier,
)

MODEL_ID_TO_TIER = dict(demo_modelid_to_tier())
DEMO_MODEL_IDS = set(demo_model_ids())

# The attribution dimensions we build headline tables for. The 'app' dimension is folded
# into 'agent' (an app with no agent, e.g. llm-summarizer, is reported AS an agent), so the
# agent table is really "per-agent/app". 'bedrock_project' is the Amazon Bedrock project id
# from the log record's projectArn (None = no named project); it is reported as per-project.
DIMS = ("user", "agent", "bedrock_project", "model", "tier", "team")


def _tier_for_model_id(model_id: str) -> str:
    """Map a real modelId back to its tier label; 'unpriced' for models outside the demo
    tiers (e.g. other models used in a named Bedrock project) -- they have no LIST rate."""
    return MODEL_ID_TO_TIER.get(model_id, "unpriced")


def _is_demo_record(project: str, model_id: str, tier: str = "",
                    bedrock_project: str | None = None) -> bool:
    """Demo traffic if requestMetadata.project == the demo project, OR the call ran in a
    named Bedrock project, OR modelId is a demo profile/system id, OR it already resolves
    to a known tier. Other in-region workloads match none of these."""
    if project and project == PROJECT_TAG_VALUE:
        return True
    if bedrock_project:
        return True
    if DEMO_MODEL_IDS and model_id in DEMO_MODEL_IDS:
        return True
    if model_id in MODEL_ID_TO_TIER:
        return True
    return tier in MODEL_TIERS


LOGS_INSIGHTS_QUERY = """
fields
    modelId,
    requestMetadata.project as project,
    requestMetadata.app as app,
    requestMetadata.agent as agent,
    requestMetadata.model as model,
    requestMetadata.tier as tier,
    requestMetadata.user as user,
    requestMetadata.team as team,
    requestMetadata.routing as routing,
    identity.arn as identity_arn,
    projectArn as project_arn,
    input.inputTokenCount as in_tok,
    output.outputTokenCount as out_tok,
    input.cacheReadInputTokenCount as cr_tok,
    input.cacheWriteInputTokenCount as cw_tok
| filter project = '{project}'
    or modelId in [{model_id_list}]
    or project_arn like /:project\/proj_/
| stats
    count(*) as requests,
    sum(in_tok) as input_sum,
    sum(out_tok) as output_sum,
    sum(cr_tok) as cache_read_sum,
    sum(cw_tok) as cache_write_sum
    by user, agent, model, app, tier, team, modelId, identity_arn, routing, project_arn
""".strip()


def _build_logs_insights_query() -> str:
    model_id_list = ", ".join(f"'{m}'" for m in sorted(DEMO_MODEL_IDS))
    return LOGS_INSIGHTS_QUERY.format(project=PROJECT_TAG_VALUE, model_id_list=model_id_list)


def _empty_bucket() -> dict:
    return {"requests": 0, **{tt: 0 for tt in TOKEN_TYPES},
            "list_usd": 0.0, "calibrated_usd": 0.0}


def _acquire_pricing(mode: DemoMode, end: datetime):
    """LIVE LIST rates (pricing_list.csv) + calibration ratio (calibration/*.json), so B's
    Returns (list_rates, ratio, rate_source, calibration_desc)."""
    from config import latest_calibration_file, load_list_rates_per_token
    list_rates = load_list_rates_per_token()
    usage_date = (end - timedelta(seconds=1)).date().isoformat()
    cal_file, cal_json, _ = latest_calibration_file(usage_date)
    if cal_json:
        ratio = {t: cal_json["per_tier"][t]["weighted_ratio"] for t in MODEL_TIERS}
    else:
        ratio = {t: 1.0 for t in MODEL_TIERS}
        cal_file = "(none found; ratio=1.0)"
    return list_rates, ratio, "pricing_list.csv (routing-aware)", cal_file


def _routing_of(f: dict) -> str:
    """Routing label for a record: explicit requestMetadata.routing, else inferred from a
    global.* modelId, else 'us'."""
    r = (f.get("routing") or "").strip()
    if r:
        return r
    m = f.get("model_id") or ""
    if m.startswith("global.") or ".global." in m:
        return "global"
    return "us"


def _price_tokens(toks: dict, tier: str, routing: str, list_rates: dict, ratio: dict):
    """(list_usd, calibrated_usd) for one bucket of token sums. Unpriceable tier/routing
    (not in the rate table) yields 0.0 so attribution still shows the tokens."""
    rate = list_rates.get((tier, routing)) or list_rates.get((tier, "us"))
    if not rate:
        return 0.0, 0.0
    lusd = sum(toks[tt] * rate[tt] for tt in TOKEN_TYPES)
    return lusd, lusd * ratio.get(tier, 1.0)


def _extract_cache(rec: dict) -> tuple[int, int]:
    """(cache_read, cache_write) checking record root, then input.*, then nested usage."""
    cr = rec.get("cacheReadInputTokenCount")
    cw = rec.get("cacheWriteInputTokenCount")
    if cr is None and cw is None:
        inp = rec.get("input") or {}
        cr = inp.get("cacheReadInputTokenCount")
        cw = inp.get("cacheWriteInputTokenCount")
    if cr is None and cw is None:
        usage = ((rec.get("output") or {}).get("outputBodyJson") or {}).get("usage") or {}
        cr = usage.get("cacheReadInputTokens")
        cw = usage.get("cacheWriteInputTokens")
    return int(cr or 0), int(cw or 0)


def _record_fields(rec: dict) -> dict:
    """Normalize a raw invocation-log record to the fields we aggregate on."""
    md = rec.get("requestMetadata") or {}
    model_id = rec.get("modelId", "")
    cr, cw = _extract_cache(rec)
    tier = normalize_tier((md.get("tier") or "").strip()) or _tier_for_model_id(model_id)
    return {
        "project": (md.get("project") or "").strip(),
        "app": (md.get("app") or "").strip(),
        "agent": (md.get("agent") or "").strip(),
        "model": (md.get("model") or "").strip(),
        "tier": tier,
        "user": (md.get("user") or "").strip(),
        "team": (md.get("team") or "").strip(),
        "routing": (md.get("routing") or "").strip(),
        "identity_arn": (rec.get("identity") or {}).get("arn", ""),
        "bedrock_project": named_project_id(rec.get("projectArn")),
        "model_id": model_id,
        "input": int(rec["input"]["inputTokenCount"]),
        "output": int(rec["output"]["outputTokenCount"]),
        "cache_read": cr,
        "cache_write": cw,
    }


def _fetch_live_records(log_group: str, start: datetime, end: datetime):
    import time

    import boto3
    client = boto3.client("logs", region_name=AWS_REGION)
    qid = client.start_query(
        logGroupName=log_group, startTime=int(start.timestamp()),
        endTime=int(end.timestamp()), queryString=_build_logs_insights_query(),
    )["queryId"]
    while True:
        resp = client.get_query_results(queryId=qid)
        if resp["status"] in ("Complete", "Failed", "Cancelled", "Timeout"):
            break
        time.sleep(1)
    if resp["status"] != "Complete":
        raise RuntimeError(f"Logs Insights query ended with status={resp['status']}")
    for row in resp["results"]:
        f = {c["field"]: c["value"] for c in row}
        yield {
            "project": (f.get("project") or "").strip(),
            "app": (f.get("app") or "").strip(),
            "agent": (f.get("agent") or "").strip(),
            "model": (f.get("model") or "").strip(),
            "tier": normalize_tier((f.get("tier") or "").strip()) or _tier_for_model_id(f.get("modelId", "")),
            "user": (f.get("user") or "").strip(),
            "team": (f.get("team") or "").strip(),
            "routing": (f.get("routing") or "").strip(),
            "identity_arn": (f.get("identity_arn") or "").strip(),
            "bedrock_project": named_project_id(f.get("project_arn")),
            "model_id": f.get("modelId", ""),
            "requests": int(float(f.get("requests", 0))),
            "input": int(float(f.get("input_sum", 0))),
            "output": int(float(f.get("output_sum", 0))),
            "cache_read": int(float(f.get("cache_read_sum", 0))),
            "cache_write": int(float(f.get("cache_write_sum", 0))),
            "_preaggregated": True,
        }


def _short_model_id(model_id: str) -> str:
    """System inference-profile / foundation-model ARN -> its bare id (so the ARN and id
    forms of one model share a row). Application-profile ARNs are left as-is."""
    if model_id.startswith("arn:") and "application-inference-profile/" not in model_id \
            and ("inference-profile/" in model_id or "foundation-model/" in model_id):
        return model_id.split("/", 1)[1]
    return model_id


def _dim_key(f: dict, d: str):
    """Bucket key for one record in dimension d. Bedrock project: id or None (null).
    Model: requestMetadata.model, else the call's modelId. Blank team/user -> UNATTRIBUTED;
    other blanks -> 'none'."""
    if d == "bedrock_project":
        return f.get("bedrock_project")
    raw = (f.get(d) or "").strip()
    if not raw and d == "model":
        raw = _short_model_id(f.get("model_id") or "")
    if raw:
        return raw
    return UNATTRIBUTED if d in ("team", "user") else "none"


def _aggregate(records, preaggregated: bool, list_rates: dict, ratio: dict):
    """Build per-dimension buckets for DEMO records only. Blank team/user -> the
    UNATTRIBUTED bucket for that dimension. Non-demo records tally into 'excluded'.
    Each demo record's tokens are priced LIST + CALIBRATED by (tier, routing) and the
    dollars accumulate alongside the token totals in every bucket (per-request method;
    pricing is linear in tokens, so bucket-level pricing matches per-request pricing).
    Returns (dims, excluded, per_identity) where dims maps dim -> {key: bucket}."""
    dims: dict[str, dict[str, dict]] = {d: {} for d in DIMS}
    excluded = _empty_bucket()
    per_identity: dict[str, dict] = {}

    for rec in records:
        if preaggregated:
            f = rec
            n = rec["requests"]
        else:
            f = _record_fields(rec)
            n = 1
        toks = {tt: f[tt] for tt in TOKEN_TYPES}

        if not _is_demo_record(f["project"], f["model_id"], f["tier"], f.get("bedrock_project")):
            excluded["requests"] += n
            for tt in TOKEN_TYPES:
                excluded[tt] += toks[tt]
            continue

        list_usd, cal_usd = _price_tokens(toks, f["tier"], _routing_of(f), list_rates, ratio)

        # Fold 'app' into 'agent': an app with no real agent (e.g. llm-summarizer) is
        # reported AS an agent under the per-agent/app table.
        agent_raw = (f.get("agent") or "").strip()
        if not agent_raw or agent_raw == "none":
            f["agent"] = (f.get("app") or "").strip()

        for d in DIMS:
            b = dims[d].setdefault(_dim_key(f, d), _empty_bucket())
            b["requests"] += n
            for tt in TOKEN_TYPES:
                b[tt] += toks[tt]
            b["list_usd"] += list_usd
            b["calibrated_usd"] += cal_usd

        idk = f.get("identity_arn") or "(no identity)"
        ib = per_identity.setdefault(idk, _empty_bucket())
        ib["requests"] += n
        for tt in TOKEN_TYPES:
            ib[tt] += toks[tt]
        ib["list_usd"] += list_usd
        ib["calibrated_usd"] += cal_usd

    return dims, excluded, per_identity


def run(mode: DemoMode, window_start: str | None = None, window_end: str | None = None) -> dict:
    """Execute segment B (invocation-log attribution + per-dimension LIST/CALIBRATED
    dollars). Queries the log group live; writes checkpoints/seg_b.json.

    Scope: a [window_start, window_end) ISO-UTC sub-range when both are given, else the
    last 31 days."""
    print(banner("Segment B: invocation logs (per-user / per-agent / per-model attribution + $)"))
    print(f"Mode: {mode.describe()}")

    # LIVE-ONLY: query CloudWatch Logs Insights; empty/errors reported as empty.
    if window_start and window_end:
        start = datetime.fromisoformat(window_start.replace("Z", "+00:00"))
        end = datetime.fromisoformat(window_end.replace("Z", "+00:00"))
    else:
        end = datetime.now(timezone.utc)
        start = end - timedelta(days=31)
    print(f"  window: {start.isoformat()} .. {end.isoformat()}")
    log_group = invocation_log_group()
    print(f"  log group: {log_group}")
    source, preaggregated = "live-logs-insights", True
    records = []
    try:
        records = list(_fetch_live_records(log_group, start, end))
    except Exception as exc:
        print(f"  [warn] live Logs Insights failed ({exc}).")
    if not records:
        print("  [warn] query returned no rows.")

    list_rates, ratio, rate_source, cal_desc = _acquire_pricing(mode, end)
    dims, excluded, per_identity = _aggregate(records, preaggregated, list_rates, ratio)

    grand = _empty_bucket()
    for key, b in dims["tier"].items():
        for k in grand:
            grand[k] += b[k]

    unattributed = dims["team"].get(UNATTRIBUTED, _empty_bucket())
    attributed_requests = grand["requests"] - unattributed["requests"]
    coverage = (attributed_requests / grand["requests"]) if grand["requests"] else 1.0

    payload = {
        "source": source,
        "log_group": log_group,
        "logs_insights_query": _build_logs_insights_query(),
        "list_rate_source": rate_source,
        "calibration": cal_desc,
        "per_tier_ratio": ratio,
        "per_user": dims["user"],
        "per_agent": dims["agent"],
        "per_project": dims["bedrock_project"],
        "project_names": bedrock_project_names()
                         if any(k is not None for k in dims["bedrock_project"]) else {},
        "per_model": dims["model"],
        "per_tier": dims["tier"],
        "per_team": dims["team"],
        "totals": grand,
        "unattributed_team": unattributed,
        "attribution_coverage": coverage,
        "excluded_other_workloads": excluded,
        "per_identity": per_identity,
    }
    save_checkpoint("b", payload)
    _print_summary(payload)
    return payload


def dim_label(key, names: dict | None = None) -> str:
    """Display label: None -> 'null' (no named Bedrock project), UNATTRIBUTED, or the key
    (with the project name when known)."""
    if key is None or key == "null":
        return "null"
    if key == UNATTRIBUTED:
        return "UNATTRIBUTED"
    name = (names or {}).get(key)
    return f"{key} ({name})" if name else key


def _print_dim(title: str, table: dict, names: dict | None = None) -> None:
    f = lambda x: f"{x:,.6f}"
    labels = {k: dim_label(k, names) for k in table}
    w = max([24, *(len(v) + 2 for v in labels.values())])
    print(f"\n  {title}:")
    print(f"    {'key':<{w}}{'requests':>10}{'input':>13}{'output':>13}{'cacheRd':>13}"
          f"{'cacheWr':>13}{'list $':>15}{'calibrated $':>15}")
    for key, t in sorted(table.items(), key=lambda kv: -kv[1]["requests"]):
        print(f"    {labels[key]:<{w}}{t['requests']:>10,}{t['input']:>13,}{t['output']:>13,}"
              f"{t['cache_read']:>13,}{t['cache_write']:>13,}"
              f"{f(t['list_usd']):>15}{f(t['calibrated_usd']):>15}")


def _print_summary(payload: dict) -> None:
    f = lambda x: f"{x:,.6f}"
    g = payload["totals"]
    print(f"\n  source                : {payload['source']}")
    print(f"  total requests        : {g['requests']:,}")
    print(f"  list rate source      : {payload['list_rate_source']}  (LIST rates are PLACEHOLDERS)")
    print(f"  calibration           : {payload['calibration']}")
    print(f"  per-tier ratio        : "
          + ", ".join(f"{t}={payload['per_tier_ratio'][t]:.6f}" for t in payload['per_tier_ratio']))
    print(f"  TOTAL dollars         : list=${f(g['list_usd'])}  calibrated=${f(g['calibrated_usd'])}")
    _print_dim("per-project token totals (Bedrock Projects; null = no named project)",
               payload["per_project"], payload.get("project_names"))
    _print_dim("per-agent/app token totals", payload["per_agent"])
    _print_dim("per-model token totals", payload["per_model"])
    _print_dim("per-team token totals", payload["per_team"])
    _print_dim("per-user token totals", payload["per_user"])
    u = payload["unattributed_team"]
    print(f"\n  unattributable (team) : {u['requests']:,} requests "
          f"({1 - payload['attribution_coverage']:.2%} of traffic)")
    print(f"  attribution coverage  : {payload['attribution_coverage']:.2%}")
    ex = payload.get("excluded_other_workloads", {})
    print(f"\n  other workloads in region (excluded): {ex.get('requests', 0):,} records")
    ident = payload.get("per_identity", {})
    if ident:
        print("\n  per-identity summary (identity.arn, demo records):")
        print(f"    {'identity.arn':<60}{'requests':>10}{'list $':>15}{'calibrated $':>15}")
        for arn, t in sorted(ident.items(), key=lambda kv: -kv[1]["requests"]):
            short = arn if len(arn) <= 58 else "..." + arn[-55:]
            print(f"    {short:<60}{t['requests']:>10,}"
                  f"{t['list_usd']:>15,.6f}{t['calibrated_usd']:>15,.6f}")
    print("\n  checkpoint            : checkpoints/seg_b.json")

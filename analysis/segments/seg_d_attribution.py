"""
seg_d_attribution.py: Segment D — ATTRIBUTION JOIN (IAM-principal-native). OPTIONAL/best-effort.

Attributes authoritative billed cost (CUR) to AGENT, USER and MODEL using the
`line_item_iam_principal` on each CUR line item -- i.e. the per-agent federated role and
the federated user session (RoleSessionName=email). This is the SAME attribution signal
the demo uses everywhere else; it does NOT depend on cost-allocation tags.

Why not tags: this account's CUR carries NO resource tags on Bedrock line items (verified),
and there are no application inference profiles to carry them (no-AIF design). The principal
ARN is the billing-plane signal:
    arn:aws:sts::<acct>:assumed-role/<agent-role>/<session>
      <agent-role> = aim3311-{qa,sre}-federated-role | aim3311-summarizer-role  -> AGENT
      <session>    = the federated user's email (agents) or a service session     -> USER

per-TEAM is intentionally absent: team is a Cognito session tag carried in requestMetadata
(model-invocation logs -> seg B/B2), NOT in the CUR. Without activated user-defined cost
allocation tags the bill cannot be split by team; use seg B/B2 for per-team.

############################# CAVEAT ########################################
OPTIONAL/best-effort billing-plane path; depends on a real CUR export existing. The usage-type
-> model fragments are validated against cur_2_0.data but remain environment-specific. The
PRIMARY deliverable is the log path (seg_a/b/b2).
############################################################################

Scope (live): a [window_start, window_end) sub-month range (like B2/C) when both are given,
else the whole billing_period (--billing-period YYYY-MM, else current UTC month). LIVE-ONLY:
empty result -> empty, never fixtures. Writes checkpoints/seg_d.json.
"""

from __future__ import annotations

from common import (
    UNATTRIBUTED,
    DemoMode,
    banner,
    save_checkpoint,
    usd,
)

# Per-agent federated role (and the summarizer service role) -> friendly agent label.
ROLE_TO_AGENT = {
    "aim3311-qa-federated-role": "product_qa_agent",
    "aim3311-sre-federated-role": "sre_agent",
    "aim3311-summarizer-role": "llm-summarizer",
    # legacy single federated role from older fixtures; shown as-is if encountered.
}

# CUR line_item_usage_type fragment -> model label. Real strings in cur_2_0.data are
# USW2-anthropic.claude-sonnet-5-mantle-* and USW2-Nova2.0Lite-*; synthetic fixture forms
# are also matched. seg D attributes by MODEL (and principal) only -- no tiering.
MODEL_FROM_USAGE = (
    ("claude-sonnet-5", "claude-sonnet-5"),
    ("ClaudeSonnet5", "claude-sonnet-5"),
    ("kimi-k2.5", "kimi-k2.5"),
    ("KimiK2.5", "kimi-k2.5"),
    ("Nova2.0Lite", "nova-2-lite"),
    ("Nova2Lite", "nova-2-lite"),
    ("nova-2-lite", "nova-2-lite"),
)


def _agent_user_from_principal(principal: str) -> tuple[str, str]:
    """(agent_label, user_label) from an IAM principal ARN. Federated agent sessions are
    assumed-role/<role>/<email>; a service role (summarizer) or admin has no '@' session and
    is not an end user -> UNATTRIBUTED user."""
    if not principal or ":assumed-role/" not in principal:
        return "other", UNATTRIBUTED
    tail = principal.split(":assumed-role/", 1)[1]
    role = tail.split("/", 1)[0]
    session = tail.rsplit("/", 1)[-1]
    agent = ROLE_TO_AGENT.get(role, role)
    user = session if "@" in session else UNATTRIBUTED
    return agent, user


def _model_from_usage_type(usage_type: str) -> str:
    for frag, label in MODEL_FROM_USAGE:
        if frag in usage_type:
            return label
    return "other"


def _fetch_live_rows(billing_periods, window):
    """Query the CUR for billed cost grouped by principal + usage type."""
    from config import ATHENA_DATABASE, ATHENA_TABLE, AWS_ACCOUNT_ID
    from segments.seg_c_cur_athena import (
        BEDROCK_PRODUCT_CODES,
        _demo_usage_type_filter,
        _run_athena,
    )
    product_list = ", ".join(f"'{p}'" for p in BEDROCK_PRODUCT_CODES)
    bp_list = ", ".join(f"'{b}'" for b in billing_periods)
    window_clause = ""
    if window:
        window_clause = (
            f"\n          AND line_item_usage_start_date >= TIMESTAMP '{window[0]}'"
            f"\n          AND line_item_usage_start_date <  TIMESTAMP '{window[1]}'"
        )
    sql = f"""
        SELECT
            line_item_iam_principal        AS principal,
            line_item_usage_type           AS usage_type,
            SUM(line_item_unblended_cost)  AS cost
        FROM {ATHENA_DATABASE}.{ATHENA_TABLE}
        WHERE billing_period IN ({bp_list})
          AND line_item_usage_account_id = '{AWS_ACCOUNT_ID}'
          AND line_item_product_code IN ({product_list})
          AND {_demo_usage_type_filter()}{window_clause}
        GROUP BY 1, 2
    """.strip()
    exec_id, records = _run_athena(sql)
    rows = [{
        "principal": rec.get("principal", "") or "",
        "usage_type": rec.get("usage_type", "") or "",
        "cost": float(rec.get("cost") or 0),
    } for rec in records]
    return exec_id, rows


def run(mode: DemoMode, billing_period: str | None = None,
        window_start: str | None = None, window_end: str | None = None) -> dict:
    """Execute segment D (IAM-principal attribution of billed CUR cost)."""
    print(banner("Segment D: attribution join (IAM-principal-native) [OPTIONAL/best-effort]"))
    print(f"Mode: {mode.describe()}")
    from datetime import datetime, timezone

    from segments.seg_c_cur_athena import _months_between

    window = None
    if window_start and window_end:
        start = datetime.fromisoformat(window_start.replace("Z", "+00:00"))
        end = datetime.fromisoformat(window_end.replace("Z", "+00:00"))
        billing_periods = _months_between(start, end)
        window = (start.strftime("%Y-%m-%d %H:%M:%S"), end.strftime("%Y-%m-%d %H:%M:%S"))
        billing_period = ",".join(billing_periods)
    else:
        if not billing_period:
            billing_period = datetime.now(timezone.utc).strftime("%Y-%m")
        billing_periods = [billing_period]

    # LIVE-ONLY: query the CUR; empty/errors reported as empty, never fixtures.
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

    per_agent: dict[str, float] = {}
    per_user: dict[str, float] = {}
    per_model: dict[str, float] = {}
    per_principal: dict[str, float] = {}
    total_billed = 0.0

    for r in rows:
        cost = r["cost"]
        total_billed += cost
        agent, user = _agent_user_from_principal(r["principal"])
        model = _model_from_usage_type(r["usage_type"])
        per_agent[agent] = per_agent.get(agent, 0.0) + cost
        per_user[user] = per_user.get(user, 0.0) + cost
        per_model[model] = per_model.get(model, 0.0) + cost
        per_principal[r["principal"] or "(no principal)"] = (
            per_principal.get(r["principal"] or "(no principal)", 0.0) + cost)

    attributed_user = total_billed - per_user.get(UNATTRIBUTED, 0.0)
    user_share = (attributed_user / total_billed) if total_billed else 1.0

    payload = {
        "method": "IAM-principal-native (per-agent federated role + RoleSessionName=email); no resource tags",
        "source": source,
        "billing_period": ",".join(billing_periods),
        "athena_query_id": athena_query_id,
        "per_agent_cost": per_agent,
        "per_user_cost": per_user,
        "per_model_cost": per_model,
        "per_principal_cost": per_principal,
        "total_billed": total_billed,
        "user_attributed_cost": attributed_user,
        "user_attributed_share": user_share,
        "note": "per-team is a logs-only dimension (requestMetadata, seg B/B2); the CUR has no team tag.",
    }
    save_checkpoint("d", payload)
    _print_summary(payload)
    return payload


def _print_summary(p: dict) -> None:
    print(f"\n  method: {p['method']}")
    print(f"  source: {p['source']}   billing: {p['billing_period']}")

    def _table(title, table):
        print(f"\n  {title}:")
        for k in sorted(table, key=lambda k: -table[k]):
            label = "UNATTRIBUTED" if k == UNATTRIBUTED else k
            print(f"    {label:<60}{usd(table[k]):>14}")

    _table("spend by agent", p["per_agent_cost"])
    _table("spend by user", p["per_user_cost"])
    _table("spend by model", p["per_model_cost"])
    print(f"\n  TOTAL billed          : {usd(p['total_billed'])}")
    print(f"  user-attributed       : {usd(p['user_attributed_cost'])} ({p['user_attributed_share']:.2%})")
    print(f"  (per-team is logs-only; not in the CUR -- see seg B/B2)")
    print("\n  checkpoint            : checkpoints/seg_d.json")

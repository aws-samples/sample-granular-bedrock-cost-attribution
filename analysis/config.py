"""
config.py: deployment-specific configuration for the aim3311-code-talk analysis.

Everything here reads from an environment variable if set, else falls back to a
safe default. Real account/model identifiers stay OUT of the source while a live
run can point at real resources. Self-contained: no import of the repo ``shared/``
package. boto3 is lazy-imported inside segment functions.

This demo has exactly TWO model tiers (names match shared/cost_tags.py):
  frontier  = Claude Sonnet 5  (model id anthropic.claude-sonnet-5,
                                system profile us.anthropic.claude-sonnet-5)
  efficient = Nova 2 Lite      (model id amazon.nova-2-lite-v1:0,
                                system profile us.amazon.nova-2-lite-v1:0)

requestMetadata keys emitted by this demo (we parse/group on these):
  project, app, agent, model, tier, user, team, routing, env
The mandatory demo filter is  project = 'aim3311'.

Attribution shapes (verified against the demo's shared/ apps):
  * The two AGENTS (product_qa_agent, sre_agent) call THROUGH an application
    inference profile, so the invocation log's modelId is the PROFILE ARN and the
    caller identity is a per-user federated session
    (assumed-role/aim3311-agents-federated-role/<email>).
  * The llm-summarizer Lambda calls the SYSTEM profile directly (modelId =
    us.amazon.nova-2-lite-v1:0, agent='none', app='llm-summarizer') and is
    attributed by its IAM principal (assumed-role/aim3311-summarizer-role/...).
    There is NO summarizer application inference profile.

Environment variables:
  AIM3311_FRONTIER_MODEL_ID / AIM3311_EFFICIENT_MODEL_ID  system inference profiles
  AIM3311_PROFILE_ARN_PRODUCT_QA / AIM3311_PROFILE_ARN_SRE  agent profile ARNs (live)
  AIM3311_INVOCATION_LOG_GROUP   CloudWatch Logs group for model invocation logs
  AIM3311_ACCOUNT_ID             demo account id (shared-account filtering)
  AIM3311_ATHENA_DATABASE / _TABLE / _S3_OUTPUT   CUR 2.0 Athena config (seg C live)
  AWS_REGION / AWS_DEFAULT_REGION / AIM3311_REGION  region for live calls

Live-verified gotchas inherited from the source engine:
  - Cache tokens in invocation logs live at input.cacheReadInputTokenCount /
    input.cacheWriteInputTokenCount (also nested under output.outputBodyJson.usage).
  - CUR line_item_usage_amount for token usage types is in THOUSANDS of tokens.
  - global cross-region routing is billed cheaper (x 1/1.1) than regional (us).
  - CUR 2.0 has no `day` column: derive date(line_item_usage_start_date).
  - Logs Insights reserves the word `output`; alias it. Model IDs contain ':'.
  - The CUR lowercases tag keys, so look tag keys up case-insensitively.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

# Repo-analysis root (this file's directory): locates pricing_list.csv / calibration/.
ROOT = Path(__file__).resolve().parent


def _load_cdk_outputs() -> dict:
    """Flat {OutputId: value} from the CDK outputs file (single source of truth for
    deployed identifiers). Empty when nothing is deployed -> offline defaults apply."""
    for p in (ROOT.parent / "infra" / "cdk-outputs.json", ROOT.parent / "cdk" / "cdk-outputs.json"):
        if p.exists():
            flat: dict = {}
            for stack in json.loads(p.read_text()).values():
                if isinstance(stack, dict):
                    flat.update(stack)
            return flat
    return {}


_OUT = _load_cdk_outputs()

# --------------------------------------------------------------------------- #
# Region + account.
# --------------------------------------------------------------------------- #
AWS_REGION = (
    os.environ.get("AWS_REGION")
    or os.environ.get("AWS_DEFAULT_REGION")
    or os.environ.get("AIM3311_REGION")
    or "us-west-2"
)
AWS_ACCOUNT_ID = os.environ.get("AIM3311_ACCOUNT_ID", "203918887596")

# --------------------------------------------------------------------------- #
# Model IDs (real AWS IDs used only in live API calls / CW dimensions).
# OUTPUT always uses the generic tier labels frontier / efficient.
# --------------------------------------------------------------------------- #
FRONTIER_MODEL_ID = os.environ.get(
    "AIM3311_FRONTIER_MODEL_ID", "us.anthropic.claude-sonnet-5"
)
EFFICIENT_MODEL_ID = os.environ.get(
    "AIM3311_EFFICIENT_MODEL_ID", "us.amazon.nova-2-lite-v1:0"
)
TIER_MODEL_ID = {
    "frontier": FRONTIER_MODEL_ID,
    "efficient": EFFICIENT_MODEL_ID,
}

# GLOBAL cross-region profile IDs (used only when a live run demos global routing).
GLOBAL_FRONTIER_MODEL_ID = os.environ.get(
    "AIM3311_GLOBAL_FRONTIER_MODEL_ID", "global.anthropic.claude-sonnet-5"
)
GLOBAL_EFFICIENT_MODEL_ID = os.environ.get(
    "AIM3311_GLOBAL_EFFICIENT_MODEL_ID", "global.amazon.nova-2-lite-v1:0"
)
TIER_MODEL_ID_GLOBAL = {
    "frontier": GLOBAL_FRONTIER_MODEL_ID,
    "efficient": GLOBAL_EFFICIENT_MODEL_ID,
}

# Kimi K2.5 (sre_agent deep-dive sub-agent) is invoked in-region by its foundation-model id
# (no us./global. profile). It is priced well below Claude Sonnet 5, so it is classified into
# the EFFICIENT tier but stays its own entry in the per-model table.
KIMI_MODEL_ID = os.environ.get("AIM3311_KIMI_MODEL_ID", "moonshotai.kimi-k2.5")
GLOBAL_KIMI_MODEL_ID = os.environ.get("AIM3311_GLOBAL_KIMI_MODEL_ID", "")  # none for K2.5
# modelId -> tier for any model ids that share a tier with another model.
EXTRA_MODEL_ID_TIER = {m: "efficient" for m in (KIMI_MODEL_ID, GLOBAL_KIMI_MODEL_ID) if m}

# Tier aliases. The deployed sre_agent tagged Kimi K3 requests tier="reasoning" before the
# "Kimi is frontier" change was redeployed; treat that label as frontier so those records
# price and group correctly without waiting on a redeploy. Harmless once redeployed.
TIER_ALIAS = {"reasoning": "frontier"}


def normalize_tier(tier: str) -> str:
    """Map a raw requestMetadata.tier to a canonical demo tier (frontier/efficient)."""
    return TIER_ALIAS.get((tier or "").strip(), (tier or "").strip())

# --------------------------------------------------------------------------- #
# Application inference profiles — all three apps now call through one. (The
# summarizer also gets a profile, so its spend carries resource tags in CUR in
# addition to IAM-principal attribution.) ARNs come from cdk-outputs.json; empty offline.
# --------------------------------------------------------------------------- #
AGENT_PROFILES = {
    "product_qa_agent": {
        "out": "productQaProfileArn", "agent": "product_qa_agent",
        "app": "agents", "model": "claude-sonnet-5", "tier": "frontier",
    },
    "sre_agent": {
        "out": "sreProfileArn", "agent": "sre_agent",
        "app": "agents", "model": "nova-2-lite", "tier": "efficient",
    },
    "llm_summarizer": {
        # Attributed AS an agent (agent == app name) -> rolls up under per-agent/app.
        "out": "summarizerProfileArn", "agent": "llm-summarizer",
        "app": "llm-summarizer", "model": "nova-2-lite", "tier": "efficient",
    },
}


def demo_profile_arn_metadata() -> dict[str, dict]:
    """Map each application-inference-profile ARN -> metadata {agent, app, model, tier,
    routing}. When a call is made THROUGH an application inference profile, the invocation
    log's `modelId` holds the PROFILE ARN, so seg B/D must match these ARNs. Resolved from
    cdk-outputs.json; empty offline."""
    out: dict[str, dict] = {}
    for spec in AGENT_PROFILES.values():
        arn = _OUT.get(spec["out"], "")
        if arn:
            out[arn] = {
                "agent": spec["agent"], "app": spec["app"], "model": spec["model"],
                "tier": spec["tier"], "routing": "us",
            }
    return out


# --------------------------------------------------------------------------- #
# Model invocation log group (segment B live path).
# --------------------------------------------------------------------------- #
DEFAULT_INVOCATION_LOG_GROUP = _OUT.get("LogGroupName", "/aws/bedrock/aim3311-invocation-logs")


def invocation_log_group() -> str:
    """Log group holding Bedrock model-invocation logs, resolved for the credentials in use:
    AIM3311_INVOCATION_LOG_GROUP env -> the account's live Bedrock logging configuration
    (where logs actually land) -> CDK output -> the demo default."""
    env = os.environ.get("AIM3311_INVOCATION_LOG_GROUP")
    if env:
        return env
    try:
        import boto3
        cfg = boto3.client("bedrock", region_name=AWS_REGION).get_model_invocation_logging_configuration()
        name = ((cfg.get("loggingConfig") or {}).get("cloudWatchConfig") or {}).get("logGroupName")
        if name:
            return name
    except Exception:
        pass
    return DEFAULT_INVOCATION_LOG_GROUP


# --------------------------------------------------------------------------- #
# Amazon Bedrock Projects. Calls that don't name a project run in the account's `default`
# project; that (and pre-Projects traffic) is reported as project = null.
# NOT the same thing as requestMetadata.project ('aim3311'), which is the demo filter below.
# --------------------------------------------------------------------------- #
def named_project_id(value: str | None) -> str | None:
    """Project id from a project ARN or id; None when absent or the `default` project."""
    pid = (value or "").strip().rsplit("/", 1)[-1]
    return None if pid in ("", "default") else pid


def bedrock_project_names() -> dict[str, str]:
    """{project id: name} for display; {} if the Projects API is unavailable."""
    try:
        import boto3
        client = boto3.client("bedrock", region_name=AWS_REGION)
        return {p["id"]: p["name"]
                for page in client.get_paginator("list_projects").paginate()
                for p in page["projectSummaries"]}
    except Exception:
        return {}

# --------------------------------------------------------------------------- #
# The mandatory demo filter: requestMetadata.project / CUR user_project tag.
# cost_tags.py uses the lowercase key "project"; the CUR lowercases tag keys too.
# --------------------------------------------------------------------------- #
PROJECT_TAG_KEY = os.environ.get("AIM3311_PROJECT_TAG_KEY", "project")
PROJECT_TAG_VALUE = os.environ.get("AIM3311_PROJECT_TAG_VALUE", "aim3311")


def demo_model_ids() -> list[str]:
    """All real ModelId / profile-ID values that identify demo traffic, for
    filtering CloudWatch (seg A) and invocation logs (seg B): the two system
    inference profiles (us + global) and the configured agent profile ARNs."""
    ids = [
        FRONTIER_MODEL_ID, EFFICIENT_MODEL_ID,
        GLOBAL_FRONTIER_MODEL_ID, GLOBAL_EFFICIENT_MODEL_ID,
        KIMI_MODEL_ID, GLOBAL_KIMI_MODEL_ID,
    ]
    ids = [m for m in ids if m and not m.startswith("generic.")]
    ids += list(demo_profile_arn_metadata().keys())
    return ids


def demo_modelid_to_tier() -> dict[str, str]:
    """Reverse map for seg B: system profile IDs (us + global) AND agent profile
    ARNs -> tier label. OUTPUT still uses the label frontier / efficient."""
    m: dict[str, str] = {}
    for tier in MODEL_TIERS:
        if not TIER_MODEL_ID[tier].startswith("generic."):
            m[TIER_MODEL_ID[tier]] = tier
        if not TIER_MODEL_ID_GLOBAL[tier].startswith("generic."):
            m[TIER_MODEL_ID_GLOBAL[tier]] = tier
    m.update(EXTRA_MODEL_ID_TIER)  # kimi-k2.5 -> efficient
    for arn, meta in demo_profile_arn_metadata().items():
        m[arn] = meta["tier"]
    return m


MODEL_TIERS = ("frontier", "efficient")  # local alias so this module is standalone


def cur_tag_sql(tag_key: str) -> str:
    """Athena expression for a user cost-allocation tag in CUR 2.0 resource_tags,
    looked up case-insensitively (the CUR lowercases tag keys, so Project appears
    as user_project). NULL when absent."""
    return (f"element_at(transform_keys(resource_tags, (k, v) -> lower(k)), "
            f"'user_{tag_key.lower()}')")


# --------------------------------------------------------------------------- #
# CUR 2.0 usage-type classification.
#
# ############################# PLACEHOLDERS #################################
# The exact CUR line_item_usage_type strings for Claude Sonnet 5 and Nova 2 Lite
# are UNKNOWN until a real CUR 2.0 export is inspected. The fragments below
# (ClaudeSonnet5 -> frontier, Nova2Lite -> efficient) keep the structure of the
# source engine but are GUESSES. They MUST be validated against a real CUR 2.0
# export before the CUR/Athena path (seg_c/d/e) is trusted. Docs:
# https://docs.aws.amazon.com/cur/latest/userguide/   (CUR 2.0 data dictionary)
# ###########################################################################
# --------------------------------------------------------------------------- #
# Fragments matched against the REAL CUR 2.0 line_item_usage_type strings in cur_2_0.data,
# e.g. USW2-anthropic.claude-sonnet-5-mantle-input-tokens-standard (frontier) and
# USW2-Nova2.0Lite-input-tokens (efficient). Longest/most-specific first. Kimi K2.5 is an
# efficient-tier model; its usage-type fragment is a guess until it appears in a real CUR.
CUR_USAGE_TYPE_TIER = {
    "claude-sonnet-5": "frontier",
    "kimi-k2.5": "efficient",
    "KimiK2.5": "efficient",
    "Nova2.0Lite": "efficient",
}

# Ordered longest-first so cache-* matches before input/output substrings.
CUR_TOKEN_TYPE_SUFFIX = [
    ("cache-read-input-token-count", "cache_read"),
    ("cache-write-input-token-count", "cache_write"),
    ("output-tokens", "output"),
    ("input-tokens", "input"),
]

# Reverse: (tier, token_type) -> CUR usage-type stem (+ -cross-region-global for global).
_TIER_CUR_MODEL = {"frontier": "ClaudeSonnet5", "efficient": "Nova2Lite"}
_TOKEN_CUR_SUFFIX = {
    "input": "input-tokens", "output": "output-tokens",
    "cache_read": "cache-read-input-token-count", "cache_write": "cache-write-input-token-count",
}
CUR_REGION_PREFIX = "USW2"  # us-west-2 (PLACEHOLDER — confirm in a real CUR export)


def cur_usage_type_name(tier: str, token_type: str, routing: str) -> str:
    """Build the CUR line_item_usage_type a (tier, token_type, routing) slice maps to."""
    stem = f"{CUR_REGION_PREFIX}-{_TIER_CUR_MODEL[tier]}-{_TOKEN_CUR_SUFFIX[token_type]}"
    return stem + ("-cross-region-global" if routing == "global" else "")


def classify_cur_usage_type(usage_type: str) -> tuple[str | None, str | None, str]:
    """Classify a REAL CUR line_item_usage_type into (tier, token_type, routing).
    routing = 'global' if it carries the -cross-region-global marker else 'us'.
    Returns (None, None, routing) if it is not a demo token line item.
    PLACEHOLDER model fragments (see CUR_USAGE_TYPE_TIER) — validate before trust."""
    routing = "global" if usage_type.endswith("-cross-region-global") else "us"
    tier = None
    for frag, t in CUR_USAGE_TYPE_TIER.items():
        if frag in usage_type:
            tier = t
            break
    token_type = None
    for suffix, tt in CUR_TOKEN_TYPE_SUFFIX:
        if suffix in usage_type:
            token_type = tt
            break
    return tier, token_type, routing


# --------------------------------------------------------------------------- #
# CUR usage-amount units (verified behavior of real CUR 2.0 token usage types).
# --------------------------------------------------------------------------- #
CUR_LIVE_USAGE_AMOUNT_PER_1K_TOKENS = True  # live Athena amounts are in 1K-token units


def cur_amount_to_tokens(amount: float, live: bool) -> float:
    """Normalize a CUR usage amount to RAW TOKENS (live=1K-unit -> x1000; fixture as-is)."""
    if live and CUR_LIVE_USAGE_AMOUNT_PER_1K_TOKENS:
        return amount * 1000.0
    return amount


# --------------------------------------------------------------------------- #
# Segment C live Athena config (CUR 2.0). Placeholders until real values set.
# --------------------------------------------------------------------------- #
# Database + Athena results location come from the Billing stack's CDK outputs. The
# Billing stack defines a partition-projected Glue table named "data" (emitted as the
# GlueTable output); override AIM3311_ATHENA_TABLE only if that name changes.
# NOTE: two CUR setups exist in this account. The CDK Billing stack creates
# `aim3311_cur` in us-east-1 (CUR is global-via-us-east-1), but at the time of writing it
# is unpopulated; the queryable Bedrock CUR 2.0 data actually lives in the `cur_2_0`
# database in us-west-2 (table `data`). We default to the location that has data so seg C
# works; override via env once `aim3311_cur` is populated. All values are env-overridable.
# Default to cur_2_0/us-west-2 (has data). To use the CDK-created aim3311_cur (us-east-1)
# once it is populated: set AIM3311_ATHENA_DATABASE=aim3311_cur, AIM3311_ATHENA_REGION=us-east-1,
# and AIM3311_ATHENA_S3_OUTPUT to a us-east-1 results bucket.
ATHENA_REGION = os.environ.get("AIM3311_ATHENA_REGION", "us-west-2")
ATHENA_DATABASE = os.environ.get("AIM3311_ATHENA_DATABASE", "cur_2_0")
ATHENA_TABLE = os.environ.get("AIM3311_ATHENA_TABLE", "data")
ATHENA_S3_OUTPUT = os.environ.get(
    "AIM3311_ATHENA_S3_OUTPUT",
    "s3://aim455-athena-results-203918887596-us-west-2/aim3311/",
)


def load_list_rates_per_token() -> dict:
    """Routing-aware LIST rates from pricing_list.csv -> {(tier,routing): {token_type: per-token}}.
    Shared by segments E and B2 for the LIST estimate."""
    import csv as _csv
    colmap = {"input": "input_per_1m", "output": "output_per_1m",
              "cache_write": "cache_write_per_1m", "cache_read": "cache_read_per_1m"}
    path = ROOT / "pricing_list.csv"
    rates: dict = {}
    with path.open() as fh:
        rows = [ln for ln in fh if ln.strip() and not ln.lstrip().startswith("#")]
    for row in _csv.DictReader(rows):
        tier = row["model_tier"].strip(); routing = row["routing"].strip()
        rates[(tier, routing)] = {tt: float(row[colmap[tt]]) / 1_000_000.0 for tt in colmap}
    return rates


def latest_calibration_file(not_after_usage_date: str | None = None):
    """Select the most-recent calibration/calibration_*.json by its `valid_from`,
    not later than the usage date (YYYY-MM-DD) if given. Returns (path, parsed_json,
    sha256) or (None, None, None) if none found."""
    import glob as _glob
    import hashlib as _hashlib
    import json as _json
    import re as _re
    cands = []
    for p in _glob.glob(str(ROOT / "calibration" / "calibration_*.json")):
        try:
            j = _json.load(open(p))
        except Exception:
            continue
        vf = j.get("valid_from", "")
        m = _re.search(r"\d{4}-\d{2}-\d{2}", vf)
        vf_date = m.group(0) if m else "0000-00-00"
        if not_after_usage_date and vf_date > not_after_usage_date:
            continue
        cands.append((vf_date, p, j))
    if not cands:
        return None, None, None
    cands.sort()
    _, path, j = cands[-1]
    sha = _hashlib.sha256(open(path, "rb").read()).hexdigest()
    return path, j, sha

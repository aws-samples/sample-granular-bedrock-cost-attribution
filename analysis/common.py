"""
common.py: shared helpers for the AIM3311 (aim3311-code-talk) log-analysis engine.

Self-contained port of the teammate's cost-attribution engine, adapted to this
demo's TWO model tiers and requestMetadata schema. It does NOT import the repo's
``shared/`` package: everything the analysis needs lives under ``analysis/``.

Three responsibilities, kept deliberately small:

  1. Checkpoint I/O  : each segment writes a JSON checkpoint so the next segment
                        can start standalone. See load_checkpoint / save_checkpoint.
  2. Live-vs-offline : a single switch decides whether a segment calls real AWS
                        APIs or reads a pre-seeded fixture. See DemoMode.
  3. Token -> cost   : pricing.csv holds per-1K-token rates for four token types
                        across two model tiers. See load_pricing / cost_for_usage.

The two tiers are named ``frontier`` (Claude Sonnet 5) and ``efficient`` (Nova 2
Lite) to match the sibling ``shared/cost_tags.py`` (no ``-tier`` suffix).

Where this sits in the approach ("estimate now, prove later"):
  A/B  usage signals within minutes (CloudWatch metrics, invocation logs).
  B2   dollars from logs = tokens x list price x calibration ratio (charged/list
       from the last bill). Estimate available in minutes.
  C/D  the bill (CUR 2.0 via Athena) is the system of record; D attributes it.
  E    reconciliation (estimate vs the authoritative bill).
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# --------------------------------------------------------------------------- #
# Paths: everything is resolved relative to this file so segments can run from
# any working directory.
# --------------------------------------------------------------------------- #
ROOT = Path(__file__).resolve().parent
CHECKPOINTS_DIR = ROOT / "checkpoints"
PRICING_CSV = ROOT / "pricing.csv"

# Sentinel bucket name for spend we cannot attribute (blank team/user).
UNATTRIBUTED = "__unattributed__"

# The four token types we meter and price. Order matters for reporting.
TOKEN_TYPES = ("input", "output", "cache_read", "cache_write")

# The two model tiers for THIS demo. Names match shared/cost_tags.py exactly
# (no "-tier" suffix): frontier = Claude Sonnet 5, efficient = Nova 2 Lite.
MODEL_TIERS = ("frontier", "efficient")


# --------------------------------------------------------------------------- #
# Run mode (live-only)
# --------------------------------------------------------------------------- #
@dataclass
class DemoMode:
    """Run mode. The analysis is LIVE-ONLY: every segment queries real AWS APIs
    (CloudWatch, Logs Insights, Athena). There are no fixtures and no fallback --
    an empty log group / CUR shows as empty, never as synthetic data. `live` is kept
    (always True) so segment code and banners can read it uniformly."""

    live: bool = True

    def describe(self) -> str:
        return "LIVE (queries AWS directly; empty results shown as empty -- no fixtures)"


# --------------------------------------------------------------------------- #
# Checkpoint I/O
# --------------------------------------------------------------------------- #
def _checkpoint_path(name: str) -> Path:
    """Checkpoints are named by segment letter, e.g. 'A' -> checkpoints/seg_a.json."""
    return CHECKPOINTS_DIR / f"seg_{name.lower()}.json"


def save_checkpoint(name: str, payload: dict[str, Any]) -> Path:
    """Persist a segment's output so downstream segments can run standalone."""
    CHECKPOINTS_DIR.mkdir(parents=True, exist_ok=True)
    envelope = {
        "segment": name,
        "written_at": datetime.now(timezone.utc).isoformat(),
        "payload": payload,
    }
    path = _checkpoint_path(name)
    with path.open("w", encoding="utf-8") as fh:
        json.dump(envelope, fh, indent=2, default=str)
    return path


def load_checkpoint(name: str) -> dict[str, Any]:
    """Load a prior segment's payload. Raises if the segment hasn't run yet."""
    path = _checkpoint_path(name)
    if not path.exists():
        raise FileNotFoundError(
            f"Checkpoint for segment '{name}' not found at {path}. "
            f"Run segment {name} first."
        )
    with path.open("r", encoding="utf-8") as fh:
        envelope = json.load(fh)
    return envelope.get("payload", {})


def checkpoint_exists(name: str) -> bool:
    """Return True if a checkpoint file exists for segment `name`."""
    return _checkpoint_path(name).exists()


# --------------------------------------------------------------------------- #
# Token -> cost math
# --------------------------------------------------------------------------- #
@dataclass
class TierPricing:
    """Per-1K-token rates for one model tier."""

    model_tier: str
    input_per_1k: float
    output_per_1k: float
    cache_read_per_1k: float
    cache_write_per_1k: float

    def rate(self, token_type: str) -> float:
        """Return the per-1K-token USD rate for this tier and `token_type`."""
        return {
            "input": self.input_per_1k,
            "output": self.output_per_1k,
            "cache_read": self.cache_read_per_1k,
            "cache_write": self.cache_write_per_1k,
        }[token_type]


@dataclass
class Pricing:
    """All tiers loaded from pricing.csv, keyed by tier name."""

    tiers: dict[str, TierPricing] = field(default_factory=dict)

    def cost_for_usage(self, model_tier: str, token_type: str, token_count: int | float) -> float:
        """Convert a raw token count into USD. Rates in pricing.csv are per 1,000 tokens."""
        tier = self.tiers[model_tier]
        return (token_count / 1000.0) * tier.rate(token_type)

    def cost_for_bundle(self, model_tier: str, usage: dict[str, int | float]) -> float:
        """Sum cost across all four token types for one tier."""
        return sum(
            self.cost_for_usage(model_tier, tt, usage.get(tt, 0))
            for tt in TOKEN_TYPES
        )


def load_pricing(path: Path | str = PRICING_CSV) -> Pricing:
    """Read pricing.csv into a Pricing object. Comment/blank lines are ignored."""
    path = Path(path)
    pricing = Pricing()
    with path.open("r", encoding="utf-8") as fh:
        rows = [ln for ln in fh if ln.strip() and not ln.lstrip().startswith("#")]
    reader = csv.DictReader(rows)
    for row in reader:
        tier = TierPricing(
            model_tier=row["model_tier"].strip(),
            input_per_1k=float(row["input_per_1k"]),
            output_per_1k=float(row["output_per_1k"]),
            cache_read_per_1k=float(row["cache_read_per_1k"]),
            cache_write_per_1k=float(row["cache_write_per_1k"]),
        )
        pricing.tiers[tier.model_tier] = tier
    return pricing


# --------------------------------------------------------------------------- #
# Small formatting helpers used across segments
# --------------------------------------------------------------------------- #
def usd(amount: float) -> str:
    """Format a dollar amount for on-stage readability."""
    return f"${amount:,.2f}"


def banner(text: str) -> str:
    """A simple divider so segment output is easy to spot during the live demo."""
    line = "=" * max(len(text) + 4, 40)
    return f"\n{line}\n  {text}\n{line}"

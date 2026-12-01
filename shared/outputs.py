"""Resolve deployed resource identifiers from the CDK outputs file.

`cdk deploy --all --outputs-file infra/cdk-outputs.json` writes a JSON map of
``{ "<StackName>": { "<OutputId>": "<value>" } }``. This is the single source of truth
for runtime-generated identifiers (Cognito ids, profile ARNs, log group) -- no env, no .env,
no hand-pasting. If the file is absent (nothing deployed yet) callers get ``{}`` and fall
back to blanks.
"""
from __future__ import annotations

import json
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
# infra/ is the live tree; cdk/ kept as a fallback during the migration.
_CANDIDATES = [_REPO_ROOT / "infra" / "cdk-outputs.json", _REPO_ROOT / "cdk" / "cdk-outputs.json"]


def load_outputs() -> dict[str, str]:
    """Flat {OutputId: value} merged across all stacks (output ids are unique in this app)."""
    for path in _CANDIDATES:
        if path.exists():
            raw = json.loads(path.read_text())
            flat: dict[str, str] = {}
            for stack_outputs in raw.values():
                if isinstance(stack_outputs, dict):
                    flat.update(stack_outputs)
            return flat
    return {}

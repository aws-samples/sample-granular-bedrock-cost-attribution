"""Invoke the DEPLOYED llm-summarizer Lambda once (the same call its hourly schedule makes).

The summarizer takes no user input (it summarizes a built-in sample under its own role), so
this just triggers a run synchronously and prints the model usage it reports.

    uv run agents/clients/invoke_summarizer.py

Function name resolution order: --function  >  Aim3311-Summarizer FunctionName CDK output.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import boto3

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from shared import config  # noqa: E402
from shared.outputs import load_outputs  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--function", default=None, help="Lambda name (else the CDK output)")
    ap.add_argument("--profile", default=None)
    args = ap.parse_args()

    fn = args.function or load_outputs().get("FunctionName")
    if not fn:
        raise SystemExit("No summarizer function name; pass --function or deploy Aim3311-Summarizer.")
    profile = args.profile or os.environ.get("AWS_PROFILE") or config.AWS_PROFILE
    session = boto3.Session(profile_name=profile, region_name=config.REGION)

    resp = session.client("lambda").invoke(FunctionName=fn, Payload=b"{}")
    body = resp["Payload"].read().decode()
    print(f"[summarizer/lambda] function={fn} status={resp['StatusCode']}")
    print(body[:800])
    return 1 if resp.get("FunctionError") else 0


if __name__ == "__main__":
    raise SystemExit(main())

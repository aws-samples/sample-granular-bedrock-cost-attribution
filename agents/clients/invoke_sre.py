"""Invoke the DEPLOYED sre_agent on Amazon Bedrock AgentCore Runtime as a demo user.

Authenticates the user with Cognito (ID token), then POSTs to the runtime's /invocations
endpoint with the token as the Bearer header. The runtime validates the token (inbound
auth) and forwards it to the agent, which attributes the call to the user.

    uv run agents/clients/invoke_sre.py --user bob --prompt "CPU alarm on web-tier, first checks?"

Runtime ARN resolution order: --arn  >  $AIM3311_SRE_RUNTIME_ARN  >  CloudFormation output
of the Aim3311-SreAgentCore stack.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from pathlib import Path

import boto3
import requests

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from shared import config, identity  # noqa: E402

DEFAULT_PROMPT = "CPU alarm on web-tier, first checks?"


def resolve_runtime_arn(session: boto3.Session, explicit: str | None) -> str:
    if explicit:
        return explicit
    if os.environ.get("AIM3311_SRE_RUNTIME_ARN"):
        return os.environ["AIM3311_SRE_RUNTIME_ARN"]
    stacks = session.client("cloudformation").describe_stacks(StackName="Aim3311-SreAgentCore")
    for o in stacks["Stacks"][0].get("Outputs", []):
        if o["OutputKey"] == "AgentRuntimeArn":
            return o["OutputValue"]
    raise RuntimeError("Set --arn or AIM3311_SRE_RUNTIME_ARN, or deploy Aim3311-SreAgentCore.")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--user", default="bob", choices=list(config.DEMO_USERS) or None)
    ap.add_argument("--prompt", default=DEFAULT_PROMPT)
    ap.add_argument("--arn", default=None, help="AgentCore runtime ARN (else env / CFN output)")
    ap.add_argument("--profile", default=None)
    args = ap.parse_args()

    profile = args.profile or os.environ.get("AWS_PROFILE") or config.AWS_PROFILE
    try:
        session = boto3.Session(profile_name=profile, region_name=config.REGION)
    except Exception:
        session = boto3.Session(region_name=config.REGION)

    token = identity.id_token_for(args.user, session=session)
    runtime = resolve_runtime_arn(session, args.arn)
    # Use the agent-ID + accountId form (no URL-encoding). URL-encoding the full ARN
    # breaks routing: the gateway decodes %2F before routing and mis-reads the tail as an
    # agent ID -> 400 "accountID is required ...". The CFN Ref returns the agent ID anyway.
    if runtime.startswith("arn:"):
        account_id = runtime.split(":")[4]
        agent_id = runtime.split("/")[-1]
    else:
        agent_id = runtime  # already the agent ID (e.g. aim3311_sre_agent-lFqAEy7G2r)
        account_id = session.client("sts").get_caller_identity()["Account"]
    url = (
        f"https://bedrock-agentcore.{config.REGION}.amazonaws.com/runtimes/"
        f"{agent_id}/invocations?accountId={account_id}&qualifier=DEFAULT"
    )
    resp = requests.post(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            # session id must be >= 33 chars
            "X-Amzn-Bedrock-AgentCore-Runtime-Session-Id": uuid.uuid4().hex + uuid.uuid4().hex,
        },
        data=json.dumps({"prompt": args.prompt}),
        timeout=120,
    )
    print(f"[sre/agentcore] user={config.DEMO_USERS[args.user]['email']} status={resp.status_code}")
    print(resp.text[:800])
    return 0 if resp.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

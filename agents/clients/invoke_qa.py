"""Invoke the DEPLOYED product_qa_agent on EKS Fargate as a demo user.

Authenticates the user with Cognito (ID token), then POSTs to the pod's /invoke endpoint
with the token as the Bearer header. The pod validates the token (in-pod JWKS check) and
attributes the call to the user.

The pod has no load balancer; reach it through a port-forward (binds 127.0.0.1 only):

    kubectl --context aim3311-qa port-forward svc/product-qa 8080:80
    uv run agents/clients/invoke_qa.py --user alice --prompt "Does the Pro plan include SSO?"

URL resolution order: --url  >  $AIM3311_QA_URL  >  http://127.0.0.1:8080 (the port-forward).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import boto3
import requests

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from shared import config, identity  # noqa: E402

DEFAULT_PROMPT = "Does the Pro plan include SSO?"
DEFAULT_URL = "http://127.0.0.1:8080"  # kubectl port-forward svc/product-qa 8080:80
PORT_FORWARD_CMD = "kubectl --context aim3311-qa port-forward svc/product-qa 8080:80"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--user", default="alice", choices=list(config.DEMO_USERS) or None)
    ap.add_argument("--prompt", default=DEFAULT_PROMPT)
    ap.add_argument("--url", default=None, help=f"Agent base URL (else env AIM3311_QA_URL, else {DEFAULT_URL})")
    ap.add_argument("--profile", default=None)
    args = ap.parse_args()

    profile = args.profile or os.environ.get("AWS_PROFILE") or config.AWS_PROFILE
    try:
        session = boto3.Session(profile_name=profile, region_name=config.REGION)
    except Exception:
        session = boto3.Session(region_name=config.REGION)

    url = (args.url or os.environ.get("AIM3311_QA_URL") or DEFAULT_URL).rstrip("/")
    token = identity.id_token_for(args.user, session=session)
    try:
        resp = requests.post(
            f"{url}/invoke",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            data=json.dumps({"prompt": args.prompt}),
            timeout=120,
        )
    except requests.ConnectionError:
        print(f"[qa/eks] cannot reach {url}. Start the port-forward first:\n  {PORT_FORWARD_CMD}", file=sys.stderr)
        return 1
    print(f"[qa/eks] user={config.DEMO_USERS[args.user]['email']} status={resp.status_code}")
    print(resp.text[:800])
    return 0 if resp.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

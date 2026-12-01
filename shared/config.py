"""Adapter for the Python client scripts — NOT a second source of truth.

`infra/config.ts` is the single source of truth for all static demo config; it provisions
everything and emits the runtime values to `cdk-outputs.json`. This module only *reads* that
file for the handful of values the local invoke clients need. The one genuinely local value
is `AWS_PROFILE` (which credentials your laptop uses), which is not infrastructure.

Before anything is deployed `cdk-outputs.json` is absent and these resolve to empty/defaults;
the client scripts will tell you to deploy first.
"""
from __future__ import annotations

import json

from .outputs import load_outputs

_OUT = load_outputs()

# Local developer credential choice (not part of the deployed infrastructure).
AWS_PROFILE = "yiwenzhg+demo_marketing_dept_account-admin"

# Everything below is derived from the CDK outputs (infra/config.ts owns the values).
REGION = _OUT.get("Region", "us-west-2")
COGNITO_CLIENT_ID = _OUT.get("ClientId", "")

# {username: {email, team, cost_center}} from the Identity stack's DemoUsersJson output.
DEMO_USERS: dict[str, dict] = json.loads(_OUT["DemoUsersJson"]) if _OUT.get("DemoUsersJson") else {}
# Shared demo password (infra/config.ts DEMO_PASSWORD), from the Identity stack's DemoPassword output.
DEMO_PASSWORD = _OUT.get("DemoPassword", "")

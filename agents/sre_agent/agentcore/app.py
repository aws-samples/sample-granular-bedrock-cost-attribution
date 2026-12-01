"""sre_agent on Amazon Bedrock AgentCore Runtime (containerized).

sre_agent is a SUPERVISOR that spans THREE models to show per-agent cost tracking even when
one agent calls multiple models:
  * supervisor      -> Claude Sonnet 5 (frontier)  -- plans + delegates
  * nova_triage     -> Nova 2 Lite (efficient)     -- fast first-line triage sub-agent
  * kimi_deep_dive  -> Kimi K2.5 (in-region)        -- deep root-cause sub-agent

Flow per invocation:
  1. AgentCore validates the inbound Cognito JWT (inbound auth) and forwards the Authorization
     header (RequestHeaderAllowlist).
  2. We decode the validated claims (signature already checked by AgentCore) for user/team.
  3. The runtime does ONE AssumeRoleWithWebIdentity into the SRE federated role
     (RoleSessionName=email); ALL three models run under that per-user session, so every call
     attributes to the same role principal in CUR -> per-user AND per-agent.
  4. Each model call carries requestMetadata with agent="sre_agent" (so cost rolls up to the
     agent) and model=<the specific model> (so it also splits per model in the logs/dashboard).

  5. Every model call runs inside the SRE agent's Bedrock project (projectIdentifier; id
     injected by CDK as AIM3311_BEDROCK_PROJECT_ID) -> per-project usage.

Attribution derives from the signed token, never the request payload.
Self-contained: no imports from the repo's shared/agents packages.
"""
from __future__ import annotations

import functools
import os

import boto3
import jwt
from bedrock_agentcore.runtime import BedrockAgentCoreApp
from strands import Agent, tool
from strands.models import BedrockModel

app = BedrockAgentCoreApp()

AGENT_NAME = "sre_agent"
APP = "agents"
REGION = "us-west-2"
ROLE_NAME = "aim3311-sre-federated-role"  # SRE federated role, assumed per user
# Deploy-generated Bedrock project id (injected by CDK). Required: fail at startup rather
# than silently sending traffic to the account's default project.
BEDROCK_PROJECT_ID = os.environ["AIM3311_BEDROCK_PROJECT_ID"]


@functools.lru_cache(maxsize=1)
def _agent_role_arn() -> str:
    """Derive the SRE federated role ARN from the running account + the static role name,
    so no environment variable is needed."""
    account = boto3.client("sts", region_name=REGION).get_caller_identity()["Account"]
    return f"arn:aws:iam::{account}:role/{ROLE_NAME}"

# The three models this one agent spans: (model id, model tag, tier, routing).
SUPERVISOR = ("us.anthropic.claude-sonnet-5", "claude-sonnet-5", "frontier", "us")
NOVA = ("us.amazon.nova-2-lite-v1:0", "nova-2-lite", "efficient", "us")
# Kimi K2.5 runs in-region on demand (its foundation-model id, no us.* profile): the account
# has 0 cross-region tokens/min for Kimi K3, so every K3 call was throttled. K2.5 is priced
# far below Claude Sonnet 5, so it sits in the efficient tier; it stays its own per-model entry.
KIMI = ("moonshotai.kimi-k2.5", "kimi-k2.5", "efficient", "in-region")

SUPERVISOR_PROMPT = (
    "You are the SRE supervisor. Triage the incident and decide how to answer. For quick, "
    "routine checks (metric/alarm lookups, runbook first steps) call nova_triage. For hard "
    "root-cause analysis that needs deep reasoning, call kimi_deep_dive. Synthesize the "
    "sub-agents' findings into one concise, safe recommendation; never propose destructive "
    "actions without calling out the risk."
)
NOVA_PROMPT = (
    "You are a fast SRE triage specialist. Give the first read-only diagnostic steps for the "
    "issue in 2-4 bullet points. Be terse."
)
KIMI_PROMPT = (
    "You are a deep SRE root-cause analyst. Reason carefully about likely causes, correlations "
    "and failure modes, and propose the most probable root cause with justification."
)


def _bearer_token(context) -> str:
    headers = getattr(context, "request_headers", None) or {}
    auth = headers.get("Authorization") or headers.get("authorization") or ""
    return auth[7:] if auth[:7].lower() == "bearer " else auth


def _claims(token: str) -> dict:
    if not token:
        return {}
    try:
        return jwt.decode(token, options={"verify_signature": False})
    except jwt.InvalidTokenError:
        return {}


def _user(claims: dict) -> str:
    return claims.get("email") or claims.get("cognito:username") or claims.get("sub") or "unknown"


def _per_user_session(token: str, email: str) -> boto3.Session:
    """Assume the SRE federated role with the user's token -> per-user credentials (one assume,
    shared by all three models)."""
    creds = boto3.client("sts", region_name=REGION).assume_role_with_web_identity(
        RoleArn=_agent_role_arn(),
        RoleSessionName=email,
        WebIdentityToken=token,
        DurationSeconds=3600,
    )["Credentials"]
    return boto3.Session(
        aws_access_key_id=creds["AccessKeyId"],
        aws_secret_access_key=creds["SecretAccessKey"],
        aws_session_token=creds["SessionToken"],
        region_name=REGION,
    )


@app.entrypoint
def invoke(payload, context):
    token = _bearer_token(context)
    if not token:
        # AgentCore inbound auth should guarantee a token; fail closed if it's missing.
        raise RuntimeError("missing bearer token; cannot assume the per-user role")
    claims = _claims(token)
    user = _user(claims)
    team = claims.get("custom:team", "unknown")

    # ONE assume for the whole request; every model call reuses this per-user session.
    session = _per_user_session(token, user)

    def _model(spec: tuple[str, str, str, str]) -> BedrockModel:
        model_id, model_name, tier, routing = spec
        return BedrockModel(
            boto_session=session,
            model_id=model_id,
            max_tokens=1024,
            additional_args={
                "projectIdentifier": BEDROCK_PROJECT_ID,
                "requestMetadata": {
                    "project": "aim3311",
                    "app": APP,
                    "agent": AGENT_NAME,   # rolls all 3 models up to this agent
                    "model": model_name,   # splits per model within the agent
                    "tier": tier,
                    "user": user,
                    "team": team,
                    "routing": routing,
                    "env": "demo",
                }
            },
        )

    @tool
    def nova_triage(question: str) -> str:
        """Fast first-line triage via the Nova 2 Lite specialist. Use for routine, read-only
        diagnostic steps and quick lookups."""
        return str(Agent(model=_model(NOVA), system_prompt=NOVA_PROMPT)(question))

    @tool
    def kimi_deep_dive(question: str) -> str:
        """Deep root-cause analysis via the Kimi K2.5 specialist. Use for hard problems that need
        careful multi-step reasoning."""
        return str(Agent(model=_model(KIMI), system_prompt=KIMI_PROMPT)(question))

    supervisor = Agent(
        model=_model(SUPERVISOR),
        system_prompt=SUPERVISOR_PROMPT,
        tools=[nova_triage, kimi_deep_dive],
    )
    result = supervisor(payload.get("prompt") or payload.get("query") or "")
    return {
        "result": str(result),
        "attributed_user": user,
        "team": team,
        "agent": AGENT_NAME,
        "session_id": getattr(context, "session_id", None),
    }


if __name__ == "__main__":
    app.run()

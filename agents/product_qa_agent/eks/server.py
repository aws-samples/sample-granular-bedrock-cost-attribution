"""product_qa_agent on EKS Fargate with IN-POD Cognito JWT validation.

No managed inbound authorizer here (unlike AgentCore) -- this pod owns validation:

  1. read the Cognito ID token from the Authorization: Bearer header
  2. VERIFY it against the Cognito JWKS (signature + issuer + audience + expiry).
     Fail-closed: anything invalid -> 401 before any Bedrock call.
  3. derive user/team from the VALIDATED claims -> requestMetadata (per-request/user logs)
  4. AssumeRoleWithWebIdentity with the same ID token (RoleSessionName=email) ->
     per-user credentials -> invoice-level attribution (line_item_iam_principal)
  5. invoke product_qa_agent (Claude Sonnet 5) on the system inference profile (per-agent
     attribution comes from the assumed QA federated role, not an application profile),
     inside product_qa's Bedrock project (projectIdentifier) -> per-project usage

Attribution always derives from the signed token, never the request body.

No app config via env: the region and all resource names are static (below); the user pool id,
app client id, and QA federated role ARN are discovered at startup by name -- the pool/client via
cognito-idp List* (the pod IRSA role grants those read-only perms) and the role ARN from the
running account (sts:GetCallerIdentity). The model id is a static constant (MODEL_ID). The one
deploy-generated value passed via env is the Bedrock project id (AIM3311_BEDROCK_PROJECT_ID).
"""
from __future__ import annotations

import functools
import os

import boto3
import jwt
from fastapi import FastAPI, Header, HTTPException
from jwt import PyJWKClient
from pydantic import BaseModel
from strands import Agent
from strands.models import BedrockModel

REGION = "us-west-2"
MODEL_ID = "us.anthropic.claude-sonnet-5"  # Claude Sonnet 5 system inference profile (static)

# Static resource names (single source of truth is infra/config.ts NAMES); resolved to ids/ARNs
# at runtime so nothing is passed via env.
POOL_NAME = "aim3311-pool"
CLIENT_NAME = "aim3311-client"
ROLE_NAME = "aim3311-qa-federated-role"  # QA agent's federated role, assumed per user
# Deploy-generated Bedrock project id (injected by CDK). Required: fail at startup rather
# than silently sending traffic to the account's default project.
BEDROCK_PROJECT_ID = os.environ["AIM3311_BEDROCK_PROJECT_ID"]


@functools.lru_cache(maxsize=1)
def _pool_id() -> str:
    """Find the Cognito user pool id by its (unique) name."""
    idp = boto3.client("cognito-idp", region_name=REGION)
    for page in idp.get_paginator("list_user_pools").paginate(MaxResults=60):
        for pool in page["UserPools"]:
            if pool["Name"] == POOL_NAME:
                return pool["Id"]
    raise RuntimeError(f"Cognito user pool {POOL_NAME!r} not found in {REGION}")


@functools.lru_cache(maxsize=1)
def _client_id() -> str:
    """Find the app client id by its (unique) name within the pool."""
    idp = boto3.client("cognito-idp", region_name=REGION)
    paginator = idp.get_paginator("list_user_pool_clients")
    for page in paginator.paginate(UserPoolId=_pool_id(), MaxResults=60):
        for client in page["UserPoolClients"]:
            if client["ClientName"] == CLIENT_NAME:
                return client["ClientId"]
    raise RuntimeError(f"Cognito app client {CLIENT_NAME!r} not found in pool {POOL_NAME!r}")


@functools.lru_cache(maxsize=1)
def _agent_role_arn() -> str:
    """Derive the QA federated role ARN from the running account + the static role name."""
    account = boto3.client("sts", region_name=REGION).get_caller_identity()["Account"]
    return f"arn:aws:iam::{account}:role/{ROLE_NAME}"


@functools.lru_cache(maxsize=1)
def _issuer() -> str:
    return f"https://cognito-idp.{REGION}.amazonaws.com/{_pool_id()}"


@functools.lru_cache(maxsize=1)
def _jwks() -> PyJWKClient:
    return PyJWKClient(f"{_issuer()}/.well-known/jwks.json")  # caches signing keys

SYSTEM_PROMPT = (
    "You are Product QA, a precise product-knowledge assistant. Answer questions about "
    "product features, specifications, compatibility, and pricing tiers. Be concise and "
    "factual; if you are unsure, say so rather than guessing."
)

app = FastAPI(title="aim3311-product-qa-agent")


class InvokeRequest(BaseModel):
    prompt: str


def _validate(token: str) -> dict:
    """Verify the Cognito ID token fully (signature/issuer/audience/expiry)."""
    signing_key = _jwks().get_signing_key_from_jwt(token).key
    return jwt.decode(
        token,
        signing_key,
        algorithms=["RS256"],
        audience=_client_id(),
        issuer=_issuer(),
    )


def _per_user_session(token: str, email: str) -> boto3.Session:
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


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.post("/invoke")
def invoke(req: InvokeRequest, authorization: str = Header(default="")):
    token = authorization[7:] if authorization[:7].lower() == "bearer " else authorization
    if not token:
        raise HTTPException(status_code=401, detail="missing bearer token")
    try:
        claims = _validate(token)
    except Exception as e:  # invalid signature/issuer/audience/expiry -> fail closed
        raise HTTPException(status_code=401, detail=f"invalid token: {e}")

    user = claims.get("email") or claims.get("cognito:username") or claims.get("sub") or "unknown"
    team = claims.get("custom:team", "unknown")
    request_metadata = {
        "project": "aim3311",
        "app": "agents",
        "agent": "product_qa_agent",
        "model": "claude-sonnet-5",
        "tier": "frontier",
        "user": user,
        "team": team,
        "routing": "us",
        "env": "demo",
    }

    session = _per_user_session(token, user)
    model = BedrockModel(
        model_id=MODEL_ID,
        boto_session=session,
        max_tokens=1024,
        additional_args={"projectIdentifier": BEDROCK_PROJECT_ID, "requestMetadata": request_metadata},
    )
    agent = Agent(model=model, system_prompt=SYSTEM_PROMPT)
    result = agent(req.prompt)
    return {"result": str(result), "attributed_user": user, "team": team}

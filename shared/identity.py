"""Cognito ID-token minting for the local invoke clients.

The clients authenticate a demo user against Cognito and pass the resulting ID token as the
Bearer token to the deployed agent (EKS ALB / AgentCore). The agent itself then does
``AssumeRoleWithWebIdentity`` into its own per-agent federated role (RoleSessionName=email)
to run Bedrock under per-user, per-agent credentials — so no role-assumption happens here.
"""
from __future__ import annotations

import boto3

from . import config


def _cognito_id_token(client: "boto3.client", client_id: str, username: str, password: str) -> str:
    resp = client.initiate_auth(
        ClientId=client_id,
        AuthFlow="USER_PASSWORD_AUTH",
        AuthParameters={"USERNAME": username, "PASSWORD": password},
    )
    return resp["AuthenticationResult"]["IdToken"]


def id_token_for(
    user_key: str,
    *,
    password: str | None = None,
    session: boto3.Session | None = None,
) -> str:
    """Return a Cognito ID token for a demo user (uses the shared demo password if not given).

    Used by the deployed-agent invokers (AgentCore / EKS) as the Bearer token.
    """
    base = session or boto3.Session(region_name=config.REGION)
    user = config.DEMO_USERS[user_key]
    if password is None:
        password = config.DEMO_PASSWORD
    return _cognito_id_token(
        base.client("cognito-idp", region_name=config.REGION),
        config.COGNITO_CLIENT_ID,
        user["email"],
        password,
    )

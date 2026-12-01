# sre_agent on AgentCore Runtime

Containerized deployment of `sre_agent` to Amazon Bedrock AgentCore Runtime, with the
triggering user's identity flowing **JWT header → container → `requestMetadata`**.

## How attribution flows

```
User → (Cognito JWT as Bearer token) → AgentCore Runtime
         │  inbound JWT authorizer validates signature/issuer/expiry/claims
         │  Authorization header forwarded (request-header-allowlist)
         ▼
      app.py @entrypoint
         ├─ decode claims (no re-verify) → user=email, team=custom:team
         ├─ requestMetadata = {project,app,agent,model,tier,user,team,...}   → invocation logs (per-request / per-user)
         └─ modelId = sre application inference profile ARN                   → CUR resource tags (per-agent / per-model)
```

- **Per-request / per-user** detail: `requestMetadata` from the **validated** claims (tamper-proof — never from the payload body).
- **Per-agent / per-model** dollars: the sre application inference profile ARN as `modelId`.
- **Per-user dollars in CUR** (optional): set `AIM3311_PER_USER_CREDS=true` so the entrypoint also does `AssumeRoleWithWebIdentity` (RoleSessionName=email) and invokes Bedrock under the user's credentials → `line_item_iam_principal` = the user. When off, Bedrock runs under the AgentCore execution role (log-level per-user attribution only).

## Files
- `app.py` — the `BedrockAgentCoreApp` entrypoint (self-contained).
- `Dockerfile` — linux/arm64 image serving on port 8080.
- `requirements.txt` — `bedrock-agentcore`, `strands-agents`, `PyJWT`, `boto3`.

## Execution role (least privilege)
Trust `bedrock-agentcore.amazonaws.com`; permissions:
```json
{ "Effect":"Allow",
  "Action":["bedrock:InvokeModel","bedrock:InvokeModelWithResponseStream"],
  "Resource":[
    "arn:aws:bedrock:us-west-2:203918887596:application-inference-profile/<sre-profile-id>",
    "arn:aws:bedrock:us-east-1::foundation-model/amazon.nova-2-lite-v1:0",
    "arn:aws:bedrock:us-east-2::foundation-model/amazon.nova-2-lite-v1:0",
    "arn:aws:bedrock:us-west-2::foundation-model/amazon.nova-2-lite-v1:0"] }
```
(`AIM3311_PER_USER_CREDS=true` needs no extra perms — `AssumeRoleWithWebIdentity` is authorized by the token, and the shared role's trust policy already allows it.)

## Deploy (AgentCore starter toolkit)
```bash
pip install bedrock-agentcore-starter-toolkit
cd agents/sre_agent/agentcore

# Configure: Strands + Bedrock, Cognito JWT inbound auth, forward the Authorization header.
agentcore configure \
  --entrypoint app.py \
  --name aim3311-sre-agent \
  --execution-role arn:aws:iam::203918887596:role/<agentcore-sre-exec-role> \
  --authorizer-type CUSTOM_JWT \
  --discovery-url "https://cognito-idp.us-west-2.amazonaws.com/<user-pool-id>/.well-known/openid-configuration" \
  --allowed-clients "<app-client-id>" \
  --allowed-audience "<app-client-id>" \
  --request-header-allowlist Authorization \
  --env AIM3311_PROFILE_ARN_SRE=<sre application inference profile ARN> \
  --env AWS_REGION=us-west-2
  # optional invoice-level per-user:
  # --env AIM3311_PER_USER_CREDS=true --env AIM3311_SHARED_ROLE_ARN=arn:aws:iam::203918887596:role/aim3311-agents-federated-role

agentcore launch      # builds the arm64 image, pushes to ECR, creates the runtime
```

## Invoke (with a Cognito user's token)
```bash
# get an ID token for a demo user (same flow the local client uses)
TOKEN=$(uv run python - <<'PY'
import boto3
s=boto3.Session(region_name="us-west-2")
pw="Aim3311-Demo!2026"  # infra/config.ts DEMO_PASSWORD
cid=... # your app client id
print(s.client("cognito-idp").initiate_auth(ClientId=cid,AuthFlow="USER_PASSWORD_AUTH",
      AuthParameters={"USERNAME":"bob@aim3311.demo","PASSWORD":pw})["AuthenticationResult"]["IdToken"])
PY
)
agentcore invoke --bearer-token "$TOKEN" '{"prompt":"CPU alarm on web-tier, first checks?"}'
```
The response includes `attributed_user` (from the token) and `session_id`. Verify in the
invocation logs: `requestMetadata.user` = the caller's email, `modelId` = the sre profile ARN.

## Local test (no AgentCore)
```bash
cd agents/sre_agent/agentcore
AIM3311_PROFILE_ARN_SRE=<arn> AWS_REGION=us-west-2 python app.py   # serves on :8080
curl -s localhost:8080/invocations \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"prompt":"disk filling up on db host, what first?"}'
```

## Notes
- `requestMetadata` is construction-time in Strands, so `app.py` builds the model per
  request to carry each caller's metadata. `sre_agent` has no MCP/tool session, so this is
  cheap. For tool-heavy agents, hold one agent and mutate
  `model.config["additional_args"]["requestMetadata"]` before each call instead of
  rebuilding (rebuilding can tear down MCP sessions).
- IAM SigV4 callers (no JWT) carry user identity in the `X-Amzn-Bedrock-AgentCore-Runtime-User-Id`
  header instead; read that header in `_bearer_token`'s place if you use SigV4 inbound auth.

# product_qa_agent on EKS Fargate (in-pod JWT validation)

Deploys `product_qa_agent` (Claude Sonnet 5) to an EKS Fargate cluster. Unlike AgentCore,
there is no managed inbound authorizer — **the pod validates the Cognito ID token itself**.

The cluster runs a **single pod**: one `product-qa` replica, no load balancer, and no CoreDNS
(the pod resolves AWS endpoints through the VPC resolver with `dnsPolicy: Default`). Nothing is
exposed outside the cluster; you reach the pod through `kubectl port-forward`, which listens on
`127.0.0.1` on your machine only.

## Flow
```
client (Cognito ID token) ──HTTP 127.0.0.1:8080──> kubectl port-forward ──> Service ──> Fargate pod (FastAPI)
                                                                              ├─ verify token vs Cognito JWKS (sig/iss/aud/exp) → 401 if bad
                                                                              ├─ claims → requestMetadata {user,team,...}   (logs)
                                                                              ├─ AssumeRoleWithWebIdentity(RoleSessionName=email) (bill)
                                                                              └─ Bedrock Converse in the product_qa project (per-user creds, requestMetadata)
```

- Per-request/per-user **logs**: `requestMetadata` from the validated claims.
- Per-user **bill** (`line_item_iam_principal`): per-user `AssumeRoleWithWebIdentity` with the ID token.
- Per-agent **bill**: the call runs inside the `aim3311-product-qa` Bedrock project (its ARN is the CUR resource id).
- The pod needs **no Bedrock IAM permissions** — `AssumeRoleWithWebIdentity` is authorized by the token, and Bedrock runs under the resulting per-user credentials.

## Files
- `server.py` — FastAPI app: `/healthz`, `/invoke`. In-pod JWKS validation + per-user STS + agent.
- `Dockerfile` — linux/amd64, serves uvicorn on :8080 (inside the pod; no port is published).
- `requirements.txt` — fastapi, uvicorn, PyJWT[crypto], boto3, strands-agents.
- Infra: `infra/lib/6_eks-qa-stack.ts` (stack `Aim3311-EksQa`).

## Deploy
```bash
mwinit
export AWS_PROFILE="yiwenzhg+demo_marketing_dept_account-admin"
# Docker must be running (CDK builds the amd64 image; on Apple Silicon it cross-builds)
cd infra
npx cdk deploy Aim3311-EksQa --require-approval never   # ~15-20 min: EKS control plane + Fargate + NAT
```

## Invoke
```bash
aws eks update-kubeconfig --name aim3311-qa --alias aim3311-qa      # once
kubectl --context aim3311-qa port-forward svc/product-qa 8080:80    # keep running (binds 127.0.0.1)

# in another terminal
uv run agents/clients/invoke_qa.py --user alice --prompt "Does the Pro plan include SSO?"
```
Response includes `attributed_user: alice@aim3311.demo`. Verify in the invocation logs.
`scripts/generate_traffic.sh` starts and restarts the port-forward itself.

## Verify fail-closed
```bash
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8080/invoke -d '{"prompt":"x"}'   # expect 401 (no token)
```

## Logs
Pod stdout/stderr go to CloudWatch Logs group `/aws/eks/aim3311-qa/pods` (Fargate's built-in
Fluent Bit, configured by the `aws-logging` ConfigMap), or `kubectl --context aim3311-qa logs deploy/product-qa`.

## Teardown
```bash
cd infra && npx cdk destroy Aim3311-EksQa     # removes cluster, NAT, VPC, pod log group
```

## Notes
- `kubectl` and the EKS console's Resources tab work for the role named `EKS_ADMIN_ROLE_NAME`
  in `infra/config.ts` (mapped to `system:masters` in `aws-auth`), plus CDK's deploy roles.
- One replica means ~1 min of downtime while the pod restarts or redeploys.
- With no CoreDNS, in-cluster service names (`*.svc.cluster.local`) don't resolve. Nothing here
  uses them; restore CoreDNS (remove the `CoreDnsScaleToZero` patch) before adding services that do.
- Cost: EKS control plane (~$0.10/hr) + one Fargate pod + 1 NAT gateway. Destroy when done.

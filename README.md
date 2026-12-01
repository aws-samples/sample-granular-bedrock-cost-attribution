# 💰 AIM3311 — Granular Cost Attribution for Amazon Bedrock

![Amazon Bedrock](https://img.shields.io/badge/Amazon%20Bedrock-Projects-FF9900?logo=amazonaws&logoColor=white)
![AWS CDK](https://img.shields.io/badge/AWS%20CDK-TypeScript-3178C6?logo=typescript&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.13%2B-3776AB?logo=python&logoColor=white)
![Strands Agents](https://img.shields.io/badge/Strands-Agents-232F3E)

Clear LLM token cost attribution is the foundation of GenAI FinOps transparency. It is hard to get right because many applications, agents, and users can call the same model, and each user may work with several agents.

This repo configures AWS services to track Amazon Bedrock cost at the project (use case), user, and model level. It answers the real customer question: **who and what is driving my Bedrock spend?** — sliced by **user**, **app**, **agent**, and **model**. It is based on the blog post [*Introducing granular cost attribution for Amazon Bedrock*](https://aws.amazon.com/blogs/machine-learning/introducing-granular-cost-attribution-for-amazon-bedrock/).

# 🧩 Key AWS Services Used

## 📁 Amazon Bedrock Projects
Amazon Bedrock projects give each generative AI workload its own boundary within an AWS account. Projects help you organize and manage AI applications with better access control, cost tracking, and observability across your organization.
[User Guide](https://docs.aws.amazon.com/bedrock/latest/userguide/projects.html)

> [!NOTE]
> Bedrock projects are in preview in all commercial AWS Regions.

## 🧾 AWS Cost and Usage Report 2.0 (CUR)
AWS Cost and Usage Reports (CUR) contain the most comprehensive set of AWS cost and usage data. CUR publishes billing reports to an Amazon S3 bucket you own, broken down by hour, day, or month, by product or resource, or by tags you define.

In CUR 2.0, the `line_item_iam_principal` column shows which IAM principals call Amazon Bedrock, and `line_item_resource_id` shows which Bedrock project each charge belongs to.

## 📈 Amazon CloudWatch Logs & Metrics
CUR is the ground truth for the bill, but it has a ~24-hour delay. For near-real-time cost tracking, use CloudWatch Logs and Metrics. Each Bedrock invocation can pass per-request metadata (`requestMetadata`), and per-request token details are recorded in the model-invocation logs.

# 🎬 Example Scenarios

To mimic real-world usage, the demo sets up federated users and three agentic applications, each running in its **own Bedrock project**.

Users authenticate to **Cognito**; a pre-token Lambda signs `team`/`cost-center` **session tags** into the ID token, so users can't alter their own attribution. Each agent then calls `AssumeRoleWithWebIdentity` into its **own per-agent federated role** (`aim3311-qa-federated-role` / `aim3311-sre-federated-role`, each scoped to just that agent's models) with `RoleSessionName=<email>`. Every Bedrock call is therefore billed to `assumed-role/aim3311-<agent>-federated-role/<email>`.

![Demo architecture](demo_architecture.png)

## 🤖 Apps

| Agent | Folder | Model(s) | Hosting | Authorization |
|---|---|---|---|---|
| **product_qa_agent** | [`agents/product_qa_agent/`](agents/product_qa_agent/) | Claude Sonnet 5 | Amazon EKS on Fargate | Cognito JWT validated in the pod → per-user session on `aim3311-qa-federated-role` |
| **sre_agent** (supervisor) | [`agents/sre_agent/`](agents/sre_agent/) | Claude Sonnet 5 (supervisor), Nova 2 Lite (triage), Kimi K2.5 (deep dive) | Amazon Bedrock AgentCore Runtime | Cognito JWT inbound authorizer → per-user session on `aim3311-sre-federated-role` |
| **llm-summarizer** | [`agents/llm-summarizer/`](agents/llm-summarizer/) | Nova 2 Lite | AWS Lambda (hourly EventBridge schedule) | IAM execution role `aim3311-summarizer-role` (no end user) |

## 🗂️ Layout

```
infra/                          CDK app (TypeScript): all stacks + custom resources
├── config.ts                   single typed config — edit this, not env vars
├── bin/app.ts                  wires the stacks across us-west-2 and us-east-1
├── lib/
│   ├── 1_logging-stack.ts      model-invocation logging (skipped when reusing a log group)
│   ├── 2_billing-stack.ts      CUR 2.0 export → S3 → Glue → Athena (us-east-1)
│   ├── 3_bedrock-project.ts    shared Lambda that creates each app's Bedrock project + bedrockProject() helper
│   ├── 4_identity-stack.ts     Cognito, demo users, per-agent federated roles
│   ├── 5_summarizer-stack.ts   llm-summarizer Lambda + hourly schedule
│   ├── 6_eks-qa-stack.ts       EKS Fargate cluster for product_qa_agent
│   ├── 7_sre-agentcore-stack.ts  AgentCore Runtime for sre_agent
│   └── 8_monitoring-stack.ts   CloudWatch cost-attribution dashboard
└── handlers/
    ├── bedrock-project/        create / update / archive Bedrock projects
    └── pretoken/               Cognito pre-token trigger (signs session tags)
agents/
├── product_qa_agent/eks/       FastAPI container for EKS
├── sre_agent/agentcore/        Strands supervisor container for AgentCore
├── llm-summarizer/lambda/      scheduled Lambda handler
└── clients/                    invoke_qa.py, invoke_sre.py, invoke_summarizer.py — call the deployed agents
shared/                         config, identity (Cognito → STS), cdk-outputs.json loader
analysis/                       cost engine: invocation logs + CUR/Athena → $ per user / agent / model / project
├── run_analysis.py             entry point (--live, --segment A–E)
├── segments/                   A usage metrics · B invocation logs · C CUR/Athena · D attribution · E reconcile
└── pricing*.csv                list-price tables
scripts/
├── generate_traffic.sh         sustained traffic (manages the EKS port-forward)
├── call_bedrock_model.py       single Converse call inside a Bedrock project, with requestMetadata
├── delete_legacy_stacks.sh     removes old Aim455-* / CID-* stacks
└── uv_scripts.sh               sample analysis commands
```

# 🚀 Get Started

## ✅ Prerequisites

- **AWS account** with access to deploy the above infrastructure. 
- **Bedrock model access** in `us-west-2` for Claude Sonnet 5, Amazon Nova 2 Lite, and Kimi K2.5, with on-demand quota.
- **Tools**
  - [AWS CLI v2](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html)
  - [Node.js 22+](https://nodejs.org/) and npm (the AWS CDK CLI is installed with `npm install` and run via `npx cdk`)
  - [Python 3.13+](https://www.python.org/) 
  - [uv](https://docs.astral.sh/uv/)
  - [Docker](https://www.docker.com/), running during deploy (builds the agent container images and Lambda bundles)
  - [kubectl](https://kubernetes.io/docs/tasks/tools/), to port-forward to the product QA agent on EKS
- **CDK bootstrapped** in both `us-west-2` and `us-east-1` (covered in **Deploy** below).

## ⚙️ Update config

Check whether your account already sends Bedrock model-invocation logs to CloudWatch:

```bash
aws bedrock get-model-invocation-logging-configuration --region us-west-2 \
  --query loggingConfig.cloudWatchConfig.logGroupName --output text
```

- 🟡 **If prints `None`** → leave it empty (`""`). The `Aim3311-Logging` stack creates `/aws/bedrock/aim3311-invocation-logs` and turns logging on.
- 🟢 **If you get a log group name** → set set `EXISTING_INVOCATION_LOG_GROUP` in [`infra/config.ts`](infra/config.ts) to that name. The demo reuses it and leaves your logging setting alone. 
> Note: The dashboard and `analysis/` only read records tagged `requestMetadata.project = 'aim3311'`, so sharing a log group with other workloads is fine.



## 🛠️ Deploy

All settings live in [`infra/config.ts`](infra/config.ts): Region, model IDs, demo users, names, `EXISTING_INVOCATION_LOG_GROUP`, and `ACTIVATE_COST_ALLOCATION_TAGS` (payer accounts only). The account comes from your AWS profile.

```bash
export AWS_PROFILE=<your-aws-profile>

uv sync
cd infra && npm install

ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
npx cdk bootstrap aws://$ACCOUNT/us-west-2 aws://$ACCOUNT/us-east-1
npx cdk deploy --all --require-approval never --outputs-file cdk-outputs.json
```

Everything is infrastructure as code: Bedrock projects, model-invocation logging, Cognito users and passwords (stored in Secrets Manager under `aim3311/users/<user>`), the CUR 2.0 export with Glue and Athena, and optional cost-allocation tag activation. There are **no post-deploy scripts** and **no `.env`**. `cdk-outputs.json` is the single source of truth for the client scripts and the analysis engine.

## 🚦 Generate some traffic

```bash
# UC1 — the summarizer runs on an hourly EventBridge schedule (no trigger needed).
# To force a run now:
aws lambda invoke --function-name aim3311-summarizer /dev/stdout

# UC2 — per-user × per-agent × per-model
# The QA agent has no public endpoint; open a local port-forward first (separate terminal):
kubectl --context aim3311-qa port-forward svc/product-qa 8080:80
uv run agents/clients/invoke_qa.py  --user alice --prompt "Does the Pro plan include SSO?"
uv run agents/clients/invoke_sre.py --user bob   --prompt "CPU alarm on web-tier — first checks?"

# Or drive sustained traffic (manages the port-forward for you):
scripts/generate_traffic.sh
```

## 🔍 See the live attribution

```bash
# Near real time, in-account: price the invocation logs and group by user / agent / model.
uv run python analysis/run_analysis.py --live

# Billed $ from the CUR (once the export populates, ~24h):
uv run python analysis/run_analysis.py --live --segment ALL --billing-period <YYYY-MM>
```

- **CloudWatch dashboard** `aim3311-cost-attribution` reads the invocation log group (`EXISTING_INVOCATION_LOG_GROUP`, or `/aws/bedrock/aim3311-invocation-logs` if left empty).

## 🧾 See billing attribution

- **CUR 2.0 → Athena**: the `cur2` export lands in the billing bucket and is crawled into the Glue database `aim3311_cur`.
Sample queries has been provided in the `analysis/sql` folder. 

## 🧹 Teardown

```bash
cd infra && npx cdk destroy --all
```

Removes every resource; custom resources delete the demo users on the way down. EKS teardown takes ~40 minutes.

> [!CAUTION]
> - Destroying `Aim3311-Logging` turns off model-invocation logging for the account. If you set `EXISTING_INVOCATION_LOG_GROUP`, that stack was never deployed and your logging is left alone.
> - Bedrock projects are **archived, not deleted**. Archiving can't be undone, and there is no delete API.

Legacy `Aim455-*` / `CID-*` stacks from the old naming are separate. Clean them up with `scripts/delete_legacy_stacks.sh` (dry run by default; `--yes` to delete).

## ⚠️ Caveats

- **CUR usage-type strings** in `analysis/config.py` and `analysis/sql/` are placeholders; validate them against the real export (`SELECT DISTINCT line_item_usage_type ...`).
- **Prices** in `analysis/pricing*.csv` are list-price placeholders; the engine calibrates estimates against the real bill.

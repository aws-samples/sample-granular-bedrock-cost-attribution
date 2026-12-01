#!/usr/bin/env node
import * as cdk from "aws-cdk-lib";
import { LoggingStack } from "../lib/1_logging-stack";
import { BillingStack } from "../lib/2_billing-stack";
import { BedrockProjectStack } from "../lib/3_bedrock-project";
import { IdentityStack } from "../lib/4_identity-stack";
import { SummarizerStack } from "../lib/5_summarizer-stack";
import { EksQaStack } from "../lib/6_eks-qa-stack";
import { SreAgentCoreStack } from "../lib/7_sre-agentcore-stack";
import { MonitoringStack } from "../lib/8_monitoring-stack";
import {
  ACCOUNT, REGION, BILLING_REGION, PROJECT, ENV, OWNERSHIP_TAGS, EXISTING_INVOCATION_LOG_GROUP, REUSE_EXISTING_LOG_GROUP,
} from "../config";

const app = new cdk.App();

const env: cdk.Environment = { account: ACCOUNT, region: REGION };
const billingEnv: cdk.Environment = { account: ACCOUNT, region: BILLING_REGION };

// Stacks are declared in the same order as infra/lib (1_ ... 8_). CDK deploys them in
// dependency order (explicit addStackDependency calls + cross-stack references), not this order.

// 1. Logging (us-west-2): model-invocation log group + account-wide invocation logging.
//    Skipped when config.ts names an existing log group (EXISTING_INVOCATION_LOG_GROUP);
//    otherwise this stack creates the group and owns the account setting.
const logging = REUSE_EXISTING_LOG_GROUP ? undefined : new LoggingStack(app, "Aim3311-Logging", { env });

// 2. Billing (us-east-1): CUR 2.0 export -> S3 -> Glue table -> Athena, plus optional
//    cost-allocation tag activation. CUR Data Exports only exist in us-east-1.
const billing = new BillingStack(app, "Aim3311-Billing", { env: billingEnv });

// 3. Bedrock project handler (us-west-2): the ONE Lambda that creates / updates / archives
//    the Bedrock project declared in each app stack (5-7). Deploys before them, destroys after.
const bedrockProjects = new BedrockProjectStack(app, "Aim3311-BedrockProject", { env });

// 4. Identity (us-west-2): Cognito user pool + demo users, pre-token Lambda (team /
//    cost-center session tags), and the per-agent federated roles the agents assume per user.
const identity = new IdentityStack(app, "Aim3311-Identity", { env });

// 5. Summarizer (us-west-2): llm-summarizer Lambda on an hourly schedule, its IAM execution
//    role (the bill principal), and its Bedrock project.
const summarizer = new SummarizerStack(app, "Aim3311-Summarizer", { env });
summarizer.addStackDependency(bedrockProjects);

// 6. EKS QA (us-west-2): product_qa_agent on EKS Fargate (one pod, no load balancer) and its
//    Bedrock project. No prop references into the identity stack (the pod resolves pool /
//    client / role at runtime), so the identity ordering is explicit.
const eks = new EksQaStack(app, "Aim3311-EksQa", { env });
eks.addStackDependency(bedrockProjects);
eks.addStackDependency(identity);

// 7. SRE AgentCore (us-west-2): sre_agent supervisor on AgentCore Runtime with a Cognito JWT
//    inbound authorizer, and its Bedrock project. Depends on identity via the Cognito props.
const sre = new SreAgentCoreStack(app, "Aim3311-SreAgentCore", {
  env,
  clientId: identity.userPoolClientId,
  discoveryUrl: identity.discoveryUrl,
});
sre.addStackDependency(bedrockProjects);

// 8. Monitoring (us-west-2): CloudWatch cost-attribution dashboard over the invocation logs.
const monitoring = new MonitoringStack(app, "Aim3311-Monitoring", {
  env,
  logGroupName: logging?.logGroupName ?? EXISTING_INVOCATION_LOG_GROUP.trim(),
});

// Demo-wide tags on every stack.
const tags = { project: PROJECT, env: ENV };
for (const s of [logging, billing, bedrockProjects, identity, summarizer, eks, sre, monitoring]) {
  if (!s) continue;
  for (const [k, v] of Object.entries(tags)) cdk.Tags.of(s).add(k, v);
}

// Per-app ownership tags (app / team / cost-center) onto each GenAI app's infrastructure,
// so compute spend attributes by team / cost-center (Bedrock usage attributes per-agent via
// the agent's federated role principal).
for (const [stack, key] of [[summarizer, "summarizer"], [eks, "productQa"], [sre, "sre"]] as const) {
  for (const [k, v] of Object.entries(OWNERSHIP_TAGS[key])) cdk.Tags.of(stack).add(k, v);
}

app.synth();

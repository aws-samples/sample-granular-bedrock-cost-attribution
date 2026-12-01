/**
 * Single source of truth for the AIM3311 cost-attribution demo infrastructure.
 *
 * No .env and no config environment variables: edit the values in this file. Every stack
 * imports it. Runtime-generated identifiers (pool/client ids, project ids, role ARNs) are
 * NOT here -- they flow between stacks as CloudFormation references and out to
 * `cdk-outputs.json`.
 *
 * USAGE:
 *   cd infra && npx cdk deploy --all --require-approval never --outputs-file cdk-outputs.json
 */
export const PROJECT = "aim3311";
export const ENV = "demo";

/**
 * The account's EXISTING Bedrock model-invocation log group, if it already logs to CloudWatch
 * (most accounts that use Bedrock do). Find it with:
 *   aws bedrock get-model-invocation-logging-configuration \
 *     --query loggingConfig.cloudWatchConfig.logGroupName --output text
 *
 * - Set to that name: the Logging stack will not be NOT deployed and the demo reuses the group (the
 *   dashboard and analysis filter on requestMetadata.project, so sharing is fine).
 * - Leave as "unidentified" (or empty): the Logging stack creates INVOCATION_LOG_GROUP and
 *   takes over the account-wide logging setting -- replacing any existing config for every
 *   workload in the account/region -- and `cdk destroy` turns logging off again.
 */
export const EXISTING_INVOCATION_LOG_GROUP: string = "/aws/bedrock/aim3311-invocation-logs";
const _existingLogGroup = EXISTING_INVOCATION_LOG_GROUP.trim();

/**
 * Demo password shared by all demo users (meets the pool policy: 12+, upper, lower, digit, symbol).
 * Hardcoded on purpose -- DEMO ONLY. Anyone with it + the client id can mint tokens for these users.
 */
export const DEMO_PASSWORD = "Aim3311-Demo!2026";

/** Demo users created in Cognito (all use DEMO_PASSWORD). */
export interface DemoUser {
  readonly username: string;
  readonly email: string;
  readonly team: string;
  readonly costCenter: string;
}
export const DEMO_USERS: DemoUser[] = [
  { username: "alice", email: "alice@aim3311.demo", team: "marketing", costCenter: "MKT-001" },
  { username: "bob", email: "bob@aim3311.demo", team: "sre", costCenter: "SRE-002" },
];

/** Primary region for Bedrock, agents, logging. */
export const REGION = process.env.CDK_DEFAULT_REGION ?? "us-west-2";

/**
 * IAM role (name, in this account) mapped to `system:masters` on the EKS cluster, so it can
 * see pods and logs in the EKS console and use kubectl. This is the role you sign in to the
 * console / CLI with (the Isengard "admin" role here). Anyone who can assume it gets full
 * cluster admin.
 */
export const EKS_ADMIN_ROLE_NAME = "admin";

/**
 * Whether to activate cost-allocation tags via Cost Explorer during deploy.
 * `ce:UpdateCostAllocationTagsStatus` only works from the management/payer account;
 * linked member accounts get AccessDenied. Off by default -- activate the tags once,
 * out of band, in the payer account. Set to true when deploying from a payer account to let
 * the stack do it automatically.
 */
export const ACTIVATE_COST_ALLOCATION_TAGS: boolean = false;

export type AppKey = "productQa" | "sre" | "summarizer";

/**
 * Per-app ownership tags (app / team / cost-center). Applied to each GenAI app's
 * infrastructure (compute, roles, etc.) so compute spend attributes by these dimensions.
 * Bedrock usage itself attributes per-agent via the agent's federated role principal.
 * Values are demo placeholders -- adjust team / cost-center to your real org dimensions.
 */
export const OWNERSHIP_TAGS: Record<AppKey, Record<string, string>> = {
  productQa: { app: "agents", team: "product-qa", "cost-center": "CC-PRODUCT-QA" },
  sre: { app: "agents", team: "sre", "cost-center": "CC-SRE" },
  summarizer: { app: "llm-summarizer", team: "platform", "cost-center": "APP-SUMMARIZER" },
};

/** ----------------- Variables below can be left as default ----------------- */
/** The account of the credentials the CDK CLI runs with (your AWS_PROFILE). */
export const ACCOUNT: string = (() => {
  const account = process.env.CDK_DEFAULT_ACCOUNT;
  if (!account) {
    throw new Error("No AWS account resolved: export AWS_PROFILE.");
  }
  return account;
})();

/** CUR 2.0 Data Exports must be created in us-east-1. */
export const BILLING_REGION = "us-east-1";

/** System (cross-region) inference profiles the agents invoke directly (no app profiles). */
export const SRC_CLAUDE_SONNET5 = "us.anthropic.claude-sonnet-5";
export const SRC_NOVA2_LITE = "us.amazon.nova-2-lite-v1:0";

/** Regions a us.* cross-region profile may route to (for FM resource ARNs in IAM). */
export const US_FM_REGIONS = ["us-east-1", "us-east-2", "us-west-2"];

export const FM_CLAUDE_SONNET5 = "anthropic.claude-sonnet-5";
export const FM_NOVA2_LITE = "amazon.nova-2-lite-v1:0";
/**
 * Kimi K2.5 (sre_agent deep-dive sub-agent) is invoked IN-REGION by its foundation-model id
 * (on-demand quota), not through a us.* cross-region profile: this account has 0 cross-region
 * tokens/min for Kimi K3, so every K3 call was throttled.
 */
export const FM_KIMI_K2_5 = "moonshotai.kimi-k2.5";

/** The invocation-log group name (fixed so analysis can resolve it from outputs). */
export const INVOCATION_LOG_GROUP = `/aws/bedrock/${PROJECT}-invocation-logs`;

/** Placeholder meaning "no existing invocation log group; let the Logging stack create one". */
export const UNIDENTIFIED_LOG_GROUP = "unidentified";

/** True when EXISTING_INVOCATION_LOG_GROUP names a real group to reuse. */
export const REUSE_EXISTING_LOG_GROUP =
  _existingLogGroup !== "" && _existingLogGroup !== UNIDENTIFIED_LOG_GROUP;

/** Cost-allocation tag keys we attach to the agent principals + compute resources. */
export const TAG_KEYS = ["project", "app", "agent", "model", "tier", "team", "cost-center"];
/** Resource names (stable, so teardown + cross-references are predictable). */
export const NAMES = {
  userPool: `${PROJECT}-pool`,
  userPoolClient: `${PROJECT}-client`,
  qaFederatedRole: `${PROJECT}-qa-federated-role`,
  sreFederatedRole: `${PROJECT}-sre-federated-role`,
  summarizerRole: `${PROJECT}-summarizer-role`,
  summarizerFn: `${PROJECT}-summarizer`,
  loggingDeliveryRole: `${PROJECT}-bedrock-logging-role`,
  eksCluster: `${PROJECT}-qa`,
  // Fargate pod stdout/stderr (via the aws-observability Fluent Bit ConfigMap).
  eksPodLogGroup: `/aws/eks/${PROJECT}-qa/pods`,
  sreRuntime: `${PROJECT}_sre_agent`, // pattern: letter + [A-Za-z0-9_]{0,47}
  glueDatabase: `${PROJECT}_cur`,
  curExport: `${PROJECT}-cur2`,
  athenaWorkgroup: `${PROJECT}-cur`,
  dashboard: `${PROJECT}-cost-attribution`,
  // Shared Lambda (Aim3311-BedrockProject stack) that creates every app's Bedrock project.
  bedrockProjectHandler: `${PROJECT}-bedrock-project-handler`,
  // Amazon Bedrock projects, one per GenAI app (each created in that app's own stack).
  summarizerProject: `${PROJECT}-summarizer`,
  productQaProject: `${PROJECT}-product-qa`,
  sreProject: `${PROJECT}-sre`,
};

/** Env var through which each agent receives its Bedrock project id (deploy-generated). */
export const PROJECT_ID_ENV = "AIM3311_BEDROCK_PROJECT_ID";

/** Tags for an app's Bedrock project: demo tags + that app's ownership tags + agent. */
export const projectTags = (key: AppKey, agent: string): Record<string, string> => ({
  project: PROJECT,
  env: ENV,
  agent,
  ...OWNERSHIP_TAGS[key],
});

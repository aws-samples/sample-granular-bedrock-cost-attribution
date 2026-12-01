import * as cdk from "aws-cdk-lib";
import * as path from "path";
import { Construct } from "constructs";
import * as iam from "aws-cdk-lib/aws-iam";
import * as ecrAssets from "aws-cdk-lib/aws-ecr-assets";
import * as agentcore from "aws-cdk-lib/aws-bedrockagentcore";
import { NAMES, PROJECT_ID_ENV, projectTags } from "../config";
import { bedrockProject } from "./3_bedrock-project";

export interface SreAgentCoreStackProps extends cdk.StackProps {
  /** Cognito app client id (from the Identity stack) for the JWT authorizer. */
  readonly clientId: string;
  /** Cognito OIDC discovery URL (from the Identity stack). */
  readonly discoveryUrl: string;
}

/**
 * Deploys sre_agent to Amazon Bedrock AgentCore Runtime.
 *
 * Builds the ARM64 container from agents/sre_agent/agentcore, creates a least-privilege
 * execution role, and creates the AgentCore Runtime with:
 *   - a Cognito CUSTOM_JWT inbound authorizer (restricted to the demo app client), and
 *   - RequestHeaderAllowlist=["Authorization"] so the user's JWT reaches app.py, which
 *     decodes the validated claims into requestMetadata (per-request/per-user attribution).
 *
 * sre_agent is a SUPERVISOR spanning 3 models (Claude Sonnet 5 supervisor + Nova 2 Lite and
 * Kimi K2.5 sub-agents). All calls run under the one SRE federated role (assumed per user), so
 * cost rolls up per-user/per-agent in CUR regardless of model; the SRE role is scoped to all
 * three system inference profiles (see identity-stack). No application inference profiles.
 * Every call runs inside the SRE agent's own Bedrock project (created here); the federated
 * role (owned by the identity stack) is granted inference in that project from this stack.
 */
export class SreAgentCoreStack extends cdk.Stack {
  constructor(scope: Construct, id: string, props: SreAgentCoreStackProps) {
    super(scope, id, props);

    const project = bedrockProject(this, NAMES.sreProject, projectTags("sre", "sre_agent"));
    // Imported by its static name (no cross-stack reference back into the identity stack).
    project.grantInvoke(iam.Role.fromRoleName(this, "SreFederatedRole", NAMES.sreFederatedRole));

    // Build + push the ARM64 agent image (AgentCore requires linux/arm64).
    const image = new ecrAssets.DockerImageAsset(this, "SreAgentImage", {
      directory: path.join(__dirname, "..", "..", "agents", "sre_agent", "agentcore"),
      platform: ecrAssets.Platform.LINUX_ARM64,
    });

    // Least-privilege execution role for the runtime.
    const execRole = new iam.Role(this, "SreAgentExecRole", {
      roleName: "aim3311-sre-agentcore-exec",
      assumedBy: new iam.ServicePrincipal("bedrock-agentcore.amazonaws.com", {
        conditions: {
          StringEquals: { "aws:SourceAccount": this.account },
          ArnLike: { "aws:SourceArn": `arn:aws:bedrock-agentcore:${this.region}:${this.account}:*` },
        },
      }),
      description: "Execution role for the aim3311 sre_agent AgentCore runtime",
    });

    // No Bedrock permissions on the exec role: every model call runs under the user's
    // assumed federated role (per-user/per-agent attribution). The exec role only bootstraps
    // the runtime; AssumeRoleWithWebIdentity is authorized by the federated role's trust policy,
    // not by this role, so it needs no sts permission here either.
    // Runtime plumbing: logs, tracing, metrics.
    execRole.addToPolicy(new iam.PolicyStatement({
      sid: "Observability",
      actions: [
        "logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams",
        "xray:PutTraceSegments", "xray:PutTelemetryRecords", "xray:GetSamplingRules", "xray:GetSamplingTargets",
      ],
      resources: ["*"],
    }));
    execRole.addToPolicy(new iam.PolicyStatement({
      sid: "Metrics",
      actions: ["cloudwatch:PutMetricData"],
      resources: ["*"],
      conditions: { StringEquals: { "cloudwatch:namespace": "bedrock-agentcore" } },
    }));
    // Pull the agent image from the CDK assets ECR repo. AgentCore validates the ECR URI
    // against this role at create time, so the grant (a separate IAM::Policy resource) MUST
    // exist before the runtime -- enforced with applyBefore() below.
    const pullGrant = image.repository.grantPull(execRole);

    const runtime = new agentcore.CfnRuntime(this, "SreRuntime", {
      agentRuntimeName: "aim3311_sre_agent", // pattern: letter + [A-Za-z0-9_]{0,47}
      roleArn: execRole.roleArn,
      agentRuntimeArtifact: {
        containerConfiguration: { containerUri: image.imageUri },
      },
      networkConfiguration: { networkMode: "PUBLIC" },
      protocolConfiguration: "HTTP",
      // app.py hardcodes the region and derives the SRE federated role ARN from the running
      // account (sts:GetCallerIdentity) + the static role name; only the project id is injected.
      environmentVariables: {
        AWS_REGION: this.region,
        [PROJECT_ID_ENV]: project.projectId,
      },
      authorizerConfiguration: {
        customJwtAuthorizer: {
          discoveryUrl: props.discoveryUrl,
          // Validate the `aud` claim only. We send the Cognito ID TOKEN (it carries aud +
          // email + custom:team, which app.py reads). Do NOT set allowedClients here: that
          // validates the `client_id` claim, which exists on access tokens but not ID
          // tokens, and would 401 with "client_id value mismatch".
          allowedAudience: [props.clientId],
        },
      },
      // Forward the caller's JWT so app.py can read the validated claims.
      requestHeaderConfiguration: { requestHeaderAllowlist: ["Authorization"] },
    });

    // Ensure the ECR pull policy (and the whole exec role) exist before AgentCore
    // validates the image URI against the role.
    pullGrant.applyBefore(runtime);
    runtime.node.addDependency(execRole);

    new cdk.CfnOutput(this, "AgentRuntimeArn", { value: runtime.ref });
    new cdk.CfnOutput(this, "AgentRuntimeId", { value: runtime.attrAgentRuntimeId });
    new cdk.CfnOutput(this, "ExecRoleArn", { value: execRole.roleArn });
    new cdk.CfnOutput(this, "SreProjectId", { value: project.projectId });
    new cdk.CfnOutput(this, "SreProjectArn", { value: project.projectArn });
  }
}

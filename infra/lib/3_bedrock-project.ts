import * as path from "path";
import * as cdk from "aws-cdk-lib";
import * as iam from "aws-cdk-lib/aws-iam";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as logs from "aws-cdk-lib/aws-logs";
import { Construct } from "constructs";
import { NAMES } from "../config";

/**
 * The ONE Lambda that manages Amazon Bedrock projects for every app stack.
 *
 * CloudFormation has no AWS::Bedrock::Project type yet, so each app stack declares a
 * `Custom::BedrockProject` resource (via `bedrockProject()` below) whose ServiceToken is this
 * function. CloudFormation invokes it directly (no cr.Provider framework):
 * create -> create_project, update -> update_project + tag sync (same id),
 * delete -> archive_project. There is no delete API; archive is terminal.
 *
 * Deploy this stack before the app stacks and destroy it after them (bin/app.ts adds the
 * dependencies), so the app stacks can still archive their projects on `cdk destroy`.
 */
export class BedrockProjectStack extends cdk.Stack {
  constructor(scope: Construct, id: string, props?: cdk.StackProps) {
    super(scope, id, props);

    const srcDir = path.join(__dirname, "..", "handlers", "bedrock-project");
    const fn = new lambda.Function(this, "Handler", {
      functionName: NAMES.bedrockProjectHandler,
      description: "Creates / updates / archives Amazon Bedrock projects (Custom::BedrockProject)",
      runtime: lambda.Runtime.PYTHON_3_13,
      architecture: lambda.Architecture.ARM_64,
      handler: "index.handler",
      // The runtime's bundled boto3 predates the Projects API, so bundle a current one.
      code: lambda.Code.fromAsset(srcDir, {
        bundling: {
          image: lambda.Runtime.PYTHON_3_13.bundlingImage,
          platform: "linux/arm64",
          command: ["bash", "-c", "pip install -q -r requirements.txt -t /asset-output && cp -au index.py /asset-output/"],
        },
      }),
      timeout: cdk.Duration.minutes(2),
      // CloudFormation invokes custom-resource Lambdas asynchronously. The handler always
      // reports back, so never let Lambda retry (a retried Create would make a 2nd project).
      retryAttempts: 0,
      // Explicit log group (retention + deleted with the stack). Without it Lambda creates
      // its group on first run, outside CloudFormation, and it outlives `cdk destroy`.
      logGroup: new logs.LogGroup(this, "HandlerLogs", {
        logGroupName: `/aws/lambda/${NAMES.bedrockProjectHandler}`,
        retention: logs.RetentionDays.ONE_MONTH,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      }),
    });
    fn.addToRolePolicy(
      new iam.PolicyStatement({
        sid: "ManageBedrockProjects",
        actions: [
          "bedrock:CreateProject",
          "bedrock:GetProject",
          "bedrock:UpdateProject",
          "bedrock:ArchiveProject",
          "bedrock:TagResource",
          "bedrock:UntagResource",
        ],
        resources: [this.formatArn({ service: "bedrock", resource: "project", resourceName: "*" })],
      }),
    );

    new cdk.CfnOutput(this, "HandlerFunctionName", { value: fn.functionName });
  }
}

/** What an app stack gets back from `bedrockProject()`. */
export interface BedrockProjectRef {
  readonly projectId: string;
  readonly projectArn: string;
  /** Allow `grantee` to run inference inside this project (Converse / InvokeModel and streams). */
  grantInvoke(grantee: iam.IGrantable): iam.Grant;
}

/**
 * Declare an Amazon Bedrock project in an app stack. Adds ONE resource (the project) that is
 * handled by the shared BedrockProjectStack Lambda -- no per-stack Lambda or provider.
 *
 * Don't change the "Project" construct id or the parent scope: CloudFormation would replace
 * the resource, creating a new project and archiving the old one (irreversible).
 */
export function bedrockProject(
  scope: Construct,
  projectName: string,
  tags: Record<string, string> = {},
): BedrockProjectRef {
  const stack = cdk.Stack.of(scope);
  const resource = new cdk.CustomResource(scope, "Project", {
    resourceType: "Custom::BedrockProject",
    // Built from the handler's fixed name (not a cross-stack export), so the handler stack
    // can be updated independently of the app stacks.
    serviceToken: stack.formatArn({
      service: "lambda",
      resource: "function",
      resourceName: NAMES.bedrockProjectHandler,
      arnFormat: cdk.ArnFormat.COLON_RESOURCE_NAME,
    }),
    // Fail in minutes, not CloudFormation's 1-hour default, if the handler never responds.
    serviceTimeout: cdk.Duration.minutes(5),
    properties: { Name: projectName, Tags: tags },
  });

  const projectArn = resource.getAttString("Arn");
  return {
    projectId: resource.getAttString("Id"),
    projectArn,
    grantInvoke: (grantee) =>
      iam.Grant.addToPrincipal({
        grantee,
        actions: ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
        resourceArns: [projectArn],
      }),
  };
}

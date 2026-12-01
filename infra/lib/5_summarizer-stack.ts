import * as cdk from "aws-cdk-lib";
import * as path from "path";
import { Construct } from "constructs";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as iam from "aws-cdk-lib/aws-iam";
import * as logs from "aws-cdk-lib/aws-logs";
import * as events from "aws-cdk-lib/aws-events";
import * as targets from "aws-cdk-lib/aws-events-targets";
import { NAMES, PROJECT_ID_ENV, SRC_NOVA2_LITE, US_FM_REGIONS, FM_NOVA2_LITE, projectTags } from "../config";
import { bedrockProject } from "./3_bedrock-project";

export interface SummarizerStackProps extends cdk.StackProps {}

/**
 * UC1: the llm-summarizer Lambda.
 *
 * Runs under a dedicated, cost-allocation-tagged execution role (IAM-principal attribution)
 * and calls the Nova 2 Lite SYSTEM inference profile directly (no application inference
 * profile); the FM is reachable only THROUGH that system profile. Every call runs inside the
 * summarizer's own Bedrock project (created here), so its usage reports per project.
 */
export class SummarizerStack extends cdk.Stack {
  constructor(scope: Construct, id: string, props?: SummarizerStackProps) {
    super(scope, id, props);

    const fnName = NAMES.summarizerFn;
    const systemProfileArn = `arn:aws:bedrock:${this.region}:${this.account}:inference-profile/${SRC_NOVA2_LITE}`;
    const novaFmArns = US_FM_REGIONS.map((r) => `arn:aws:bedrock:${r}::foundation-model/${FM_NOVA2_LITE}`);

    const execRole = new iam.Role(this, "SummarizerRole", {
      roleName: NAMES.summarizerRole,
      assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"),
      description: "Execution role for the AIM3311 llm-summarizer (IAM-principal cost attribution)",
    });
    // Ownership tags (app / team / cost-center) are applied stack-wide in bin/app.ts via
    // OWNERSHIP_TAGS.summarizer, so they land on the function, role, log group, and schedule.

    const logGroup = new logs.LogGroup(this, "SummarizerLogs", {
      logGroupName: `/aws/lambda/${fnName}`,
      retention: logs.RetentionDays.ONE_MONTH,
      removalPolicy: cdk.RemovalPolicy.DESTROY,
    });
    logGroup.grantWrite(execRole);

    // Invoke the Nova 2 Lite system inference profile; the FM is reachable only through it.
    execRole.addToPolicy(
      new iam.PolicyStatement({
        sid: "InvokeSystemProfile",
        actions: ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
        resources: [systemProfileArn],
      }),
    );
    execRole.addToPolicy(
      new iam.PolicyStatement({
        sid: "InvokeNovaFmThroughProfileOnly",
        actions: ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
        resources: novaFmArns,
        conditions: { ArnLike: { "bedrock:InferenceProfileArn": systemProfileArn } },
      }),
    );

    const project = bedrockProject(this, NAMES.summarizerProject, projectTags("summarizer", "llm-summarizer"));
    project.grantInvoke(execRole);

    // The Lambda runtime's bundled boto3 predates the Projects API (projectIdentifier), so
    // bundle a current boto3 from requirements.txt with the handler.
    const srcDir = path.join(__dirname, "..", "..", "agents", "llm-summarizer", "lambda");
    const fn = new lambda.Function(this, "SummarizerFn", {
      functionName: fnName,
      runtime: lambda.Runtime.PYTHON_3_13,
      architecture: lambda.Architecture.ARM_64,
      handler: "handler.handler",
      code: lambda.Code.fromAsset(srcDir, {
        bundling: {
          image: lambda.Runtime.PYTHON_3_13.bundlingImage,
          platform: "linux/arm64",
          command: ["bash", "-c", "pip install -q -r requirements.txt -t /asset-output && cp -au handler.py /asset-output/"],
        },
      }),
      role: execRole,
      timeout: cdk.Duration.seconds(60),
      memorySize: 256,
      reservedConcurrentExecutions: 5,
      logGroup,
      // The model id is hardcoded in handler.py; only the deploy-generated project id is injected.
      environment: { [PROJECT_ID_ENV]: project.projectId },
    });

    // Runs on a schedule (no HTTP, no caller) to keep producing attributable traffic.
    new events.Rule(this, "SummarizerSchedule", {
      ruleName: `${fnName}-schedule`,
      description: "Invoke the AIM3311 summarizer on a timer to generate attributed Bedrock usage",
      schedule: events.Schedule.rate(cdk.Duration.hours(1)),
      targets: [new targets.LambdaFunction(fn)],
    });

    new cdk.CfnOutput(this, "FunctionName", { value: fn.functionName });
    new cdk.CfnOutput(this, "SummarizerRoleArn", { value: execRole.roleArn });
    new cdk.CfnOutput(this, "SummarizerProjectId", { value: project.projectId });
    new cdk.CfnOutput(this, "SummarizerProjectArn", { value: project.projectArn });
  }
}

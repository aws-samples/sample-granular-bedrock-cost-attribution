import * as cdk from "aws-cdk-lib";
import { Construct } from "constructs";
import * as logs from "aws-cdk-lib/aws-logs";
import * as iam from "aws-cdk-lib/aws-iam";
import * as kms from "aws-cdk-lib/aws-kms";
import * as cr from "aws-cdk-lib/custom-resources";
import { INVOCATION_LOG_GROUP, NAMES } from "../config";

/**
 * Model-invocation logging destination + the account-level enablement.
 *
 * Creates the KMS-encrypted CloudWatch log group and the Bedrock delivery role, then
 * turns ON model-invocation logging via a custom resource (PutModelInvocationLoggingConfiguration
 * has no native CloudFormation resource). This replaces scripts/enable_invocation_logging.py.
 */
export class LoggingStack extends cdk.Stack {
  public readonly logGroupName = INVOCATION_LOG_GROUP;
  public readonly logGroupArn: string;
  public readonly deliveryRoleArn: string;

  constructor(scope: Construct, id: string, props?: cdk.StackProps) {
    super(scope, id, props);

    const logGroupArn = `arn:aws:logs:${this.region}:${this.account}:log-group:${this.logGroupName}`;

    // Customer-managed key -- invocation logs hold full prompts and responses (M3).
    const key = new kms.Key(this, "LogKey", {
      description: "AIM3311 Bedrock invocation-log encryption key",
      enableKeyRotation: true,
      removalPolicy: cdk.RemovalPolicy.DESTROY, // demo
    });
    key.addToResourcePolicy(
      new iam.PolicyStatement({
        principals: [new iam.ServicePrincipal(`logs.${this.region}.amazonaws.com`)],
        actions: ["kms:Encrypt*", "kms:Decrypt*", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:Describe*"],
        resources: ["*"],
        conditions: { ArnEquals: { "kms:EncryptionContext:aws:logs:arn": logGroupArn } },
      }),
    );

    const logGroup = new logs.LogGroup(this, "InvocationLogs", {
      logGroupName: this.logGroupName,
      retention: logs.RetentionDays.ONE_MONTH,
      encryptionKey: key,
      removalPolicy: cdk.RemovalPolicy.DESTROY,
    });

    // Least-privilege delivery role: write only to this log group's streams.
    const deliveryRole = new iam.Role(this, "BedrockLoggingRole", {
      roleName: NAMES.loggingDeliveryRole,
      assumedBy: new iam.ServicePrincipal("bedrock.amazonaws.com", {
        conditions: {
          StringEquals: { "aws:SourceAccount": this.account },
          ArnLike: { "aws:SourceArn": `arn:aws:bedrock:${this.region}:${this.account}:*` },
        },
      }),
      description: "Bedrock model-invocation logging delivery role (AIM3311 demo)",
    });
    deliveryRole.addToPolicy(
      new iam.PolicyStatement({
        actions: ["logs:CreateLogStream", "logs:PutLogEvents"],
        resources: [`${logGroupArn}:log-stream:*`],
      }),
    );

    // Turn ON account-level model-invocation logging (no native CFN resource).
    const enable = new cr.AwsCustomResource(this, "EnableInvocationLogging", {
      onUpdate: {
        service: "bedrock",
        action: "PutModelInvocationLoggingConfiguration",
        parameters: {
          loggingConfig: {
            cloudWatchConfig: { logGroupName: this.logGroupName, roleArn: deliveryRole.roleArn },
            textDataDeliveryEnabled: true,
            imageDataDeliveryEnabled: false,
            embeddingDataDeliveryEnabled: false,
          },
        },
        physicalResourceId: cr.PhysicalResourceId.of(`${this.account}-invocation-logging`),
      },
      onDelete: {
        service: "bedrock",
        action: "DeleteModelInvocationLoggingConfiguration",
      },
      policy: cr.AwsCustomResourcePolicy.fromStatements([
        new iam.PolicyStatement({
          actions: [
            "bedrock:PutModelInvocationLoggingConfiguration",
            "bedrock:DeleteModelInvocationLoggingConfiguration",
            "bedrock:GetModelInvocationLoggingConfiguration",
          ],
          resources: ["*"],
        }),
        new iam.PolicyStatement({
          actions: ["iam:PassRole"],
          resources: [deliveryRole.roleArn],
          conditions: { StringEquals: { "iam:PassedToService": "bedrock.amazonaws.com" } },
        }),
      ]),
      installLatestAwsSdk: false,
    });
    enable.node.addDependency(deliveryRole, logGroup);

    this.logGroupArn = logGroup.logGroupArn;
    this.deliveryRoleArn = deliveryRole.roleArn;

    new cdk.CfnOutput(this, "LogGroupName", { value: this.logGroupName });
    new cdk.CfnOutput(this, "DeliveryRoleArn", { value: this.deliveryRoleArn });
  }
}

import * as cdk from "aws-cdk-lib";
import * as path from "path";
import { Construct } from "constructs";
import * as cognito from "aws-cdk-lib/aws-cognito";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as iam from "aws-cdk-lib/aws-iam";
import * as logs from "aws-cdk-lib/aws-logs";
import * as cr from "aws-cdk-lib/custom-resources";
import {
  DEMO_USERS, DEMO_PASSWORD, NAMES, PROJECT, US_FM_REGIONS,
  SRC_CLAUDE_SONNET5, SRC_NOVA2_LITE,
  FM_CLAUDE_SONNET5, FM_NOVA2_LITE, FM_KIMI_K2_5,
} from "../config";

/**
 * Federated-user identity for per-user/per-agent Bedrock cost attribution, plus demo users.
 *
 * Cognito pool registered as an IAM OIDC provider; a pre-token-generation Lambda injects
 * session-tag claims. ONE federated role PER AGENT is assumable via AssumeRoleWithWebIdentity
 * + TagSession, each scoped to that agent's model, so the agent is identified by its role
 * principal in CUR. Demo users are native Cognito users with a hardcoded demo password.
 */
export class IdentityStack extends cdk.Stack {
  public readonly userPoolId: string;
  public readonly userPoolClientId: string;
  public readonly discoveryUrl: string;
  public readonly qaFederatedRoleArn: string;
  public readonly sreFederatedRoleArn: string;

  constructor(scope: Construct, id: string, props?: cdk.StackProps) {
    super(scope, id, props);

    const preTokenName = `${PROJECT}-pretoken-tags`;
    const preTokenLogs = new logs.LogGroup(this, "PreTokenLogs", {
      logGroupName: `/aws/lambda/${preTokenName}`,
      retention: logs.RetentionDays.ONE_MONTH,
      removalPolicy: cdk.RemovalPolicy.DESTROY,
    });
    const preToken = new lambda.Function(this, "PreTokenFn", {
      functionName: preTokenName,
      runtime: lambda.Runtime.PYTHON_3_13,
      architecture: lambda.Architecture.ARM_64,
      handler: "index.handler",
      code: lambda.Code.fromAsset(path.join(__dirname, "..", "handlers", "pretoken")),
      timeout: cdk.Duration.seconds(10),
      logGroup: preTokenLogs,
    });

    const pool = new cognito.UserPool(this, "UserPool", {
      userPoolName: NAMES.userPool,
      selfSignUpEnabled: false,
      signInAliases: { email: true, username: true },
      standardAttributes: { email: { required: true, mutable: false } },
      customAttributes: {
        team: new cognito.StringAttribute({ mutable: true }),
        cost_center: new cognito.StringAttribute({ mutable: true }),
      },
      passwordPolicy: {
        minLength: 12,
        requireLowercase: true,
        requireUppercase: true,
        requireDigits: true,
        requireSymbols: true,
        tempPasswordValidity: cdk.Duration.days(1),
      },
      accountRecovery: cognito.AccountRecovery.EMAIL_ONLY,
      lambdaTriggers: { preTokenGeneration: preToken },
      removalPolicy: cdk.RemovalPolicy.DESTROY,
    });

    // H1: the app client may NOT write the cost-attribution attributes (only an admin can).
    const client = pool.addClient("DemoClient", {
      userPoolClientName: NAMES.userPoolClient,
      generateSecret: false,
      authFlows: { userPassword: true, userSrp: true },
      accessTokenValidity: cdk.Duration.hours(1),
      idTokenValidity: cdk.Duration.hours(1),
      refreshTokenValidity: cdk.Duration.days(1),
      preventUserExistenceErrors: true,
      enableTokenRevocation: true,
      disableOAuth: true,
      readAttributes: new cognito.ClientAttributes()
        .withStandardAttributes({ email: true, emailVerified: true })
        .withCustomAttributes("team", "cost_center"),
      writeAttributes: new cognito.ClientAttributes(),
    });

    const issuerUrl = `https://cognito-idp.${this.region}.amazonaws.com/${pool.userPoolId}`;
    const oidc = new iam.OpenIdConnectProvider(this, "CognitoOidc", {
      url: issuerUrl,
      clientIds: [client.userPoolClientId],
    });

    const audConditionKey = `cognito-idp.${this.region}.amazonaws.com/${pool.userPoolId}:aud`;
    const audCondition = new cdk.CfnJson(this, "AudCondition", {
      value: { [audConditionKey]: client.userPoolClientId },
    });

    // One federated role PER AGENT, scoped to the model(s) that agent uses via their SYSTEM
    // (cross-region) inference profiles -- no application inference profiles. A user
    // AssumeRoleWithWebIdentity's into the role for the agent they call, with
    // RoleSessionName=email -> per-user AND per-agent in CUR line_item_iam_principal. An agent
    // may span MULTIPLE models (e.g. sre is a supervisor + sub-agents); cost still rolls up to
    // the one role principal, and requestMetadata.model splits it per model.
    const makeFederatedRole = (
      idSuffix: string,
      roleName: string,
      // profile = system inference profile; omit it for a model invoked in-region on demand.
      models: { profile?: string; fm: string }[],
    ): iam.Role => {
      const role = new iam.Role(this, `Federated-${idSuffix}`, {
        roleName,
        description: `Federated role assumed by Cognito users to invoke the ${idSuffix} agent`,
        assumedBy: new iam.FederatedPrincipal(
          oidc.openIdConnectProviderArn,
          {
            StringEquals: audCondition,
            StringLike: { "sts:RoleSessionName": `*@${PROJECT}.demo` },
          },
          "sts:AssumeRoleWithWebIdentity",
        ),
        maxSessionDuration: cdk.Duration.hours(1),
      });
      role.assumeRolePolicy?.addStatements(
        new iam.PolicyStatement({
          effect: iam.Effect.ALLOW,
          principals: [new iam.OpenIdConnectPrincipal(oidc)],
          actions: ["sts:TagSession"],
          conditions: { StringEquals: audCondition },
        }),
      );
      // Scope to just this agent's model(s): each system inference profile + the FM through it,
      // or (no profile) the in-region foundation model directly.
      models.forEach(({ profile, fm }, i) => {
        if (!profile) {
          role.addToPolicy(
            new iam.PolicyStatement({
              sid: `InvokeInRegionFm${i}`,
              actions: ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
              resources: [`arn:aws:bedrock:${this.region}::foundation-model/${fm}`],
            }),
          );
          return;
        }
        const profileArn = `arn:aws:bedrock:${this.region}:${this.account}:inference-profile/${profile}`;
        const fmArns = US_FM_REGIONS.map((r) => `arn:aws:bedrock:${r}::foundation-model/${fm}`);
        role.addToPolicy(
          new iam.PolicyStatement({
            sid: `InvokeSystemProfile${i}`,
            actions: ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
            resources: [profileArn],
          }),
        );
        role.addToPolicy(
          new iam.PolicyStatement({
            sid: `InvokeFmThroughProfileOnly${i}`,
            actions: ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
            resources: fmArns,
            conditions: { ArnLike: { "bedrock:InferenceProfileArn": profileArn } },
          }),
        );
      });
      return role;
    };

    const qaRole = makeFederatedRole("qa", NAMES.qaFederatedRole, [
      { profile: SRC_CLAUDE_SONNET5, fm: FM_CLAUDE_SONNET5 },
    ]);
    // sre is a supervisor (Sonnet) + sub-agents (Nova 2 Lite, Kimi K2.5 in-region) -> 3 models, one role.
    const sreRole = makeFederatedRole("sre", NAMES.sreFederatedRole, [
      { profile: SRC_CLAUDE_SONNET5, fm: FM_CLAUDE_SONNET5 },
      { profile: SRC_NOVA2_LITE, fm: FM_NOVA2_LITE },
      { fm: FM_KIMI_K2_5 },
    ]);

    // ---- Demo users ----
    // CloudFormation can create a Cognito user but cannot give it a permanent password, so one
    // SDK call (AdminSetUserPassword) finishes each user. Hardcoded password: demo only.
    const pwLogs = new logs.LogGroup(this, "SetPasswordLogs", {
      retention: logs.RetentionDays.ONE_MONTH,
      removalPolicy: cdk.RemovalPolicy.DESTROY,
    });
    DEMO_USERS.forEach((u) => {
      const user = new cognito.CfnUserPoolUser(this, `User-${u.username}`, {
        userPoolId: pool.userPoolId,
        username: u.username,
        messageAction: "SUPPRESS", // no invite email
        userAttributes: [
          { name: "email", value: u.email },
          { name: "email_verified", value: "true" },
          { name: "custom:team", value: u.team },
          { name: "custom:cost_center", value: u.costCenter },
        ],
      });
      const setPassword: cr.AwsSdkCall = {
        service: "CognitoIdentityServiceProvider",
        action: "adminSetUserPassword",
        parameters: { UserPoolId: pool.userPoolId, Username: u.username, Password: DEMO_PASSWORD, Permanent: true },
        physicalResourceId: cr.PhysicalResourceId.of(`${u.username}-password`),
      };
      const pw = new cr.AwsCustomResource(this, `Password-${u.username}`, {
        onCreate: setPassword,
        onUpdate: setPassword,
        policy: cr.AwsCustomResourcePolicy.fromSdkCalls({ resources: [pool.userPoolArn] }),
        installLatestAwsSdk: false,
        logGroup: pwLogs,
      });
      pw.node.addDependency(user);
    });

    new cdk.CfnOutput(this, "Region", { value: this.region });
    new cdk.CfnOutput(this, "DemoUsersJson", {
      value: JSON.stringify(
        Object.fromEntries(
          DEMO_USERS.map((u) => [u.username, { email: u.email, team: u.team, cost_center: u.costCenter }]),
        ),
      ),
    });
    new cdk.CfnOutput(this, "UserPoolId", { value: pool.userPoolId });
    new cdk.CfnOutput(this, "ClientId", { value: client.userPoolClientId });
    new cdk.CfnOutput(this, "QaFederatedRoleArn", { value: qaRole.roleArn });
    new cdk.CfnOutput(this, "SreFederatedRoleArn", { value: sreRole.roleArn });
    new cdk.CfnOutput(this, "OidcProviderArn", { value: oidc.openIdConnectProviderArn });
    new cdk.CfnOutput(this, "IssuerUrl", { value: issuerUrl });
    new cdk.CfnOutput(this, "DemoPassword", { value: DEMO_PASSWORD });

    this.userPoolId = pool.userPoolId;
    this.userPoolClientId = client.userPoolClientId;
    this.discoveryUrl = `${issuerUrl}/.well-known/openid-configuration`;
    this.qaFederatedRoleArn = qaRole.roleArn;
    this.sreFederatedRoleArn = sreRole.roleArn;
  }
}

import * as cdk from "aws-cdk-lib";
import * as path from "path";
import { Construct } from "constructs";
import * as eks from "aws-cdk-lib/aws-eks";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as ecrAssets from "aws-cdk-lib/aws-ecr-assets";
import * as iam from "aws-cdk-lib/aws-iam";
import * as logs from "aws-cdk-lib/aws-logs";
import { KubectlV36Layer } from "@aws-cdk/lambda-layer-kubectl-v36";
import { EKS_ADMIN_ROLE_NAME, NAMES, PROJECT_ID_ENV, projectTags } from "../config";
import { bedrockProject } from "./3_bedrock-project";

export type EksQaStackProps = cdk.StackProps;

/**
 * product_qa_agent on EKS Fargate with IN-POD Cognito JWT validation.
 *
 * - Fargate-only EKS cluster (no EC2 nodes), no load balancer.
 * - The agent image (FastAPI server) is built and pushed by a DockerImageAsset.
 * - A one-replica Deployment runs the pod under an IRSA ServiceAccount behind a ClusterIP
 *   Service. Nothing is exposed outside the cluster: clients reach it through
 *   `kubectl port-forward svc/product-qa 8080:80` (binds 127.0.0.1 on the caller's machine).
 * - The pod resolves DNS through the VPC resolver (dnsPolicy: Default) -- it only calls
 *   public AWS endpoints -- so CoreDNS is scaled to 0 and the cluster runs a single pod.
 *   The pod validates the Cognito ID token against JWKS,
 *   does AssumeRoleWithWebIdentity into the QA federated role for per-user/per-agent
 *   credentials, and calls Bedrock on the system inference profile with requestMetadata.
 *
 * The pod needs no Bedrock IAM permissions: AssumeRoleWithWebIdentity is authorized by
 * the token, and Bedrock is then called with the resulting per-user credentials. The pod
 * takes no app config via env: server.py hardcodes the region/names and resolves the user
 * pool id, app client id, and QA federated role ARN at runtime (cognito-idp List* + STS),
 * so the IRSA role grants those read-only lookups. The one deploy-generated value it gets via
 * env is its Bedrock project id: every call runs inside product_qa's own project (created here).
 */
export class EksQaStack extends cdk.Stack {
  constructor(scope: Construct, id: string, props: EksQaStackProps) {
    super(scope, id, props);

    const project = bedrockProject(this, NAMES.productQaProject, projectTags("productQa", "product_qa_agent"));
    // Imported by its static name (no cross-stack reference back into the identity stack).
    project.grantInvoke(iam.Role.fromRoleName(this, "QaFederatedRole", NAMES.qaFederatedRole));

    const vpc = new ec2.Vpc(this, "Vpc", { maxAzs: 2, natGateways: 1 });

    // Fargate-only cluster, no load balancer (clients use kubectl port-forward).
    const cluster = new eks.FargateCluster(this, "Cluster", {
      clusterName: NAMES.eksCluster,
      version: eks.KubernetesVersion.V1_36,
      kubectlLayer: new KubectlV36Layer(this, "KubectlLayer"),
      vpc,
    });

    // Console + kubectl access: the cluster authenticates via the aws-auth ConfigMap, which
    // by default only maps CDK's own creation/kubectl roles. Map the role you sign in with.
    cluster.awsAuth.addRoleMapping(iam.Role.fromRoleName(this, "EksAdminRole", EKS_ADMIN_ROLE_NAME), {
      username: EKS_ADMIN_ROLE_NAME,
      groups: ["system:masters"],
    });

    // Fargate pod logs -> CloudWatch. Fargate's built-in Fluent Bit reads the aws-logging
    // ConfigMap in the aws-observability namespace; it applies only to pods started after it
    // exists, so the workload manifest depends on it (and its pod template annotation below
    // forces a rollout when this is first added).
    const podLogs = new logs.LogGroup(this, "PodLogs", {
      logGroupName: NAMES.eksPodLogGroup,
      retention: logs.RetentionDays.ONE_MONTH,
      removalPolicy: cdk.RemovalPolicy.DESTROY,
    });
    const podExecRole = cluster.defaultProfile.podExecutionRole;
    podLogs.grantWrite(podExecRole);
    podExecRole.addToPrincipalPolicy(new iam.PolicyStatement({
      sid: "FluentBitDescribeStreams",
      actions: ["logs:DescribeLogStreams"],
      resources: [podLogs.logGroupArn],
    }));
    const podLogging = cluster.addManifest(
      "FargateLogging",
      {
        apiVersion: "v1",
        kind: "Namespace",
        metadata: { name: "aws-observability", labels: { "aws-observability": "enabled" } },
      },
      {
        apiVersion: "v1",
        kind: "ConfigMap",
        metadata: { name: "aws-logging", namespace: "aws-observability" },
        data: {
          flb_log_cw: "false", // don't ship Fluent Bit's own process logs
          "filters.conf": [
            "[FILTER]",
            "    Name             kubernetes",
            "    Match            kube.*",
            "    Merge_Log        On",
            "    Keep_Log         Off",
            "    Buffer_Size      0",
            "    Kube_Meta_Cache_TTL 300s",
          ].join("\n"),
          "output.conf": [
            "[OUTPUT]",
            "    Name              cloudwatch_logs",
            "    Match             kube.*",
            `    region            ${this.region}`,
            `    log_group_name    ${NAMES.eksPodLogGroup}`,
            "    log_stream_prefix fargate-",
            "    auto_create_group false",
          ].join("\n"),
        },
      },
    );
    podLogging.node.addDependency(podLogs);

    // Nothing needs in-cluster DNS (the agent uses dnsPolicy: Default), so run no CoreDNS
    // pods. Restored to 2 replicas if this stack is destroyed.
    new eks.KubernetesPatch(this, "CoreDnsScaleToZero", {
      cluster,
      resourceName: "deployment/coredns",
      resourceNamespace: "kube-system",
      applyPatch: { spec: { replicas: 0 } },
      restorePatch: { spec: { replicas: 2 } },
    });


    // Build + push the agent image (linux/amd64 for Fargate).
    const image = new ecrAssets.DockerImageAsset(this, "QaImage", {
      directory: path.join(__dirname, "..", "..", "agents", "product_qa_agent", "eks"),
      platform: ecrAssets.Platform.LINUX_AMD64,
    });

    // IRSA service account = the pod's base AWS identity (no Bedrock perms needed).
    const sa = cluster.addServiceAccount("QaServiceAccount", {
      name: "product-qa",
      namespace: "default",
    });
    // Read-only lookups so the pod can resolve its config at runtime instead of via env:
    // the Cognito pool/client by name. (sts:GetCallerIdentity needs no explicit permission;
    // AssumeRoleWithWebIdentity is authorized by the federated role's trust policy.)
    sa.addToPrincipalPolicy(new iam.PolicyStatement({
      sid: "CognitoDiscovery",
      actions: ["cognito-idp:ListUserPools", "cognito-idp:ListUserPoolClients"],
      resources: ["*"],
    }));

    const labels = { app: "product-qa" };
    // Region + the deploy-generated project id; all other app config is resolved at runtime.
    const containerEnv = [
      { name: "AWS_REGION", value: this.region },
      { name: PROJECT_ID_ENV, value: project.projectId },
    ];

    const deployment = {
      apiVersion: "apps/v1",
      kind: "Deployment",
      metadata: { name: "product-qa", namespace: "default" },
      spec: {
        replicas: 1,
        selector: { matchLabels: labels },
        template: {
          // Changing this annotation rolls the pods (e.g. to pick up the logging ConfigMap).
          metadata: { labels, annotations: { "aim3311/log-config": "fargate-cloudwatch-v1" } },
          spec: {
            serviceAccountName: sa.serviceAccountName,
            // VPC resolver directly (no CoreDNS): the pod only resolves public AWS endpoints.
            dnsPolicy: "Default",
            containers: [
              {
                name: "agent",
                image: image.imageUri,
                ports: [{ containerPort: 8080 }],
                env: containerEnv,
                readinessProbe: { httpGet: { path: "/healthz", port: 8080 }, initialDelaySeconds: 10, periodSeconds: 10 },
                livenessProbe: { httpGet: { path: "/healthz", port: 8080 }, initialDelaySeconds: 20, periodSeconds: 20 },
                resources: { requests: { cpu: "500m", memory: "1Gi" }, limits: { cpu: "1", memory: "2Gi" } },
              },
            ],
          },
        },
      },
    };

    const service = {
      apiVersion: "v1",
      kind: "Service",
      metadata: { name: "product-qa", namespace: "default" },
      spec: {
        selector: labels,
        ports: [{ port: 80, targetPort: 8080, protocol: "TCP" }],
        type: "ClusterIP",
      },
    };

    const manifest = cluster.addManifest("QaWorkload", deployment, service);
    manifest.node.addDependency(sa);
    manifest.node.addDependency(podLogging);

    new cdk.CfnOutput(this, "ClusterName", { value: cluster.clusterName });
    new cdk.CfnOutput(this, "PodLogGroup", { value: podLogs.logGroupName });
    new cdk.CfnOutput(this, "ProductQaProjectId", { value: project.projectId });
    new cdk.CfnOutput(this, "ProductQaProjectArn", { value: project.projectArn });
    new cdk.CfnOutput(this, "PortForwardCommand", {
      value: `kubectl --context ${NAMES.eksCluster} port-forward svc/product-qa 8080:80`,
    });
  }
}

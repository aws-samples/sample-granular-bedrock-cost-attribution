import * as cdk from "aws-cdk-lib";
import { Construct } from "constructs";
import * as cloudwatch from "aws-cdk-lib/aws-cloudwatch";
import { NAMES, PROJECT } from "../config";

export interface MonitoringStackProps extends cdk.StackProps {
  readonly logGroupName: string;
}

/**
 * CloudWatch cost-attribution dashboard (replaces scripts/create_dashboard.py).
 *
 * All widgets are Logs Insights queries grouped by `requestMetadata` dimensions
 * (agent / model / team), so attribution is independent of any inference profile.
 */
export class MonitoringStack extends cdk.Stack {
  constructor(scope: Construct, id: string, props: MonitoringStackProps) {
    super(scope, id, props);

    const region = this.region;
    const RANGE = { start: "-PT3H", end: "P0D" };

    // Logs Insights queries grouped by agent. `bin(5m)` makes it a time-series chart;
    // requestMetadata.agent becomes one line per agent (agent="none" = non-agent apps).
    const src = `SOURCE '${props.logGroupName}'\n| filter requestMetadata.project = '${PROJECT}'\n`;
    const tokensByAgent =
      src +
      "| stats sum(input.inputTokenCount + output.outputTokenCount) as tokens " +
      "by bin(5m), requestMetadata.agent as agent";
    const invocationsByAgent =
      src + "| stats count(*) as requests by bin(5m), requestMetadata.agent as agent";

    // Per-dimension Logs Insights builders. `bin(5m)` -> time series, one line per value of
    // <field>. All dimensions come from requestMetadata (model / team), NOT the inference profile.
    const tokensBy = (field: string) =>
      src +
      "| stats sum(input.inputTokenCount) as input_tokens, sum(output.outputTokenCount) as output_tokens " +
      `by bin(5m), ${field}`;
    const countBy = (field: string) => src + `| stats count(*) as requests by bin(5m), ${field}`;

    const chart = (x: number, y: number, title: string, query: string) => ({
      type: "log", x, y, width: 12, height: 7,
      properties: { title, region, view: "timeSeries", stacked: false, query, ...RANGE },
    });

    const body = {
      widgets: [
        // Row 1 — per agent
        chart(0, 0, "Tokens per agent", tokensByAgent),
        chart(12, 0, "Invocations per agent", invocationsByAgent),
        // Row 2 — per model (requestMetadata.model, not the inference profile)
        chart(0, 7, "In / out tokens per model", tokensBy("requestMetadata.model as model")),
        chart(12, 7, "Invocations per model", countBy("requestMetadata.model as model")),
        // Row 3 — per team
        chart(0, 14, "In / out tokens per team", tokensBy("requestMetadata.team as team")),
        chart(12, 14, "Invocations per team", countBy("requestMetadata.team as team")),
        // Detail table
        {
          type: "log", x: 0, y: 21, width: 24, height: 7,
          properties: {
            title: "Tokens by federated user x agent x model (invocation logs)",
            region, view: "table",
            query:
              src +
              "| fields requestMetadata.user as user, requestMetadata.agent as agent, " +
              "requestMetadata.app as app, modelId, identity.arn as iam_principal, " +
              "input.inputTokenCount as in_tok, output.outputTokenCount as out_tok\n" +
              "| stats sum(in_tok) as input_tokens, sum(out_tok) as output_tokens, count(*) as requests " +
              "by user, agent, modelId\n" +
              "| sort requests desc",
            ...RANGE,
          },
        },
      ],
    };

    new cloudwatch.CfnDashboard(this, "Dashboard", {
      dashboardName: NAMES.dashboard,
      dashboardBody: this.toJsonString(body),
    });

    new cdk.CfnOutput(this, "DashboardName", { value: NAMES.dashboard });
    new cdk.CfnOutput(this, "DashboardUrl", {
      value: `https://${region}.console.aws.amazon.com/cloudwatch/home?region=${region}#dashboards/dashboard/${NAMES.dashboard}`,
    });
  }
}

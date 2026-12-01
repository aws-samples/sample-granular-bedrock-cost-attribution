import * as cdk from "aws-cdk-lib";
import { Construct } from "constructs";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as iam from "aws-cdk-lib/aws-iam";
import * as glue from "aws-cdk-lib/aws-glue";
import * as athena from "aws-cdk-lib/aws-athena";
import * as bcm from "aws-cdk-lib/aws-bcmdataexports";
import * as cr from "aws-cdk-lib/custom-resources";
import { ACCOUNT, ACTIVATE_COST_ALLOCATION_TAGS, BILLING_REGION, NAMES, TAG_KEYS } from "../config";

/**
 * Billing plane: CUR 2.0 Data Export (ATHENA output type) -> S3 (parquet) ->
 * partition-projected Glue table -> Athena, plus cost-allocation tag activation.
 * Replaces scripts/setup_cur_athena.py and scripts/activate_cost_tags.py.
 */
export class BillingStack extends cdk.Stack {
  public readonly curBucketName: string;
  public readonly glueDatabaseName = NAMES.glueDatabase;
  public readonly athenaWorkgroupName = NAMES.athenaWorkgroup;

  constructor(scope: Construct, id: string, props?: cdk.StackProps) {
    super(scope, id, props);

    const exportName = NAMES.curExport;
    const curPrefix = "cur2";

    // ---- S3 destination for the CUR export + Athena results ----
    const bucket = new s3.Bucket(this, "CurBucket", {
      bucketName: `${NAMES.curExport}-${this.account}`,
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      encryption: s3.BucketEncryption.S3_MANAGED,
      enforceSSL: true,
      removalPolicy: cdk.RemovalPolicy.DESTROY, // demo
      autoDeleteObjects: true,
    });
    this.curBucketName = bucket.bucketName;

    // Bucket policy required by BCM Data Exports to write the CUR.
    const exportArnLike = `arn:aws:bcm-data-exports:${BILLING_REGION}:${this.account}:export/*`;
    for (const service of ["billingreports.amazonaws.com", "bcm-data-exports.amazonaws.com"]) {
      bucket.addToResourcePolicy(
        new iam.PolicyStatement({
          sid: `AllowCurWrite-${service.split(".")[0]}`,
          principals: [new iam.ServicePrincipal(service)],
          actions: ["s3:PutObject", "s3:GetBucketPolicy"],
          resources: [bucket.bucketArn, bucket.arnForObjects("*")],
          conditions: {
            StringEquals: { "aws:SourceAccount": this.account },
            StringLike: { "aws:SourceArn": exportArnLike },
          },
        }),
      );
    }

    // ---- CUR 2.0 Data Export ----
    // Wide column set (near-complete CUR schema) for analysis-time flexibility. CUR 2.0
    // collapses product/discount/resource_tags/cost_category into nested MAP columns, so
    // we select each map whole (not the legacy flat `product_*`/`discount_*` names, which
    // do not exist as top-level columns). Extract attributes at query time, e.g.
    // product['region_code'] or element_at(resource_tags, 'user_project').
    //
    // Deliberately omitted:
    //   * split_line_item_* -- require INCLUDE_SPLIT_COST_ALLOCATION_DATA=TRUE (kept FALSE;
    //     irrelevant to Bedrock token costs).
    //   * billing_period    -- delivered as the partition key, not a selectable column.
    // Validate against the table dictionary if a column is rejected:
    // https://docs.aws.amazon.com/cur/latest/userguide/de-table-dictionary.html
    const queryStatement = [
      "SELECT",
      "  bill_bill_type,",
      "  bill_billing_entity,",
      "  bill_billing_period_end_date,",
      "  bill_billing_period_start_date,",
      "  bill_invoice_id,",
      "  bill_invoicing_entity,",
      "  bill_payer_account_id,",
      "  bill_payer_account_name,",
      "  identity_line_item_id,",
      "  identity_time_interval,",
      "  line_item_availability_zone,",
      "  line_item_blended_cost,",
      "  line_item_blended_rate,",
      "  line_item_currency_code,",
      "  line_item_iam_principal,",
      "  line_item_legal_entity,",
      "  line_item_line_item_description,",
      "  line_item_line_item_type,",
      "  line_item_net_unblended_cost,",
      "  line_item_net_unblended_rate,",
      "  line_item_normalization_factor,",
      "  line_item_normalized_usage_amount,",
      "  line_item_operation,",
      "  line_item_product_code,",
      "  line_item_resource_id,",
      "  line_item_tax_type,",
      "  line_item_unblended_cost,",
      "  line_item_unblended_rate,",
      "  line_item_usage_account_id,",
      "  line_item_usage_account_name,",
      "  line_item_usage_amount,",
      "  line_item_usage_end_date,",
      "  line_item_usage_start_date,",
      "  line_item_usage_type,",
      "  line_item_user_identifier,",
      "  pricing_currency,",
      "  pricing_lease_contract_length,",
      "  pricing_offering_class,",
      "  pricing_public_on_demand_cost,",
      "  pricing_public_on_demand_rate,",
      "  pricing_purchase_option,",
      "  pricing_rate_code,",
      "  pricing_rate_id,",
      "  pricing_term,",
      "  pricing_unit,",
      "  reservation_amortized_upfront_cost_for_usage,",
      "  reservation_amortized_upfront_fee_for_billing_period,",
      "  reservation_availability_zone,",
      "  reservation_effective_cost,",
      "  reservation_end_time,",
      "  reservation_modification_status,",
      "  reservation_net_amortized_upfront_cost_for_usage,",
      "  reservation_net_amortized_upfront_fee_for_billing_period,",
      "  reservation_net_effective_cost,",
      "  reservation_net_recurring_fee_for_usage,",
      "  reservation_net_unused_amortized_upfront_fee_for_billing_period,",
      "  reservation_net_unused_recurring_fee,",
      "  reservation_net_upfront_value,",
      "  reservation_normalized_units_per_reservation,",
      "  reservation_number_of_reservations,",
      "  reservation_recurring_fee_for_usage,",
      "  reservation_reservation_a_r_n,",
      "  reservation_start_time,",
      "  reservation_subscription_id,",
      "  reservation_total_reserved_normalized_units,",
      "  reservation_total_reserved_units,",
      "  reservation_units_per_reservation,",
      "  reservation_unused_amortized_upfront_fee_for_billing_period,",
      "  reservation_unused_normalized_unit_quantity,",
      "  reservation_unused_quantity,",
      "  reservation_unused_recurring_fee,",
      "  reservation_upfront_value,",
      "  savings_plan_amortized_upfront_commitment_for_billing_period,",
      "  savings_plan_end_time,",
      "  savings_plan_instance_type_family,",
      "  savings_plan_net_amortized_upfront_commitment_for_billing_period,",
      "  savings_plan_net_recurring_commitment_for_billing_period,",
      "  savings_plan_net_savings_plan_effective_cost,",
      "  savings_plan_offering_type,",
      "  savings_plan_payment_option,",
      "  savings_plan_purchase_term,",
      "  savings_plan_recurring_commitment_for_billing_period,",
      "  savings_plan_region,",
      "  savings_plan_savings_plan_a_r_n,",
      "  savings_plan_savings_plan_effective_cost,",
      "  savings_plan_savings_plan_rate,",
      "  savings_plan_start_time,",
      "  savings_plan_total_commitment_to_date,",
      "  savings_plan_used_commitment,",
      "  cost_category,",
      "  discount,",
      "  product,",
      "  resource_tags",
      "FROM COST_AND_USAGE_REPORT",
    ].join("\n");

    const curExport = new bcm.CfnExport(this, "CurExport", {
      export: {
        name: exportName,
        description: "AIM3311 CUR 2.0 export for granular Bedrock cost attribution",
        dataQuery: {
          queryStatement,
          tableConfigurations: {
            COST_AND_USAGE_REPORT: {
              TIME_GRANULARITY: "HOURLY",
              INCLUDE_RESOURCES: "TRUE",
              INCLUDE_SPLIT_COST_ALLOCATION_DATA: "FALSE",
              INCLUDE_MANUAL_DISCOUNT_COMPATIBILITY: "FALSE",
              // Required for the line_item_iam_principal column (per-user Bedrock cost
              // attribution). Without this the column is absent from the queried table and
              // BCMDataExports rejects the query statement at create time.
              INCLUDE_IAM_PRINCIPAL_DATA: "TRUE",
            },
          },
        },
        destinationConfigurations: {
          s3Destination: {
            s3Bucket: bucket.bucketName,
            s3Prefix: curPrefix,
            s3Region: BILLING_REGION,
            s3OutputConfigurations: {
              // ATHENA output type: Athena-optimized layout + schema management.
              // Requires PARQUET/PARQUET/OVERWRITE_REPORT. Data lands partitioned at
              // .../data/BILLING_PERIOD=YYYY-MM/; a Glue table (below) with partition
              // projection reads it directly -- no crawler needed.
              outputType: "ATHENA",
              format: "PARQUET",
              compression: "PARQUET",
              overwrite: "OVERWRITE_REPORT",
            },
          },
        },
        refreshCadence: { frequency: "SYNCHRONOUS" },
      },
    });
    curExport.node.addDependency(bucket.policy!);

    // ---- Glue: database + partition-projected table over the export's data prefix ----
    const db = new glue.CfnDatabase(this, "GlueDb", {
      catalogId: this.account,
      databaseInput: { name: this.glueDatabaseName },
    });

    const dataPath = `s3://${bucket.bucketName}/${curPrefix}/${exportName}/data/`;
    // Table name kept as "data" so analysis/config.py's default ATHENA_TABLE resolves it.
    const curTableName = "data";

    // Column schema mirrors the queryStatement above. Types follow AWS's canonical CUR
    // Athena DDL: *_cost/*_amount/*_fee/*_value/*_commitment/effective_cost -> double,
    // bill/line_item usage dates -> timestamp, the four nested columns -> map, everything
    // else (ids, codes, rates, ARNs, unit counts, reservation/SP times) -> string.
    // NOTE: the long-tail reservation_*/savings_plan_* types are best-effort; reconcile
    // against the delivered create-table.sql at
    //   .../metadata/BILLING_PERIOD=YYYY-MM/<export-name>-create-table.sql
    // if an ad-hoc query on one of those columns raises a type error.
    const curColumns: { name: string; type: string }[] = [
      { name: "bill_bill_type", type: "string" },
      { name: "bill_billing_entity", type: "string" },
      { name: "bill_billing_period_end_date", type: "timestamp" },
      { name: "bill_billing_period_start_date", type: "timestamp" },
      { name: "bill_invoice_id", type: "string" },
      { name: "bill_invoicing_entity", type: "string" },
      { name: "bill_payer_account_id", type: "string" },
      { name: "bill_payer_account_name", type: "string" },
      { name: "identity_line_item_id", type: "string" },
      { name: "identity_time_interval", type: "string" },
      { name: "line_item_availability_zone", type: "string" },
      { name: "line_item_blended_cost", type: "double" },
      { name: "line_item_blended_rate", type: "string" },
      { name: "line_item_currency_code", type: "string" },
      { name: "line_item_iam_principal", type: "string" },
      { name: "line_item_legal_entity", type: "string" },
      { name: "line_item_line_item_description", type: "string" },
      { name: "line_item_line_item_type", type: "string" },
      { name: "line_item_net_unblended_cost", type: "double" },
      { name: "line_item_net_unblended_rate", type: "string" },
      { name: "line_item_normalization_factor", type: "double" },
      { name: "line_item_normalized_usage_amount", type: "double" },
      { name: "line_item_operation", type: "string" },
      { name: "line_item_product_code", type: "string" },
      { name: "line_item_resource_id", type: "string" },
      { name: "line_item_tax_type", type: "string" },
      { name: "line_item_unblended_cost", type: "double" },
      { name: "line_item_unblended_rate", type: "string" },
      { name: "line_item_usage_account_id", type: "string" },
      { name: "line_item_usage_account_name", type: "string" },
      { name: "line_item_usage_amount", type: "double" },
      { name: "line_item_usage_end_date", type: "timestamp" },
      { name: "line_item_usage_start_date", type: "timestamp" },
      { name: "line_item_usage_type", type: "string" },
      { name: "line_item_user_identifier", type: "string" },
      { name: "pricing_currency", type: "string" },
      { name: "pricing_lease_contract_length", type: "string" },
      { name: "pricing_offering_class", type: "string" },
      { name: "pricing_public_on_demand_cost", type: "double" },
      { name: "pricing_public_on_demand_rate", type: "string" },
      { name: "pricing_purchase_option", type: "string" },
      { name: "pricing_rate_code", type: "string" },
      { name: "pricing_rate_id", type: "string" },
      { name: "pricing_term", type: "string" },
      { name: "pricing_unit", type: "string" },
      { name: "reservation_amortized_upfront_cost_for_usage", type: "double" },
      { name: "reservation_amortized_upfront_fee_for_billing_period", type: "double" },
      { name: "reservation_availability_zone", type: "string" },
      { name: "reservation_effective_cost", type: "double" },
      { name: "reservation_end_time", type: "string" },
      { name: "reservation_modification_status", type: "string" },
      { name: "reservation_net_amortized_upfront_cost_for_usage", type: "double" },
      { name: "reservation_net_amortized_upfront_fee_for_billing_period", type: "double" },
      { name: "reservation_net_effective_cost", type: "double" },
      { name: "reservation_net_recurring_fee_for_usage", type: "double" },
      { name: "reservation_net_unused_amortized_upfront_fee_for_billing_period", type: "double" },
      { name: "reservation_net_unused_recurring_fee", type: "double" },
      { name: "reservation_net_upfront_value", type: "double" },
      { name: "reservation_normalized_units_per_reservation", type: "string" },
      { name: "reservation_number_of_reservations", type: "string" },
      { name: "reservation_recurring_fee_for_usage", type: "double" },
      { name: "reservation_reservation_a_r_n", type: "string" },
      { name: "reservation_start_time", type: "string" },
      { name: "reservation_subscription_id", type: "string" },
      { name: "reservation_total_reserved_normalized_units", type: "string" },
      { name: "reservation_total_reserved_units", type: "string" },
      { name: "reservation_units_per_reservation", type: "string" },
      { name: "reservation_unused_amortized_upfront_fee_for_billing_period", type: "double" },
      { name: "reservation_unused_normalized_unit_quantity", type: "string" },
      { name: "reservation_unused_quantity", type: "string" },
      { name: "reservation_unused_recurring_fee", type: "double" },
      { name: "reservation_upfront_value", type: "double" },
      { name: "savings_plan_amortized_upfront_commitment_for_billing_period", type: "double" },
      { name: "savings_plan_end_time", type: "string" },
      { name: "savings_plan_instance_type_family", type: "string" },
      { name: "savings_plan_net_amortized_upfront_commitment_for_billing_period", type: "double" },
      { name: "savings_plan_net_recurring_commitment_for_billing_period", type: "double" },
      { name: "savings_plan_net_savings_plan_effective_cost", type: "double" },
      { name: "savings_plan_offering_type", type: "string" },
      { name: "savings_plan_payment_option", type: "string" },
      { name: "savings_plan_purchase_term", type: "string" },
      { name: "savings_plan_recurring_commitment_for_billing_period", type: "double" },
      { name: "savings_plan_region", type: "string" },
      { name: "savings_plan_savings_plan_a_r_n", type: "string" },
      { name: "savings_plan_savings_plan_effective_cost", type: "double" },
      { name: "savings_plan_savings_plan_rate", type: "double" },
      { name: "savings_plan_start_time", type: "string" },
      { name: "savings_plan_total_commitment_to_date", type: "double" },
      { name: "savings_plan_used_commitment", type: "double" },
      { name: "cost_category", type: "map<string,string>" },
      { name: "discount", type: "map<string,double>" },
      { name: "product", type: "map<string,string>" },
      { name: "resource_tags", type: "map<string,string>" },
    ];

    // Partition projection resolves BILLING_PERIOD=YYYY-MM dynamically at query time, so
    // new monthly partitions are queryable the moment they land -- no crawler, no ALTER
    // TABLE ADD PARTITION. seg_c's `WHERE billing_period = 'YYYY-MM'` matches this key.
    const curTable = new glue.CfnTable(this, "CurTable", {
      catalogId: this.account,
      databaseName: this.glueDatabaseName,
      tableInput: {
        name: curTableName,
        tableType: "EXTERNAL_TABLE",
        partitionKeys: [{ name: "billing_period", type: "string" }],
        parameters: {
          EXTERNAL: "TRUE",
          classification: "parquet",
          "projection.enabled": "true",
          "projection.billing_period.type": "date",
          "projection.billing_period.format": "yyyy-MM",
          "projection.billing_period.range": "2024-01,NOW",
          "projection.billing_period.interval": "1",
          "projection.billing_period.interval.unit": "MONTHS",
          "storage.location.template": `${dataPath}BILLING_PERIOD=` + "${billing_period}/",
        },
        storageDescriptor: {
          columns: curColumns,
          location: dataPath,
          inputFormat: "org.apache.hadoop.hive.ql.io.parquet.MapredParquetInputFormat",
          outputFormat: "org.apache.hadoop.hive.ql.io.parquet.MapredParquetOutputFormat",
          serdeInfo: {
            serializationLibrary: "org.apache.hadoop.hive.ql.io.parquet.serde.ParquetHiveSerDe",
          },
        },
      },
    });
    curTable.node.addDependency(db);

    // ---- Athena workgroup (results back into the same bucket) ----
    const workgroup = new athena.CfnWorkGroup(this, "CurWorkgroup", {
      name: this.athenaWorkgroupName,
      state: "ENABLED",
      recursiveDeleteOption: true,
      workGroupConfiguration: {
        enforceWorkGroupConfiguration: true,
        resultConfiguration: { outputLocation: `s3://${bucket.bucketName}/athena-results/` },
      },
    });

    // ---- Cost-allocation tag activation (CE is global via us-east-1) ----
    // Only runs from a management/payer account: ce:UpdateCostAllocationTagsStatus is
    // denied in linked member accounts. When off, activate TAG_KEYS once in the payer
    // account (Billing > Cost Allocation Tags). Toggle via ACTIVATE_COST_ALLOCATION_TAGS in config.ts.
    if (ACTIVATE_COST_ALLOCATION_TAGS) {
      new cr.AwsCustomResource(this, "ActivateCostTags", {
        onUpdate: {
          service: "cost-explorer",
          action: "UpdateCostAllocationTagsStatus",
          parameters: {
            CostAllocationTagsStatus: TAG_KEYS.map((tagKey) => ({ TagKey: tagKey, Status: "Active" })),
          },
          physicalResourceId: cr.PhysicalResourceId.of(`${ACCOUNT}-cost-allocation-tags`),
        },
        policy: cr.AwsCustomResourcePolicy.fromStatements([
          new iam.PolicyStatement({ actions: ["ce:UpdateCostAllocationTagsStatus"], resources: ["*"] }),
        ]),
        installLatestAwsSdk: false,
      });
    }

    new cdk.CfnOutput(this, "CurBucketName", { value: bucket.bucketName });
    new cdk.CfnOutput(this, "CurExportName", { value: exportName });
    new cdk.CfnOutput(this, "GlueDatabase", { value: this.glueDatabaseName });
    new cdk.CfnOutput(this, "GlueTable", { value: curTableName });
    new cdk.CfnOutput(this, "AthenaWorkgroup", { value: this.athenaWorkgroupName });
    new cdk.CfnOutput(this, "CurDataPath", { value: dataPath });
  }
}

/*
---------------------------------------------------------------------------------
Title: Amazon Bedrock Costs by Project
Description: Bedrock usage and cost per Amazon Bedrock project, from CUR 2.0.
             A request made inside a project carries the project ARN as its
             line_item_resource_id (arn:aws:bedrock:<region>:<account>:project/<id>).
             Requests in the default project carry the model / inference-profile
             ARN instead and are reported as '(default project)'.
             Look up project names with: aws bedrock list-projects
---------------------------------------------------------------------------------
*/

SELECT
  coalesce(regexp_extract(line_item_resource_id, ':project/([A-Za-z0-9_-]+)', 1),
           '(default project)')                                           AS project_id,
  SUM(CASE WHEN line_item_usage_type LIKE '%input-token%'
             OR line_item_usage_type LIKE '%-text-input%'
           THEN line_item_usage_amount ELSE 0 END)                        AS input_tokens,
  SUM(CASE WHEN line_item_usage_type LIKE '%output-token%'
             OR line_item_usage_type LIKE '%-text-output%'
           THEN line_item_usage_amount ELSE 0 END)                        AS output_tokens,
  ROUND(SUM(line_item_unblended_cost), 4)                                 AS cost_usd,
  ROUND(100 * SUM(line_item_unblended_cost)
            / SUM(SUM(line_item_unblended_cost)) OVER (), 1)              AS pct_of_total
FROM aim3311_cur.data
WHERE line_item_product_code IN ('AmazonBedrock', 'AmazonBedrockService')
  AND line_item_line_item_type = 'Usage'
  AND line_item_usage_start_date >= TIMESTAMP '2026-11-25 00:00:00'
GROUP BY 1
ORDER BY cost_usd DESC;

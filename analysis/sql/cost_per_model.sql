/*
---------------------------------------------------------------------------------
Title: Amazon Bedrock Costs by Model
Description: Bedrock usage and cost per model, from CUR 2.0.
             product['model'] is the model's display name (e.g. "Claude Sonnet 5").
---------------------------------------------------------------------------------
*/

SELECT
  product['model']                                                        AS model_name,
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

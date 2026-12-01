/*
---------------------------------------------------------------------------------
Title: Amazon Bedrock Costs by User
Description: Bedrock usage and cost per end user, from CUR 2.0. The user is the
             session name of the bill principal (line_item_iam_principal):
               arn:aws:sts::<acct>:assumed-role/<role>/<session>
             The federated agent roles use the user's email as the session name.
             Principals without an email (e.g. the summarizer Lambda) are
             reported as '(service: <role>)'.
---------------------------------------------------------------------------------
*/

SELECT
  CASE
    WHEN element_at(split(line_item_iam_principal, '/'), -1) LIKE '%@%'
      THEN element_at(split(line_item_iam_principal, '/'), -1)
    ELSE '(service: ' || element_at(split(line_item_iam_principal, '/'), 2) || ')'
  END                                                                     AS user_email,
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

-- Hourly Bedrock usage and cost per user / project / usage type, from CUR 2.0.
--
-- In CUR 2.0, a request made inside a Bedrock project carries the project ARN as its
-- line_item_resource_id (arn:aws:bedrock:<region>:<account>:project/<id>). Requests in the
-- default project carry the model / inference-profile ARN instead, so project_id is NULL.
-- CUR has no project NAME, so the `projects` CTE maps id -> name. Refresh it from:
--   aws bedrock list-projects   (or boto3 bedrock.list_projects())
-- Archived projects are kept so older usage still resolves to a name.
WITH projects (project_id, project_name, project_status) AS (
  VALUES
    ('proj_eq23syfpza2zl77evncb', 'aim3311-product-qa',   'active'),
    ('proj_ezab2ufev4dqpl4acgpn', 'aim3311-product-qa',   'archived'),
    ('proj_wk6e3e2vkbusd5nb3poh', 'aim3311-product-qa',   'archived'),
    ('proj_o6zwk7rmlzibdswytqtw', 'aim3311-sre',          'active'),
    ('proj_ooqgnrbumfzh57zamlts', 'aim3311-sre',          'archived'),
    ('proj_hjs4gaoq3ckhao6qfqzg', 'aim3311-summarizer',   'active'),
    ('proj_wa2xxcjmo66ivto5dkct', 'aim3311-summarizer',   'archived'),
    ('proj_nxn2lu6czlnqu6ftzs2t', 'aim3311-bedrock-test', 'active')
),
usage AS (
  SELECT
    line_item_usage_start_date                                            AS usage_start,  -- hour bucket (UTC)
    element_at(split(line_item_iam_principal, '/'), -1)                   AS who,          -- per user / session
    line_item_iam_principal,
    line_item_resource_id                                                 AS resource_id,
    regexp_extract(line_item_resource_id, ':project/([A-Za-z0-9_-]+)', 1) AS project_id,   -- NULL = default project
     product['model']  AS model_name, 
    line_item_usage_type                                                  AS usage_type,   -- model + token type
    line_item_usage_amount,
    line_item_unblended_cost
  FROM aim3311_cur.data
  WHERE line_item_product_code IN ('AmazonBedrock', 'AmazonBedrockService')
    AND line_item_line_item_type = 'Usage'
    AND line_item_usage_start_date >= TIMESTAMP '2026-11-25 00:00:00'
)
SELECT
  u.usage_start,
  u.who,
  CASE
    WHEN u.project_id IS NULL THEN '(default project)'
    ELSE coalesce(p.project_name, '(unknown: ' || u.project_id || ')')
  END                                                        AS project_name,
  u.model_name,
  u.usage_type,
  SUM(u.line_item_usage_amount)                              AS tokens,
  ROUND(SUM(u.line_item_unblended_cost), 6)                  AS cost_usd
FROM usage u
LEFT JOIN projects p ON p.project_id = u.project_id
GROUP BY 1, 2, 3, 4,5
ORDER BY usage_start DESC, cost_usd DESC;

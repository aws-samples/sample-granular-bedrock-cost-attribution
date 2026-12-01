# llm-summarizer (UC1)

A Lambda that summarizes a large text blob with **Nova 2 Lite**.

**Cost attribution: IAM principal.** The function runs under the dedicated, cost-allocation-
tagged role `aim3311-summarizer-role` and calls the system profile `us.amazon.nova-2-lite-v1:0`
directly (no application inference profile). All Bedrock usage is attributed to that role in
`line_item_iam_principal`. `requestMetadata` (`app=llm-summarizer`, `project=aim3311`, …) adds
per-request token detail to the model-invocation logs.

- `lambda/handler.py` — Lambda handler (self-contained, boto3 only). Deployed by `infra/lib/5_summarizer-stack.ts`.
- Runs on an hourly EventBridge schedule (no caller/auth); summarizes a built-in sample each run. Force one now: `aws lambda invoke --function-name aim3311-summarizer /dev/stdout`.

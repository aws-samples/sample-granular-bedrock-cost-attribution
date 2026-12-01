"""Demo: run a Bedrock Converse call inside a Bedrock project, with request metadata.

Two attribution hooks on one call:
  * `projectIdentifier` -- the call runs inside the `aim3311-bedrock-test` project, so its
    usage is reported per project (invocation-log `projectArn`, CloudWatch `ProjectId`).
    The project is created on first run and reused after that (projects can't be deleted,
    only archived).
  * `requestMetadata` -- a flat dict of string key/value pairs that Bedrock writes into the
    model-invocation log, so you can filter or group spend by whatever you tag here.
Requires model-invocation logging to be enabled to see either downstream.

    uv run scripts/call_bedrock_model.py

All values are hard-coded for demo purposes.
"""
from __future__ import annotations

import boto3

REGION = "us-west-2"
MODEL_ID = "us.amazon.nova-2-lite-v1:0"

# Arbitrary string->string pairs. These land in the invocation log's
# `requestMetadata` field and are what you group cost/usage by.

def main() -> None:
    session = boto3.Session(region_name=REGION)
    project_id = "proj_nxn2lu6czlnqu6ftzs2t" ## PROJECT_NAME "aim3311-bedrock-test"
    
    response = session.client("bedrock-runtime").converse(
        modelId=MODEL_ID,
        projectIdentifier=project_id,
        messages=[
            {
                "role": "user",
                "content": [{"text": "In one sentence, what is cost attribution?"}],
            }
        ],
        requestMetadata={
            "project": "aim3311",
            "app": "bedrock_test",
            "user": "bedrock-test-user",
            "team": "bedrock-test",
            "env": "demo",
        },
    )

    print("\nModel reply:")
    print(response["output"]["message"]["content"][0]["text"])

    usage = response["usage"]
    print(
        f"\nTokens -> in: {usage['inputTokens']}  "
        f"out: {usage['outputTokens']}  total: {usage['totalTokens']}"
    )


if __name__ == "__main__":
    main()

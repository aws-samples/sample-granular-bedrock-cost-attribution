"""llm-summarizer: summarize a text blob with Nova 2 Lite on a schedule.

Runs on an EventBridge timer (no HTTP, no caller input, no auth). Each invocation
summarizes a built-in sample so the demo keeps producing attributable Bedrock traffic.

Cost attribution for this APP:
  * IAM principal: runs under the tagged role ``aim3311-summarizer-role`` -> line_item_iam_principal.
  * requestMetadata: per-request detail in the model-invocation logs.
  * Bedrock project: every call runs in the summarizer's project (id injected by CDK as
    AIM3311_BEDROCK_PROJECT_ID) -> per-project in invocation logs / CloudWatch.

Self-contained (boto3 only; CDK bundles boto3>=1.44.9 for projectIdentifier support) so it
packages into Lambda without the repo's shared pkg.
"""
from __future__ import annotations

import os

import boto3

REGION = os.environ.get("AWS_REGION", "us-west-2")
# System (cross-region) inference profile -- no application inference profile.
MODEL_ID = "us.amazon.nova-2-lite-v1:0"  # Nova 2 Lite system inference profile (static)
MAX_TOKENS = int(os.environ.get("AIM3311_SUMMARIZER_MAX_TOKENS", "256"))
APP = "llm-summarizer"
PROJECT = "aim3311"
# Deploy-generated Bedrock project id (injected by CDK). Required: fail at cold start rather
# than silently sending traffic to the account's default project.
BEDROCK_PROJECT_ID = os.environ["AIM3311_BEDROCK_PROJECT_ID"]

_client = boto3.client("bedrock-runtime", region_name=REGION)

SYSTEM_PROMPT = (
    "You are a precise summarization engine. Produce a faithful, self-contained "
    "summary of the user's text. Preserve key facts, names, numbers and decisions. "
    "Do not add information that is not present."
)

# Built-in blob to summarize each run (sized up so token usage is meaningful).
SAMPLE_TEXT = (
    "Amazon Bedrock now supports granular cost attribution. Teams can attribute inference "
    "spend to IAM principals, to application inference profiles via resource tags, and to "
    "individual requests via requestMetadata captured in model-invocation logs. This lets "
    "platform teams answer who and what is driving Bedrock spend, split by user, application, "
    "agent, and model, and reconcile estimates against the bill in the Cost and Usage Report."
) * 6


def handler(event, context):
    """Scheduled entry point. Ignores the event payload; summarizes the built-in sample."""
    resp = _client.converse(
        modelId=MODEL_ID,
        projectIdentifier=BEDROCK_PROJECT_ID,
        system=[{"text": SYSTEM_PROMPT}],
        messages=[{"role": "user", "content": [{"text": f"Summarize the following:\n\n{SAMPLE_TEXT}"}]}],
        inferenceConfig={"maxTokens": MAX_TOKENS, "temperature": 0.2},
        requestMetadata={
            "project": PROJECT,
            # The summarizer is attributed AS an agent (no separate per-app dimension):
            # agent == app name so it rolls up under per-agent/app in the analysis.
            "app": APP,
            "agent": APP,
            "model": "nova-2-lite",
            "tier": "efficient",
            "user": "scheduled",
            "team": "none",
            "routing": "us",
            "env": "demo",
        },
    )
    usage = resp.get("usage", {})
    print(f"summarized: modelId={MODEL_ID} project={BEDROCK_PROJECT_ID} usage={usage}")
    return {"usage": usage, "modelId": MODEL_ID, "project": BEDROCK_PROJECT_ID}

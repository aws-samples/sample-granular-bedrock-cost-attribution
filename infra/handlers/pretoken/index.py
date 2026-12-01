"""Cognito pre-token-generation trigger: inject AWS session-tag claims into the ID token.

STS reads session tags from the ``https://aws.amazon.com/tags/principal_tags/<key>`` claims
(flattened format) when the client calls AssumeRoleWithWebIdentity. Because the claims are
produced here and signed into the token, the user cannot alter their own cost attribution.

We emit two principal tags from the user's Cognito custom attributes:
  * team        -> custom:team
  * cost-center -> custom:cost_center

Transitive-tag-keys are intentionally omitted: the demo does one AssumeRoleWithWebIdentity
and uses the credentials directly (no role chaining), so transitivity is not needed, and
the V1 trigger cannot emit the JSON-array claim it would require.
"""


def handler(event, context):
    attrs = (event.get("request") or {}).get("userAttributes") or {}
    team = attrs.get("custom:team", "unknown")
    cost_center = attrs.get("custom:cost_center", "unknown")

    claims = {
        "https://aws.amazon.com/tags/principal_tags/team": team,
        "https://aws.amazon.com/tags/principal_tags/cost-center": cost_center,
    }

    event.setdefault("response", {})
    event["response"]["claimsOverrideDetails"] = {"claimsToAddOrOverride": claims}
    return event

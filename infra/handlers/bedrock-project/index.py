"""CloudFormation custom-resource handler: manage one Amazon Bedrock project.

Deployed once by the Aim3311-BedrockProject stack; every app stack's Custom::BedrockProject
resource points its ServiceToken straight at this function. CloudFormation has no
AWS::Bedrock::Project type yet, so this calls the Bedrock control-plane API with boto3:

  Create -> create_project(name, tags)
  Update -> update_project(name) to rename (the id stays the same) and
            tag_resource / untag_resource to sync tags
  Delete -> archive_project. Bedrock has no delete API, and archiving is permanent.

The physical resource id is the project id, so CloudFormation never replaces the project.

There is no cr.Provider in front of this function, so it reports the result to CloudFormation
itself (PUT to the pre-signed ResponseURL) and must ALWAYS do so, even on error -- otherwise
the stack waits until the resource's ServiceTimeout.

Event ResourceProperties:
  Name : str
  Tags : {key: value}   (optional)
Returned Data (Fn::GetAtt): Id, Arn
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request

import boto3
from botocore.exceptions import ClientError

bedrock = boto3.client("bedrock")


def _data(project: dict) -> dict:
    return {"PhysicalResourceId": project["id"], "Data": {"Id": project["id"], "Arn": project["arn"]}}


def _create(props: dict) -> dict:
    tags = [{"key": k, "value": v} for k, v in (props.get("Tags") or {}).items()]
    return _data(bedrock.create_project(name=props["Name"], **({"tags": tags} if tags else {})))


def _update(project_id: str, props: dict, old: dict) -> dict:
    project = bedrock.get_project(projectIdentifier=project_id)
    if project["name"] != props["Name"]:
        project = bedrock.update_project(projectIdentifier=project_id, name=props["Name"])

    new_tags, old_tags = props.get("Tags") or {}, old.get("Tags") or {}
    removed = [k for k in old_tags if k not in new_tags]
    changed = [{"key": k, "value": v} for k, v in new_tags.items() if old_tags.get(k) != v]
    if removed:
        bedrock.untag_resource(resourceARN=project["arn"], tagKeys=removed)
    if changed:
        bedrock.tag_resource(resourceARN=project["arn"], tags=changed)
    return _data(project)


def _archive(project_id: str) -> None:
    # If Create failed, the rollback Delete carries a placeholder id, not a project id.
    if not project_id.startswith("proj_"):
        return
    try:
        if bedrock.get_project(projectIdentifier=project_id)["status"] != "archived":
            bedrock.archive_project(projectIdentifier=project_id)
    except ClientError as e:
        if e.response["Error"]["Code"] != "ResourceNotFoundException":
            raise


def _handle(event: dict) -> dict:
    request, props = event["RequestType"], event["ResourceProperties"]
    if request == "Create":
        return _create(props)
    if request == "Update":
        return _update(event["PhysicalResourceId"], props, event.get("OldResourceProperties", {}))
    if request == "Delete":
        _archive(event["PhysicalResourceId"])
        return {"PhysicalResourceId": event["PhysicalResourceId"]}
    raise ValueError(f"unknown RequestType {request}")


def _respond(event: dict, status: str, physical_id: str, data: dict | None = None, reason: str = "") -> None:
    body = json.dumps({
        "Status": status,
        "Reason": reason[:1000] or "See the handler's CloudWatch logs",
        "PhysicalResourceId": physical_id,
        "StackId": event["StackId"],
        "RequestId": event["RequestId"],
        "LogicalResourceId": event["LogicalResourceId"],
        "Data": data or {},
    }).encode()
    # ResponseURL is a CloudFormation pre-signed S3 URL. Only allow https to an AWS host, so a
    # crafted event can't make urlopen read file:// or call an arbitrary endpoint.
    url = event["ResponseURL"]
    parsed = urllib.parse.urlparse(url)
    host = parsed.hostname or ""
    if parsed.scheme != "https" or not (host.endswith(".amazonaws.com") or host.endswith(".amazonaws.com.cn")):
        raise ValueError(f"refusing to send CloudFormation response to untrusted URL host {host!r}")
    # The pre-signed URL is signed with an empty Content-Type.
    req = urllib.request.Request(url, data=body, method="PUT",
                                 headers={"Content-Type": "", "Content-Length": str(len(body))})
    with urllib.request.urlopen(req, timeout=30) as resp:  # nosec B310 -- scheme/host validated above
        print(f"CloudFormation response: {status} (HTTP {resp.status})")


def handler(event, context):
    print(json.dumps({k: v for k, v in event.items() if k != "ResponseURL"}))
    # A failed Create has no project yet; the placeholder makes the rollback Delete a no-op.
    fallback_id = event.get("PhysicalResourceId") or f"failed-{context.aws_request_id}"
    try:
        result = _handle(event)
    except Exception as e:  # noqa: BLE001 -- any failure must still be reported to CloudFormation
        print(f"FAILED: {e!r}")
        _respond(event, "FAILED", fallback_id, reason=f"{type(e).__name__}: {e}")
        return
    _respond(event, "SUCCESS", result["PhysicalResourceId"], result.get("Data"))

# AgentCore Runtime requires a linux/arm64 container that serves the agent on port 8080.
# Build: docker build --platform linux/arm64 -t aim3311-sre-agentcore .
# (the `agentcore launch` starter toolkit builds this for you)
FROM --platform=linux/arm64 public.ecr.aws/docker/library/python:3.13-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py .

ENV AWS_REGION=us-west-2
# AIM3311_PROFILE_ARN_SRE must be provided at deploy time (the sre application inference
# profile ARN). AIM3311_SHARED_ROLE_ARN + AIM3311_PER_USER_CREDS=true are optional (enable
# invoice-level per-user attribution via AssumeRoleWithWebIdentity).

EXPOSE 8080
CMD ["python", "app.py"]

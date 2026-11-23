"""Create or update the AgentCore Runtime resource via the bedrock-agentcore-control
API. Invoked by deploy.sh after the image is pushed to ECR.

This targets the current (2026) AgentCore Runtime control-plane API shape;
since AgentCore is a fast-moving service, if a call here 404s/rejects a
field, check `aws bedrock-agentcore-control help` / the current devguide for
what's changed and adjust.
"""

import os
import sys

import boto3
from botocore.exceptions import ClientError

region = os.environ["AWS_REGION"]
name = os.environ["AGENT_RUNTIME_NAME"]
container_uri = os.environ["CONTAINER_URI"]
role_arn = os.environ["ROLE_ARN"]

client = boto3.client("bedrock-agentcore-control", region_name=region)

artifact = {"containerConfiguration": {"containerUri": container_uri}}
network = {"networkMode": "PUBLIC"}
# V2 = the reworked runtime (elastic memory, flat cold starts). Opt-in; omitting
# platformVersion leaves the runtime on V1.
platform_version = os.environ.get("PLATFORM_VERSION", "V2")
lifecycle = {
    "idleRuntimeSessionTimeout": int(os.environ.get("IDLE_TIMEOUT_SECONDS", "900")),
    "maxLifetime": int(os.environ.get("MAX_LIFETIME_SECONDS", "28800")),
}

env_vars = {}
for key in ("GITHUB_TOKEN_SECRET_ID", "BEDROCK_MODEL_ID", "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
            "FACTORY_TABLE", "FACTORY_BUCKET"):
    if os.environ.get(key):
        env_vars[key] = os.environ[key]
if env_vars.get("FACTORY_TABLE"):
    env_vars["FACTORY_REGION"] = region
if os.environ.get("FACTORY_IMAGE_ID"):
    # Names this build of the sandbox. Check results are only reused between sandboxes of the same build
    # (agent/baseline.py), so every deployment starts from a clean slate.
    env_vars["FACTORY_IMAGE_ID"] = os.environ["FACTORY_IMAGE_ID"]


def find_existing_id() -> str | None:
    try:
        paginator = client.get_paginator("list_agent_runtimes")
        for page in paginator.paginate():
            for rt in page.get("agentRuntimes", []):
                if rt.get("agentRuntimeName") == name:
                    return rt["agentRuntimeId"]
    except ClientError as exc:
        print(f"warning: could not list existing runtimes ({exc}); assuming none exist", file=sys.stderr)
    return None


existing_id = find_existing_id()

if existing_id:
    print(f"Updating existing runtime '{name}' ({existing_id})...")
    resp = client.update_agent_runtime(
        agentRuntimeId=existing_id,
        agentRuntimeArtifact=artifact,
        roleArn=role_arn,
        networkConfiguration=network,
        lifecycleConfiguration=lifecycle,
        environmentVariables=env_vars,
        platformVersion=platform_version,
    )
else:
    print(f"Creating new runtime '{name}'...")
    resp = client.create_agent_runtime(
        agentRuntimeName=name,
        agentRuntimeArtifact=artifact,
        roleArn=role_arn,
        networkConfiguration=network,
        lifecycleConfiguration=lifecycle,
        environmentVariables=env_vars,
        platformVersion=platform_version,
    )

print(f"agentRuntimeArn: {resp['agentRuntimeArn']}")
print(f"status: {resp.get('status')}")
print(f"platformVersion: {resp.get('platformVersion', platform_version)}")
print()
print("Export this for the CLI:")
print(f"  export CLOUDAGENT_ARN='{resp['agentRuntimeArn']}'")

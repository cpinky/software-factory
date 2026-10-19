"""Fetch the GitHub token the agent uses for git auth and PR creation.

In production the token lives in AWS Secrets Manager (GITHUB_TOKEN_SECRET_ID)
and is retrieved lazily using the AgentCore Runtime execution role's
credentials. For local `python -m agent.main` testing, a plain GITHUB_TOKEN
env var also works so you don't need Secrets Manager set up yet.
"""

import os
from functools import lru_cache
from typing import Optional

import boto3


@lru_cache(maxsize=1)
def get_github_token() -> Optional[str]:
    secret_id = os.environ.get("GITHUB_TOKEN_SECRET_ID")
    if not secret_id:
        return os.environ.get("GITHUB_TOKEN")

    region = os.environ.get("AWS_REGION", "us-west-2")
    client = boto3.client("secretsmanager", region_name=region)
    response = client.get_secret_value(SecretId=secret_id)
    return response.get("SecretString")

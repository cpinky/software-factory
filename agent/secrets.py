"""Fetch the GitHub token the agent uses for git auth and PR creation.

In production the token lives in AWS Secrets Manager (GITHUB_TOKEN_SECRET_ID)
and is retrieved lazily using the AgentCore Runtime execution role's
credentials. A factory project connected through another GitHub account names
its own secret (use_secret). For local `python -m agent.main` testing, a plain
GITHUB_TOKEN env var also works so you don't need Secrets Manager set up yet.
"""

import json
import os
from functools import lru_cache
from typing import Optional

import boto3

_secret_id: Optional[str] = None


def use_secret(secret_id: Optional[str]) -> None:
    """Read the token from this secret from now on (None: back to the deployment's default)."""
    global _secret_id
    _secret_id = secret_id or None
    get_github_token.cache_clear()


@lru_cache(maxsize=1)
def get_github_token() -> Optional[str]:
    secret_id = _secret_id or os.environ.get("GITHUB_TOKEN_SECRET_ID")
    if not secret_id:
        return os.environ.get("GITHUB_TOKEN")

    region = os.environ.get("AWS_REGION", "us-west-2")
    client = boto3.client("secretsmanager", region_name=region)
    raw = (client.get_secret_value(SecretId=secret_id).get("SecretString") or "").strip()
    # A bare token, or JSON with a "token" field (factory/secrets.py reads both).
    return json.loads(raw).get("token", "") if raw.startswith("{") else raw

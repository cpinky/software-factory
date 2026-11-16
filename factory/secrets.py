"""Secrets Manager lookups, cached for the life of the process."""

import json
import os
from functools import lru_cache

import boto3

from . import config


@lru_cache(maxsize=32)
def get(secret_id: str) -> str:
    client = boto3.client("secretsmanager", region_name=config.REGION)
    return client.get_secret_value(SecretId=secret_id)["SecretString"]


def get_json(secret_id: str) -> dict:
    """A secret that may be a JSON object or a bare token ({"token": ...})."""
    raw = get(secret_id).strip()
    if raw.startswith("{"):
        return json.loads(raw)
    return {"token": raw}


def github_token(project: dict | None = None) -> str:
    """The token used for the code host: clone, push, pull requests, CI
    results. GITHUB_TOKEN is honored for local runs, as in agent/secrets.py."""
    secret_id = (project or {}).get("github_secret_id") or os.environ.get("GITHUB_TOKEN_SECRET_ID")
    if secret_id:
        return get_json(secret_id).get("token", "")
    return os.environ.get("GITHUB_TOKEN", "")


def tracker_credentials(project: dict) -> dict:
    """Credentials for a project's issue tracker. A GitHub Issues tracker
    falls back to the code-host token; other trackers need their own secret."""
    tracker = project.get("tracker") or {}
    if tracker.get("secret_id"):
        return get_json(tracker["secret_id"])
    if tracker.get("type", "github") == "github":
        return {"token": github_token(project)}
    raise ValueError(f"project '{project.get('id')}' has no tracker secret_id for its {tracker.get('type')} tracker")

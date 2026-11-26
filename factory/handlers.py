"""Lambda entrypoints.

    webhook  API Gateway -> verify the signature, queue a compact event (fast,
             no outbound calls, so the tracker always gets a quick reply)
    events   SQS -> act on queued tracker events, then dispatch; an event that came
             too early to act on goes back on the queue with a short delay
    tick     every minute -> reap, sync, dispatch (see dispatch.py)
"""

import base64
import json
import os
import time

import boto3

from . import config, dispatch, secrets, store, sync
from .trackers.github import normalize_webhook, verify_signature

_sqs = None


def _queue():
    global _sqs
    if _sqs is None:
        _sqs = boto3.client("sqs", region_name=config.REGION)
    return _sqs


def _reply(status: int, message: str) -> dict:
    return {"statusCode": status, "headers": {"Content-Type": "application/json"},
            "body": json.dumps({"message": message})}


def webhook(event, _context):
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    body = event.get("body") or ""
    raw = base64.b64decode(body) if event.get("isBase64Encoded") else body.encode()

    # GitHub, Linear and Jira all sign the raw body with HMAC-SHA256; only the
    # header differs. No valid signature, no processing.
    signature = headers.get("x-hub-signature-256") or headers.get("linear-signature") or headers.get("x-hub-signature")
    if not verify_signature(secrets.get(os.environ["WEBHOOK_SECRET_ID"]), raw, signature or ""):
        return _reply(401, "invalid signature")

    project_id = (event.get("pathParameters") or {}).get("project", "")
    if not store.get_project(project_id):
        return _reply(404, "unknown project")

    github_event = headers.get("x-github-event")
    if github_event == "ping":
        return _reply(200, "pong")
    if github_event:
        try:
            normalized = normalize_webhook(github_event, json.loads(raw))
        except (ValueError, KeyError, TypeError):
            return _reply(400, "unrecognized payload")
    else:
        # Other trackers: a signed webhook just means "something changed".
        normalized = {"kind": "issue_changed"}
    if normalized is None:
        return _reply(202, "ignored")

    _queue().send_message(QueueUrl=os.environ["EVENTS_QUEUE_URL"],
                          MessageBody=json.dumps({"project_id": project_id, "event": normalized}))
    return _reply(202, "queued")


def events(event, context):
    failures = []
    for record in event.get("Records", []):
        try:
            message = json.loads(record["body"])
            project = store.get_project(message["project_id"])
            if project:
                again = sync.process_event(project, message["event"])
                if again:      # too early to tell (see sync.pr_ready): look again shortly
                    _queue().send_message(QueueUrl=os.environ["EVENTS_QUEUE_URL"], DelaySeconds=sync.PR_READY_DELAY,
                                          MessageBody=json.dumps({"project_id": project["id"], "event": again}))
        except Exception as exc:  # noqa: BLE001 - retried by SQS, then dead-lettered
            print(f"event {record.get('messageId')} failed: {exc}")
            failures.append({"itemIdentifier": record["messageId"]})
    # Whatever just changed, act on it now instead of waiting for the next tick.
    dispatch.tick(do_sync=False, deadline=_deadline(context))
    return {"batchItemFailures": failures}


def tick(_event, context):
    result = dispatch.tick(deadline=_deadline(context))
    print(json.dumps({"tick": result}))
    return result


def _deadline(context) -> float | None:
    """Stop starting new sandboxes a little before Lambda would cut us off."""
    remaining = getattr(context, "get_remaining_time_in_millis", None)
    return time.time() + remaining() / 1000 - 45 if remaining else None

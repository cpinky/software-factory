"""Talk to the deployed agent: one call per message, yielding parsed events.

Shared by the CLI and the desktop app. The event schema is defined in
agent/main.py.
"""

import json
import uuid
from typing import Iterator

import boto3
from botocore.config import Config

# The runtime sends a heartbeat event after 15s without other output, so a
# stream that's silent for this long is really gone. (boto3's default of 60s
# was too short for runtimes older than the heartbeat, and for tools like a
# cold Chromium launch or `npm install`.) Never retry an invocation: a retry
# would send the same prompt or command to the sandbox a second time.
_CLIENT_CONFIG = Config(connect_timeout=15, read_timeout=300, retries={"total_max_attempts": 1})


def new_session_id() -> str:
    # runtimeSessionId must be >= 33 chars; two uuid4s comfortably clears that.
    return (str(uuid.uuid4()) + str(uuid.uuid4()))[:48]


def client(region: str):
    return boto3.client("bedrock-agentcore", region_name=region, config=_CLIENT_CONFIG)


def _chunks(body) -> Iterator[bytes]:
    """Yield bytes as soon as they arrive. Iterating a botocore StreamingBody
    directly waits for 1 KB per chunk, which holds back small events (a
    single line of command output) until more data comes or the stream ends."""
    raw = getattr(body, "_raw_stream", None)
    if raw is not None and hasattr(raw, "read1"):
        while data := raw.read1(65536):
            yield data
    else:
        for data in body:
            if data:
                yield data


def raw_lines(arn: str, region: str, session_id: str, payload: dict) -> Iterator[bytes]:
    """Invoke the runtime and yield each non-empty line of the response stream."""
    response = client(region).invoke_agent_runtime(
        agentRuntimeArn=arn,
        runtimeSessionId=session_id,
        payload=json.dumps(payload).encode(),
        qualifier="DEFAULT",
    )
    buffer = b""
    for chunk in _chunks(response["response"]):
        buffer += chunk
        while b"\n" in buffer:
            line, buffer = buffer.split(b"\n", 1)
            if line.strip():
                yield line
    if buffer.strip():
        yield buffer


def parse_line(raw: bytes) -> dict | None:
    """Turn one `data: <json>` line into an event dict, or None if it isn't one."""
    line = raw.decode("utf-8", errors="replace").strip()
    if line.startswith("data:"):
        line = line[len("data:"):].strip()
    try:
        event = json.loads(line)
    except json.JSONDecodeError:
        return {"type": "error", "message": line} if line else None
    return event if isinstance(event, dict) else None


def events(arn: str, region: str, session_id: str, payload: dict) -> Iterator[dict]:
    for raw in raw_lines(arn, region, session_id, payload):
        event = parse_line(raw)
        if event is not None:
            yield event


def stop(arn: str, region: str, session_id: str) -> None:
    client(region).stop_runtime_session(agentRuntimeArn=arn, runtimeSessionId=session_id, qualifier="DEFAULT")

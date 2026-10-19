"""Local record of sessions started with `cloudagent start`, so `followup`
and `stop` know which runtimeSessionId / agentRuntimeArn to reuse. This is
purely a client-side convenience - the actual session state lives in the
AgentCore Runtime microVM, keyed by runtimeSessionId."""

import json
from pathlib import Path

STATE_DIR = Path.home() / ".cloudagent"
STATE_FILE = STATE_DIR / "sessions.json"


def load() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {}


def save(state: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2, sort_keys=True))

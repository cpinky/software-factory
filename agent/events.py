"""Translate Strands' stream events into the client event schema documented
in agent/main.py. Shared by interactive sessions (main.py) and unattended
factory runs (factory_run.py)."""

import base64

from . import preview

# Tool inputs/outputs can be whole files or long command output; cap what goes
# over the wire. The full content stays in the agent's context and in logs.
_MAX_FIELD_CHARS = 2000


def cap(value):
    if isinstance(value, str) and len(value) > _MAX_FIELD_CHARS:
        return value[:_MAX_FIELD_CHARS] + f"... [{len(value) - _MAX_FIELD_CHARS} more chars]"
    if isinstance(value, dict):
        return {k: cap(v) for k, v in value.items()}
    return value


def client_events(event: dict, usage: dict):
    """Translate one Strands stream event into zero or more client events."""
    model_event = event.get("event")
    if isinstance(model_event, dict):
        text = model_event.get("contentBlockDelta", {}).get("delta", {}).get("text")
        if text:
            yield {"type": "text", "text": text}
        tokens = model_event.get("metadata", {}).get("usage")
        if tokens:
            usage["input_tokens"] += tokens.get("inputTokens", 0)
            usage["output_tokens"] += tokens.get("outputTokens", 0)
        return

    message = event.get("message")
    if isinstance(message, dict):
        for block in message.get("content", []):
            if "toolUse" in block:
                tool = block["toolUse"]
                yield {"type": "tool_call", "name": tool.get("name"), "input": cap(tool.get("input", {}))}
            elif "toolResult" in block:
                result = block["toolResult"]
                content = [c for c in result.get("content", []) if isinstance(c, dict)]
                output = "\n".join(c["text"] for c in content if "text" in c)
                yield {"type": "tool_result", "status": result.get("status", "success"), "output": cap(output)}
                for c in content:
                    image = c.get("image", {}).get("source", {}).get("bytes")
                    if image:  # a screenshot the agent took: show it to the user too
                        yield preview_event(image, preview.last_shot or {}, "agent")


def preview_event(image: bytes, info: dict, source: str) -> dict:
    return {"type": "preview", "source": source, "format": "jpeg", **info, "image": base64.b64encode(image).decode()}

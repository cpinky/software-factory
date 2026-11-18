"""CLI client for the AWS Software Factory sandbox.

    cloudagent start mytask --repo https://github.com/org/repo --task "..." --arn <agentRuntimeArn>
    cloudagent followup mytask "also add a test for the edge case"
    cloudagent diff mytask
    cloudagent pr mytask
    cloudagent run mytask -- python -m pytest -q
    cloudagent sessions
    cloudagent stop mytask
    cloudagent factory ...          the software factory (see cli/factory.py)

`--arn` is the agentRuntimeArn printed by `deploy/create_runtime.py`. Set
CLOUDAGENT_ARN in your environment to avoid passing it every time.
"""

import argparse
import json
import os
import sys
import time

from . import factory as factory_cli
from . import runtime, sessions


_TOOL_ARG_LIMIT = 120
_TOOL_RESULT_LIMIT = 200


def _clip(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _color_diff(diff: str) -> str:
    if not sys.stdout.isatty():
        return diff
    colors = {"+": "\033[32m", "-": "\033[31m", "@": "\033[36m"}
    out = []
    for line in diff.splitlines():
        if line.startswith(("+++", "---", "diff --git", "index ")):
            out.append(f"\033[1m{line}\033[0m")
        elif line[:1] in colors:
            out.append(f"{colors[line[:1]]}{line}\033[0m")
        else:
            out.append(line)
    return "\n".join(out)


class _EventPrinter:
    """Render the runtime's event stream (see agent/main.py for the schema).

    Each line is `data: <json event>`. Unknown event types are ignored so the
    agent can add new ones without breaking older clients.
    """

    def __init__(self, verbose: bool = False):
        self.verbose = verbose
        self.mid_line = False  # true while streamed text hasn't ended in a newline

    def _line(self, text: str) -> None:
        if self.mid_line:
            print()
            self.mid_line = False
        print(text, flush=True)

    def handle(self, raw: bytes) -> None:
        line = raw.decode("utf-8", errors="replace").strip()
        if self.verbose:
            self._line(line)
            return
        if line.startswith("data:"):
            line = line[len("data:"):].strip()
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            self._line(line)
            return
        if not isinstance(event, dict):
            return

        kind = event.get("type")
        if kind == "text":
            text = event.get("text", "")
            print(text, end="", flush=True)
            self.mid_line = bool(text) and not text.endswith("\n")
        elif kind == "tool_call":
            args = event.get("input", {})
            if isinstance(args, dict):
                args = ", ".join(f"{k}={v!r}" for k, v in args.items())
            self._line(f"[tool] {event.get('name')}({_clip(args, _TOOL_ARG_LIMIT)})")
        elif kind == "tool_result":
            mark = "ok" if event.get("status") == "success" else "FAILED"
            self._line(f"  -> {mark}: {_clip(event.get('output', ''), _TOOL_RESULT_LIMIT)}")
        elif kind == "status":
            self._line(f"[status] {event.get('message')}")
        elif kind == "error":
            self._line(f"[error] {event.get('message')}")
        elif kind == "diff":
            self._diff(event)
        elif kind == "done":
            branch = f" | branch: {event['branch']}" if event.get("branch") else ""
            self._line(f"\n[done] tokens: {event.get('input_tokens', 0):,} in / {event.get('output_tokens', 0):,} out{branch}")

    def _diff(self, event: dict) -> None:
        self._line(f"branch {event.get('branch')} (vs {event.get('base')})")
        commits = event.get("commits") or []
        self._line(f"{len(commits)} commit(s):" if commits else "no commits yet")
        for c in commits:
            self._line(f"  {c}")
        if event.get("untracked"):
            self._line("untracked (not committed, not shown below): " + ", ".join(event["untracked"]))
        if not event.get("diff"):
            self._line("no changes")
            return
        self._line("")
        self._line(event.get("stat", "").rstrip())
        self._line("")
        self._line(_color_diff(event["diff"].rstrip()))
        if event.get("truncated"):
            self._line("[diff truncated - pull the branch locally to see all of it]")

    def finish(self) -> None:
        if self.mid_line:
            print()


def _invoke(arn: str, region: str, session_id: str, payload: dict, verbose: bool = False) -> None:
    printer = _EventPrinter(verbose)
    try:
        for line in runtime.raw_lines(arn, region, session_id, payload):
            printer.handle(line)
    finally:
        printer.finish()
        _touch(session_id)


def _touch(session_id: str) -> None:
    """Record activity so the desktop app can tell when the sandbox idles out."""
    state = sessions.load()
    for record in state.values():
        if record.get("session_id") == session_id:
            record["last_active"] = time.time()
    sessions.save(state)


def _resolve_arn(args) -> str:
    arn = args.arn or os.environ.get("CLOUDAGENT_ARN")
    if not arn:
        print("error: pass --arn or set CLOUDAGENT_ARN", file=sys.stderr)
        sys.exit(1)
    return arn


def cmd_start(args) -> None:
    session_id = runtime.new_session_id()
    arn = _resolve_arn(args)

    state = sessions.load()
    state[args.name] = {
        "session_id": session_id,
        "arn": arn,
        "region": args.region,
        "repo": args.repo,
        "base_branch": args.base_branch,
        "task": args.task,
        "created_at": time.time(),
    }
    sessions.save(state)

    print(f"== starting '{args.name}' (session {session_id[:8]}...) ==")
    _invoke(arn, args.region, session_id, {"prompt": args.task, "repo_url": args.repo, "base_branch": args.base_branch}, args.verbose)


def cmd_followup(args) -> None:
    state = sessions.load()
    if args.name not in state:
        print(f"error: no saved session named '{args.name}' (see `cloudagent sessions`)", file=sys.stderr)
        sys.exit(1)
    s = state[args.name]
    print(f"== continuing '{args.name}' ==")
    _invoke(s["arn"], s["region"], s["session_id"], {"prompt": args.message}, args.verbose)


def _session(name: str) -> dict:
    state = sessions.load()
    if name not in state:
        print(f"error: no saved session named '{name}' (see `cloudagent sessions`)", file=sys.stderr)
        sys.exit(1)
    return state[name]


def cmd_diff(args) -> None:
    s = _session(args.name)
    _invoke(s["arn"], s["region"], s["session_id"], {"action": "diff"}, args.verbose)


def cmd_pr(args) -> None:
    s = _session(args.name)
    print(f"== opening PR for '{args.name}' ==")
    _invoke(s["arn"], s["region"], s["session_id"], {"action": "open_pr", "prompt": args.note or ""}, args.verbose)


def cmd_run(args) -> None:
    s = _session(args.name)
    parts = args.command[1:] if args.command[:1] == ["--"] else args.command
    command = " ".join(parts).strip()
    if not command:
        print("error: give a command to run, e.g. `cloudagent run mytask -- ls -la`", file=sys.stderr)
        sys.exit(2)

    exec_id, code = None, 1
    payload = {"action": "exec", "command": command, "timeout": args.timeout}
    try:
        for event in runtime.events(s["arn"], s["region"], s["session_id"], payload):
            kind = event.get("type")
            if kind == "exec_start":
                exec_id = event["id"]
            elif kind == "exec_output":
                out = sys.stdout if event.get("stream") == "stdout" else sys.stderr
                out.write(event.get("text", ""))
                out.flush()
            elif kind == "exec_exit":
                code = event["code"]
                if event.get("timed_out"):
                    print(f"[timed out after {args.timeout}s]", file=sys.stderr)
            elif kind == "error":
                print(f"error: {event.get('message')}", file=sys.stderr)
    except KeyboardInterrupt:
        if exec_id:
            for _ in runtime.events(s["arn"], s["region"], s["session_id"], {"action": "exec_kill", "id": exec_id}):
                pass
        print("\n[stopped]", file=sys.stderr)
        code = 130
    finally:
        _touch(s["session_id"])
    # Like a shell: a command ended by signal N exits 128+N.
    sys.exit(128 - code if code < 0 else code)


def cmd_sessions(_args) -> None:
    state = sessions.load()
    if not state:
        print("(no sessions yet - see `cloudagent start`)")
        return
    for name, s in state.items():
        print(f"{name}\t{s['session_id']}\t{s['arn']}")


def cmd_stop(args) -> None:
    state = sessions.load()
    if args.name not in state:
        print(f"error: no saved session named '{args.name}'", file=sys.stderr)
        sys.exit(1)
    s = state[args.name]
    runtime.stop(s["arn"], s["region"], s["session_id"])
    state[args.name]["stopped"] = True
    sessions.save(state)
    print(f"stopped '{args.name}'")


def main() -> None:
    parser = argparse.ArgumentParser(prog="cloudagent")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("start", help="start a new coding task in a fresh sandbox session")
    p.add_argument("name", help="local nickname for this session")
    p.add_argument("--task", required=True, help="what you want the agent to do")
    p.add_argument("--repo", required=True, help="repo URL, e.g. https://github.com/org/repo")
    p.add_argument("--base-branch", default="main")
    p.add_argument("--arn", help="agentRuntimeArn (or set CLOUDAGENT_ARN)")
    p.add_argument("--region", default=os.environ.get("AWS_REGION", "us-west-2"))
    p.add_argument("-v", "--verbose", action="store_true", help="print the raw event stream")
    p.set_defaults(func=cmd_start)

    p = sub.add_parser("followup", help="send a follow-up message to a session (steer it)")
    p.add_argument("name")
    p.add_argument("message")
    p.add_argument("-v", "--verbose", action="store_true", help="print the raw event stream")
    p.set_defaults(func=cmd_followup)

    p = sub.add_parser("diff", help="show the changes the agent has made in a session")
    p.add_argument("name")
    p.add_argument("-v", "--verbose", action="store_true", help="print the raw event stream")
    p.set_defaults(func=cmd_diff)

    p = sub.add_parser("pr", help="have the agent push its branch and open a pull request")
    p.add_argument("name")
    p.add_argument("--note", help="extra instructions for the PR, e.g. 'mark it as a draft'")
    p.add_argument("-v", "--verbose", action="store_true", help="print the raw event stream")
    p.set_defaults(func=cmd_pr)

    p = sub.add_parser("run", help="run a command in a session's sandbox and stream its output")
    p.add_argument("name")
    p.add_argument("--timeout", type=int, default=600, help="seconds before the command is stopped (max 3600)")
    p.add_argument("command", nargs=argparse.REMAINDER, help="the command, after --")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("sessions", help="list local saved sessions")
    p.set_defaults(func=cmd_sessions)

    p = sub.add_parser("stop", help="stop a session's sandbox")
    p.add_argument("name")
    p.set_defaults(func=cmd_stop)

    factory_cli.register(sub)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()

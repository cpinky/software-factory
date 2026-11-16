"""The Factory assistant: the tool loop, with the model scripted and a local git repo as GitHub."""

import subprocess
import threading
import time

import pytest

from desktop import assistant_api
from desktop.assistant_api import AssistantApi


def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def origin(tmp_path):
    """A bare repo with a main branch and one pull request ref."""
    work = tmp_path / "work"
    work.mkdir()
    git(work, "init", "-q", "-b", "main")
    git(work, "config", "user.email", "t@example.com")
    git(work, "config", "user.name", "T")
    (work / "README.md").write_text("# Demo\nRun `python3 -m http.server`.\n")
    git(work, "add", ".")
    git(work, "commit", "-qm", "first")
    git(work, "checkout", "-qb", "factory/1-tetris")
    (work / "src").mkdir()
    (work / "src" / "game.js").write_text("const ROWS = 20;\nfunction drop() { return ROWS; }\n")
    git(work, "add", ".")
    git(work, "commit", "-qm", "Add tetris")
    git(work, "update-ref", "refs/pull/7/head", "HEAD")
    git(work, "checkout", "-q", "main")
    bare = tmp_path / "origin.git"
    git(tmp_path, "clone", "-q", "--mirror", str(work), str(bare))
    return tmp_path / "origin"


class Api(AssistantApi):
    _factory_lock = threading.RLock()

    def __init__(self, repo_url, script):
        self.settings, self.script, self.sent = {"region": "us-west-2"}, list(script), []
        self.project = {"id": "demo", "repo_url": str(repo_url), "base_branch": "main"}

    def _config(self):
        return self.settings

    def _save_config(self, **fields):
        self.settings.update(fields)

    def _assistant_project(self, project_id):
        return self.project

    def factory_board(self, project_id):
        return {"items": [{"item_id": "1", "status": "IN_REVIEW", "phase": None, "kind": "task", "title": "Tetris",
                           "branch": "factory/1-tetris", "pr_number": 7}]}

    def _assistant_converse(self, model_id, system, messages, on_text, should_stop, on_tool=None):
        self.sent.append((model_id, system, [dict(m) for m in messages]))
        content = self.script.pop(0)
        for block in content:
            if "text" in block:
                on_text(block["text"])
        return {"role": "assistant", "content": content}, "tool_use" if any("toolUse" in b for b in content) else "end_turn"


def use(name, **args):
    return {"toolUse": {"toolUseId": f"t-{name}-{len(args)}-{time.time_ns()}", "name": name, "input": args}}


@pytest.fixture(autouse=True)
def local_state(tmp_path, monkeypatch):
    monkeypatch.setattr(assistant_api, "WORKSPACES", tmp_path / "workspaces")
    monkeypatch.setattr(assistant_api, "CHATS", tmp_path / "chats")
    monkeypatch.setattr(assistant_api.secrets, "github_token", lambda project=None: "")
    monkeypatch.setattr(AssistantApi, "_assistant_chats", {})


def finish(api, timeout=20):
    deadline = time.time() + timeout
    while api.assistant_poll("demo")["running"]:
        assert time.time() < deadline, "the assistant never finished"
        time.sleep(0.02)
    return api.assistant_poll("demo")["events"]


def results(api):
    """The tool results the model was sent, in order."""
    return [b["toolResult"] for _, _, messages in api.sent[-1:] for m in messages if m["role"] == "user"
            for b in m["content"] if "toolResult" in b]


def test_checks_out_a_pull_request_and_reads_the_code(origin):
    api = Api(origin, [
        [{"text": "Looking."}, use("factory_items")],
        [use("checkout", pull_request=7)],
        [use("read_file", path="src/game.js"), use("search", pattern="ROWS"), use("read_file", path="../../etc/passwd")],
        [{"text": "It drops by `ROWS`."}],
    ])
    api.assistant_send("demo", "how does tetris drop pieces?")
    events = finish(api)

    assert [e["type"] for e in events] == ["user", "text", "tool", "tool", "tool", "tool", "tool", "text"]
    assert events[-1]["text"] == "It drops by `ROWS`."
    items, checkout, read, search, escape = results(api)
    assert "PR #7" in items["content"][0]["text"]
    assert "Add tetris" in checkout["content"][0]["text"] and "src/game.js" in checkout["content"][0]["text"]
    assert "const ROWS = 20;" in read["content"][0]["text"]
    assert "src/game.js:1:" in search["content"][0]["text"]
    assert escape["status"] == "error" and "outside the checkout" in escape["content"][0]["text"]
    assert [e["state"] for e in events if e["type"] == "tool"] == ["done", "done", "done", "done", "failed"]
    # The system prompt tells the model where it is once something is checked out.
    assert "nothing checked out yet" in api.sent[0][1] and "Add tetris" in api.sent[-1][1]
    assert api.assistant_open("demo")["checked_out"] is True

    # The conversation survives a restart, and stays valid to send to Bedrock.
    AssistantApi._assistant_chats.clear()
    reopened = api.assistant_open("demo")
    assert reopened["events"][-1]["text"] == "It drops by `ROWS`." and not reopened["running"]
    api.script = [[{"text": "Yes."}]]
    api.assistant_send("demo", "sure?")
    finish(api)
    roles = [m["role"] for m in api.sent[-1][2]]
    assert roles == ["user", "assistant", "user", "assistant", "user", "assistant", "user", "assistant", "user"]


def test_commands_wait_for_approval(origin):
    api = Api(origin, [
        [use("checkout")],
        [use("run_command", command="echo hello > made.txt && cat made.txt")],
        [use("run_command", command="echo second")],
        [use("run_command", command="echo third")],
        [{"text": "Done."}],
    ])
    api.assistant_send("demo", "run it")

    def pending(skip=""):
        deadline = time.time() + 20
        while time.time() < deadline:
            waiting = [e for e in api.assistant_poll("demo")["events"] if e["type"] == "tool" and e["state"] == "pending" and e["id"] != skip]
            if waiting:
                return waiting[0]
            time.sleep(0.02)
        raise AssertionError("no command asked for approval")

    first = pending()
    assert first["summary"] == "echo hello > made.txt && cat made.txt" and first["ask"]["code"] == first["summary"] and first["ask"]["always"]
    assert not (assistant_api.WORKSPACES / "demo" / "made.txt").exists()     # nothing ran yet
    api.assistant_approve("demo", first["id"], "deny")
    second = pending(skip=first["id"])
    assert second["summary"] == "echo second"
    api.assistant_approve("demo", second["id"], "always")                    # the third runs without asking
    events = finish(api)

    _, denied, ran, auto = results(api)
    assert denied["status"] == "error" and "declined" in denied["content"][0]["text"]
    assert "exit code 0" in ran["content"][0]["text"] and "second" in ran["content"][0]["text"]
    assert "third" in auto["content"][0]["text"]
    assert [e["state"] for e in events if e["type"] == "tool"] == ["done", "declined", "done", "done"]
    assert not (assistant_api.WORKSPACES / "demo" / "made.txt").exists()


def test_background_commands_are_tracked_and_stopped(origin):
    api = Api(origin, [
        [use("checkout")],
        [use("run_command", command="echo serving; sleep 60", background=True)],
        [use("process_output", process_id="p1"), use("open_url", url="http://localhost:8000/"), use("open_url", url="https://evil.example/")],
        [{"text": "Up."}],
    ])
    opened = []
    assistant_api.webbrowser.open = opened.append
    api.assistant_chat = api._assistant_chat("demo")
    api.assistant_chat.allow_all = True
    api.assistant_send("demo", "start it")
    finish(api, timeout=30)

    _, started, output, ok, refused = results(api)
    assert "Started as p1" in started["content"][0]["text"] and "serving" in started["content"][0]["text"]
    assert "still running" in output["content"][0]["text"]
    assert opened == ["http://localhost:8000/"] and refused["status"] == "error"
    proc = api.assistant_chat.procs["p1"]["proc"]
    assert proc.poll() is None
    api.assistant_reset("demo")
    proc.wait(timeout=5)
    assert api.assistant_open("demo")["events"] == []


def test_a_model_error_lands_in_the_chat_and_the_next_message_still_sends(origin):
    api = Api(origin, [])

    def boom(*args, **kwargs):
        raise RuntimeError("no such model")
    api._assistant_converse = boom
    api.assistant_send("demo", "hello")
    events = finish(api)
    assert events[-1]["type"] == "error" and "no such model" in events[-1]["text"]

    del api._assistant_converse
    api.script = [[{"text": "Hi."}]]
    api.assistant_send("demo", "again")
    finish(api)
    sent = api.sent[-1][2]
    assert [m["role"] for m in sent] == ["user"] and [b["text"] for b in sent[0]["content"]] == ["hello", "again"]
    with pytest.raises(ValueError):
        api.assistant_send("demo", "  ")


def test_model_setting(origin):
    api = Api(origin, [])
    assert api.assistant_open("demo")["model_id"] == "us.anthropic.claude-sonnet-5"
    assert api.assistant_set_model(" us.anthropic.claude-opus-5-5 ") == "us.anthropic.claude-opus-5-5"
    with pytest.raises(ValueError):
        api.assistant_set_model("not a model id!")
    assert api.assistant_set_model("") == "us.anthropic.claude-sonnet-5"      # back to the default


def test_drafting_an_issue_from_a_description(origin):
    api = Api(origin, [])
    seen = {}

    def complete(model_id, system, messages, tools, tool_name):
        seen.update(system=system, text=messages[0]["content"][0]["text"], tool=tool_name)
        return {"title": "  Add a pause\nbutton ", "body": "Pause with P.\n\n- [ ] P toggles pause", "kind": "task"}
    api._assistant_complete = complete
    draft = api.assistant_draft_issue("demo", " let me pause the game ")
    assert draft == {"title": "Add a pause button", "body": "Pause with P.\n\n- [ ] P toggles pause", "kind": "task",
                     "model_id": "us.anthropic.claude-sonnet-5"}
    assert seen["text"] == "let me pause the game" and seen["tool"] == "draft_issue"
    assert "- Tetris" in seen["system"]                       # what's already filed, so it isn't duplicated
    with pytest.raises(ValueError):
        api.assistant_draft_issue("demo", "  ")
    api._assistant_complete = lambda *a: {"title": "", "body": "x", "kind": "prd"}
    with pytest.raises(RuntimeError, match="draft"):
        api.assistant_draft_issue("demo", "something")


def test_the_chat_files_an_issue_only_after_confirmation(origin):
    api = Api(origin, [
        [use("create_issue", title="Add a pause button", body="Pause with P.", kind="task")],
        [use("create_issue", title="Add sound", body="Beep on line clear.")],
        [{"text": "Filed."}],
    ])
    filed = []
    api.factory_create_issue = lambda pid, title, body, prd, queue: filed.append((pid, title, body, prd, queue)) or {"item_id": "9", "url": "https://github.com/acme/web/issues/9"}
    api._assistant_chat("demo").allow_all = True               # "run everything" covers commands, not filing work
    api.assistant_send("demo", "add a pause button and sound")

    def pending(skip=""):
        deadline = time.time() + 20
        while time.time() < deadline:
            waiting = [e for e in api.assistant_poll("demo")["events"] if e["type"] == "tool" and e["state"] == "pending" and e["id"] != skip]
            if waiting:
                return waiting[0]
            time.sleep(0.02)
        raise AssertionError("nothing asked for confirmation")

    first = pending()
    assert (first["ask"]["heading"], first["ask"]["markdown"], first["ask"]["always"]) == ("Add a pause button", "Pause with P.", False) and filed == []
    api.assistant_approve("demo", first["id"], "once")
    second = pending(skip=first["id"])
    api.assistant_approve("demo", second["id"], "deny")
    finish(api)
    assert filed == [("demo", "Add a pause button", "Pause with P.", False, True)]
    ok, declined = results(api)
    assert "Filed issue 9" in ok["content"][0]["text"] and declined["status"] == "error"


def test_an_item_chat_knows_its_item_and_can_resolve_a_conflict(origin, tmp_path):
    # main moves on in a way that conflicts with the item's branch.
    work = tmp_path / "work"
    (work / "src").mkdir(exist_ok=True)
    (work / "src" / "game.js").write_text("const ROWS = 24;\n")
    git(work, "add", ".")
    git(work, "commit", "-qm", "Taller board")
    git(work, "push", "-q", str(tmp_path / "origin.git"), "main")

    api = Api(origin, [
        [use("checkout", branch="factory/1-tetris")],
        [use("run_command", command="git merge origin/main || true")],
        [use("push", commit_message="too early")],
        [use("write_file", path="src/game.js", content="const ROWS = 24;\nfunction drop() { return ROWS; }\n")],
        [use("push", commit_message="Merge main into factory/1-tetris")],
        [{"text": "Resolved."}],
    ])
    api.factory_item = lambda pid, item_id: {"item_id": item_id, "title": "Tetris", "kind": "task", "status": "IN_REVIEW", "branch": "factory/1-tetris",
                                             "pr_number": 7, "pr_url": "https://github.com/acme/web/pull/7", "body": "Build it."}
    chat = api._assistant_chat("demo", "1")
    chat.allow_all = True                                   # commands, but pushing still asks
    api.assistant_send("demo", "resolve the merge conflict", "1")

    deadline = time.time() + 30
    while True:
        assert time.time() < deadline, "the push never asked for confirmation"
        waiting = [e for e in api.assistant_poll("demo", 0, "1")["events"] if e["type"] == "tool" and e["state"] == "pending"]
        if waiting:
            break
        time.sleep(0.02)
    assert waiting[0]["name"] == "push" and waiting[0]["ask"]["title"] == "Commit and push to factory/1-tetris on GitHub?"
    api.assistant_approve("demo", waiting[0]["id"], "once", "1")
    while api.assistant_poll("demo", 0, "1")["running"]:
        assert time.time() < deadline
        time.sleep(0.02)

    system = api.sent[0][1]
    assert "about one work item" in system and "Pull request: #7" in system and "Branch: factory/1-tetris" in system
    _, merged, early, wrote, pushed = results(api)
    assert "CONFLICT" in merged["content"][0]["text"]
    assert early["status"] == "error" and "unresolved merge conflicts" in early["content"][0]["text"]
    assert "Pushed factory/1-tetris" in pushed["content"][0]["text"]
    bare = tmp_path / "origin.git"
    shown = subprocess.run(["git", "show", "factory/1-tetris:src/game.js"], cwd=bare, capture_output=True, text=True).stdout
    assert shown == "const ROWS = 24;\nfunction drop() { return ROWS; }\n"
    parents = subprocess.run(["git", "log", "-1", "--format=%p", "factory/1-tetris"], cwd=bare, capture_output=True, text=True).stdout.split()
    assert len(parents) == 2                                                  # a real merge commit

    # The project's own chat is a separate conversation, and the base branch can't be pushed.
    assert api.assistant_open("demo")["events"] == [] and api.assistant_open("demo", "1")["events"]
    api.script = [[use("checkout")], [use("push")], [{"text": "No."}]]
    api.assistant_send("demo", "push main")
    finish(api)
    assert "can't be pushed" in results(api)[-1]["content"][0]["text"]


class SlowBedrock:
    """A model that announces a tool call and then says nothing for a long time, the way
    Bedrock does while a long tool input is being composed."""

    def __init__(self, release):
        self.release = release

    def converse_stream(self, **kwargs):
        release = self.release

        class Stream:
            """Like botocore's: closing it waits for whoever is in the middle of a read."""
            def __iter__(self):
                return stream()

            def close(self):
                release.wait(30)

        def stream():
            yield {"contentBlockStart": {"start": {"toolUse": {"toolUseId": "t1", "name": "write_file"}}}}
            self.release.wait(30)
            yield {"contentBlockDelta": {"delta": {"toolUse": {"input": '{"path": "a.txt", "content": "x"}'}}}}
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "tool_use"}}
        return {"stream": Stream()}


class RealStreamApi(Api):
    _assistant_converse = AssistantApi._assistant_converse


def test_stop_interrupts_a_model_that_has_gone_quiet(origin, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(assistant_api.boto3, "client", lambda *a, **k: SlowBedrock(release))
    api = RealStreamApi(origin, [])
    try:
        api.assistant_send("demo", "rewrite everything")
        chat = api._assistant_chat("demo")
        deadline = time.time() + 5
        while time.time() < deadline and not any(e["type"] == "tool" for e in chat.events):
            time.sleep(0.02)
        assert [e["state"] for e in chat.events if e["type"] == "tool"] == ["running"]   # shown before the call has arrived

        started = time.time()
        api.assistant_stop("demo")
        while chat.running and time.time() - started < 5:
            time.sleep(0.02)
        assert not chat.running and time.time() - started < 1.5
        assert [e["state"] for e in chat.events if e["type"] == "tool"] == ["stopped"]
        assert chat.events[-1]["text"] == "Stopped."
        assert all("toolUse" not in b for m in chat.messages for b in m["content"])     # history is still sendable
    finally:
        release.set()


def test_a_cut_off_tool_call_is_reported_instead_of_run(origin):
    cut_off = {"toolUse": {"toolUseId": "t-cut", "name": "write_file", "input": {"_truncated": True}}}
    api = Api(origin, [[cut_off]] * 6)
    api.assistant_send("demo", "write a very long file")
    events = finish(api)
    assert "cut off" in results(api)[0]["content"][0]["text"] and results(api)[0]["status"] == "error"
    # The same failure over and over ends the turn instead of running to the step limit.
    assert len([e for e in events if e["type"] == "tool"]) == assistant_api.MAX_FAILED_ROUNDS
    assert events[-1]["type"] == "note" and "all failed" in events[-1]["text"]

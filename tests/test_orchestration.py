"""Tracker sync, dispatch, reaping, and pull-request feedback."""

import pytest

from factory import board, dispatch, planner, store, sync


class Sandboxes:
    """Stands in for AgentCore: records which sessions were started."""

    def __init__(self, fail=False):
        self.started, self.fail = [], fail

    def __call__(self, session_id, payload):
        if self.fail:
            raise RuntimeError("no capacity")
        self.started.append(payload)


def _projects():
    return {p["id"]: p for p in store.list_projects()}


def test_sync_queues_labelled_issues_and_tracks_closure(project, tracker):
    tracker.add(1, "Add login", "Depends on #2", priority=2)
    tracker.add(2, "Add users table", labels=["factory", "prd"])
    tracker.add(3, "Unrelated", labels=["bug"])
    assert sync.sync_project(project)["new"] == 2
    one, two = store.get_item("demo", "1"), store.get_item("demo", "2")
    assert (one["status"], one["deps"], one["priority"], one["kind"]) == (store.READY, ["2"], 2, "task")
    assert two["kind"] == "prd" and store.get_item("demo", "3") is None

    assert sync.sync_project(project)["new"] == 0                 # idempotent
    tracker.issues["2"].open = False
    tracker.issues["1"].labels.remove("factory")
    counts = sync.sync_project(project)
    assert counts["done"] == 1 and counts["cancelled"] == 1
    tracker.issues["1"].labels.append("factory")
    assert sync.sync_project(project)["requeued"] == 1
    assert store.get_item("demo", "1")["status"] == store.READY


def test_dispatch_honours_dependencies_and_the_agent_limit(project, tracker):
    tracker.add(1, "first")
    tracker.add(2, "needs first", "Blocked by #1")
    tracker.add(3, "third")
    tracker.add(4, "fourth")
    sync.sync_project(project)
    sandboxes = Sandboxes()

    assert dispatch.dispatch(_projects(), start=sandboxes) == 2   # max_agents = 2
    started = [p["item"]["item_id"] for p in sandboxes.started]
    assert started == ["1", "3"]                                  # 2 is blocked, 4 has no free slot
    payload = sandboxes.started[0]
    item = store.get_item("demo", "1")
    assert item["status"] == store.CLAIMED and payload["lock"] == {"owner": item["lock_owner"], "fence": 1, "slot": 0}
    assert board.IN_PROGRESS in tracker.issues["1"].labels
    assert dispatch.dispatch(_projects(), start=sandboxes) == 0   # nothing new while both slots are busy

    # Agent 1 finishes and its PR merges: the dependent task becomes eligible.
    store.update_locked("demo", "1", item["lock_owner"], 1, status=store.IN_REVIEW, release=True, pr_number=11)
    store.release_slot("demo", 0, item["lock_owner"])
    store.link_pr("demo", 11, "1")
    assert dispatch.dispatch(_projects(), start=sandboxes) == 1   # 4 takes the free slot; 2 still waits on the merge
    assert sandboxes.started[-1]["item"]["item_id"] == "4"
    sync.process_event(project, {"kind": "pr_closed", "pr_number": 11, "merged": True})
    assert store.get_item("demo", "1")["status"] == store.DONE
    four = store.get_item("demo", "4")
    store.update_locked("demo", "4", four["lock_owner"], 1, status=store.IN_REVIEW, release=True)
    store.release_slot("demo", 0, four["lock_owner"])
    assert dispatch.dispatch(_projects(), start=sandboxes) == 1
    assert sandboxes.started[-1]["item"]["item_id"] == "2"


def test_a_sandbox_that_fails_to_start_puts_the_item_back(project, tracker):
    tracker.add(1)
    sync.sync_project(project)
    assert dispatch.dispatch(_projects(), start=Sandboxes(fail=True)) == 0
    item = store.get_item("demo", "1")
    assert item["status"] == store.READY and "lock_owner" not in item and "no capacity" in item["error"]
    assert store.busy_slots("demo") == 0
    assert dispatch.dispatch(_projects(), start=Sandboxes()) == 1  # and it can be picked up again


def test_paused_projects_and_the_global_pause_start_nothing(project, tracker, monkeypatch):
    monkeypatch.setattr(dispatch, "start_agent", Sandboxes())
    tracker.add(1)
    store.set_paused(True)
    assert dispatch.tick().get("paused") is True and store.get_item("demo", "1") is None
    store.set_paused(False)
    store.update_project("demo", paused=True)
    assert dispatch.tick()["started"] == 0
    store.update_project("demo", paused=False)
    result = dispatch.tick()
    assert result["synced"] == 1 and result["started"] == 1


def test_dead_agents_are_reaped_then_given_up_on(project, tracker):
    tracker.add(1)
    sync.sync_project(project)
    for attempt in (1, 2, 3):                                     # max_attempts defaults to 3
        claimed = store.claim_item("demo", "1", f"s{attempt}", ttl=-5)
        assert claimed["attempts"] == attempt
        assert dispatch.reap(_projects()) == 1
    item = store.get_item("demo", "1")
    assert item["status"] == store.FAILED and board.FAILED in tracker.issues["1"].labels
    assert set(store.finished_sessions()) == {"s1", "s2", "s3"}   # their sandboxes get shut down
    stopped = []
    assert dispatch.cleanup_sessions(stop=stopped.append) == 3 and store.finished_sessions() == []

    sync.process_event(project, {"kind": "command", "command": "retry", "number": 1, "is_pr": False, "user": "dana"})
    assert store.get_item("demo", "1")["status"] == store.READY and store.get_item("demo", "1")["attempts"] == 0


def test_review_and_ci_feedback_send_the_item_back_for_rework(project, tracker, monkeypatch):
    class Host:
        def review_feedback(self, pr, review_id):
            return "- app.py:3: handle the empty case"

        def failed_checks(self, sha):
            return "- unit: failure"

    monkeypatch.setattr(sync, "code_host", lambda p: Host())
    tracker.add(1)
    sync.sync_project(project)
    claimed = store.claim_item("demo", "1", "s1")
    store.update_locked("demo", "1", "s1", claimed["fence"], status=store.IN_REVIEW, release=True,
                        pr_number=5, branch="factory/1-do-a-thing")
    store.link_pr("demo", 5, "1")

    sync.process_event(project, {"kind": "review", "pr_number": 5, "review_id": 9, "user": "dana"})
    item = store.get_item("demo", "1")
    assert item["status"] == store.READY and item["rework_count"] == 1
    assert item["rework"]["branch"] == "factory/1-do-a-thing" and "empty case" in item["rework"]["feedback"]

    sandboxes = Sandboxes()
    dispatch.dispatch(_projects(), start=sandboxes)
    assert sandboxes.started[0]["item"]["rework"]["source"] == "review by dana"

    # Rework is capped so a PR can't bounce between CI and agents forever.
    for round_number in range(2, 5):
        held = store.get_item("demo", "1")
        store.update_locked("demo", "1", held["lock_owner"], held["fence"], status=store.IN_REVIEW, release=True)
        sync.process_event(project, {"kind": "ci_failed", "pr_numbers": [5], "sha": "abc"})
        if round_number <= 3:
            store.claim_item("demo", "1", f"s{round_number}")
    item = store.get_item("demo", "1")
    assert item["status"] == store.IN_REVIEW and item["rework_count"] == 3 and item["rework_exhausted"]
    assert any("won't try again" in text for _, text in tracker.comments)


def test_plan_validation_and_issue_creation(project, tracker):
    plan = [
        {"key": "api", "title": "Add endpoint", "description": "d", "acceptance_criteria": ["returns 200"], "depends_on": ["db"]},
        {"key": "db", "title": "Add table", "description": "d", "acceptance_criteria": ["migration runs"], "files": ["db.py"]},
    ]
    assert planner.validate(plan, 20) == []
    assert [t["key"] for t in planner.ordered(plan)] == ["db", "api"]
    assert "unknown key" in planner.validate([{**plan[0], "depends_on": ["nope"]}], 20)[0]
    cyclic = [{**plan[0]}, {**plan[1], "depends_on": ["api"]}]
    assert "cycle" in planner.validate(cyclic, 20)[0]
    assert "limit" in planner.validate(plan, 1)[0]
    assert planner.validate([{"key": "x"}], 20) and planner.validate("nope", 20)

    # A crash after the first issue must not duplicate it on retry.
    tracker.add(50, "PRD", labels=["factory", "prd"])
    created, saves = {}, []

    def crash_after_first(done):
        saves.append(dict(done))
        if len(saves) == 1:
            raise RuntimeError("sandbox died")

    with pytest.raises(RuntimeError):
        planner.create_issues(project, "50", plan, tracker, created, crash_after_first)
    planner.create_issues(project, "50", plan, tracker, dict(saves[0]), saves.append)
    final = saves[-1]
    assert len(tracker.issues) == 3 and set(final) == {"db", "api"}
    api = tracker.issues[final["api"]]
    assert f"Depends on #{final['db']}" in api.body and "Part of #50" in api.body and api.labels == [board.PROPOSED]

    # Proposed tasks don't run until approved; approval releases them in dependency order.
    sync.sync_project(project)
    store.update_unlocked("demo", "50", (store.READY,), status=store.PLANNED, plan_issues=final)
    assert store.get_item("demo", final["api"]) is None
    sync.process_event(project, {"kind": "command", "command": "approve", "number": 50, "is_pr": False, "user": "dana"})
    assert store.get_item("demo", final["api"])["deps"] == [final["db"]]
    sandboxes = Sandboxes()
    dispatch.dispatch({p["id"]: p for p in store.list_projects()}, start=sandboxes)
    assert [p["item"]["item_id"] for p in sandboxes.started] == [final["db"]]


def test_conflicts_are_noticed_once_and_cleared_when_the_pull_request_merges_cleanly(project, tracker, monkeypatch):
    state = {"mergeable": None, "head": "h1", "base": "b1", "calls": 0}

    class Host:
        def call(self, method, path):
            state["calls"] += 1
            assert (method, path) == ("GET", "/pulls/5")
            return {"state": "open", "mergeable": state["mergeable"], "head": {"sha": state["head"]},
                    "base": {"sha": state["base"], "ref": "main"}}, {}

    monkeypatch.setattr(sync, "code_host", lambda p: Host())
    tracker.add(1)
    sync.sync_project(project)
    assert sync.check_conflicts(project) == 0 and state["calls"] == 0     # nothing in review: GitHub isn't asked

    def in_review():
        claimed = store.claim_item("demo", "1", "s1")
        store.update_locked("demo", "1", "s1", claimed["fence"], status=store.IN_REVIEW, release=True,
                            pr_number=5, branch="factory/1-do-a-thing", rework=None)

    in_review()
    assert sync.check_conflicts(project) == 0 and "conflicted" not in store.get_item("demo", "1")   # still computing
    state["mergeable"] = True
    assert sync.check_conflicts(project) == 0

    state["mergeable"] = False
    assert sync.check_conflicts(project) == 1
    item = store.get_item("demo", "1")
    assert item["status"] == store.READY and item["conflicted"] and item["rework_count"] == 1
    assert "conflict" in [e["kind"] for e in store.list_events("demo", "1")]

    # The agent came back without fixing it (same branch tip, same base): it isn't asked again...
    in_review()
    assert sync.check_conflicts(project) == 0 and store.get_item("demo", "1")["status"] == store.IN_REVIEW
    # ...until the base branch moves again.
    state["base"] = "b2"
    assert sync.check_conflicts(project) == 1
    in_review()
    state["mergeable"], state["head"] = True, "h2"
    assert sync.check_conflicts(project) == 0
    assert "conflicted" not in store.get_item("demo", "1")

    # With automatic resolution off, the conflict is still flagged for a person.
    store.update_project("demo", resolve_conflicts=False)
    state["mergeable"], state["base"] = False, "b3"
    assert sync.check_conflicts(store.get_project("demo")) == 0
    flagged = store.get_item("demo", "1")
    assert flagged["status"] == store.IN_REVIEW and flagged["conflicted"]

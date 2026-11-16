"""The desktop app's factory API, against the mocked table."""

import pytest

from desktop.factory_api import FactoryApi
from factory import store, sync

OUTPUTS = {"WebhookUrl": "https://hooks.example/webhook/", "WebhookSecretId": "cloudagent/factory/webhook-secret",
           "TableName": "factory-test", "DashboardUrl": "https://console.example/dash"}


@pytest.fixture
def api(project, tracker, monkeypatch):
    monkeypatch.setattr(FactoryApi, "_factory", lambda self: OUTPUTS)
    return FactoryApi()


def test_overview_reports_an_undeployed_factory_instead_of_raising(table, monkeypatch):
    def missing(self):
        raise RuntimeError("The factory isn't deployed in us-west-2 yet")
    monkeypatch.setattr(FactoryApi, "_factory", missing)
    overview = FactoryApi().factory_overview()
    assert overview["connected"] is False and "isn't deployed" in overview["error"]


def test_connecting_a_project_validates_and_reports_the_tracker(api, tracker):
    tracker.add(1, "Add login")
    with pytest.raises(ValueError, match="GitHub URL"):
        api.factory_save_project({"id": "web", "repo_url": "git@github.com:acme/web.git"})
    with pytest.raises(ValueError, match="short name"):
        api.factory_save_project({"id": "My Web App", "repo_url": "https://github.com/acme/web"})
    with pytest.raises(ValueError, match="Jira tracker needs"):
        api.factory_save_project({"id": "web", "repo_url": "https://github.com/acme/web", "tracker_type": "jira"})
    with pytest.raises(ValueError, match="name=command"):
        api.factory_save_project({"id": "web", "repo_url": "https://github.com/acme/web", "checks": "make test"})
    with pytest.raises(ValueError, match="between 1 and 20"):
        api.factory_save_project({"id": "web", "repo_url": "https://github.com/acme/web", "max_agents": "99"})

    result = api.factory_save_project({
        "id": "web", "repo_url": "https://github.com/acme/web/", "max_agents": "4", "new": True,
        "checks": "lint=ruff check .\ntest = make test", "setup": "make deps\n", "auto_approve_plans": True})
    assert result["created"] and result["waiting"] == 1 and result["webhook"] is None
    web = store.get_project("web")
    assert web["repo_url"] == "https://github.com/acme/web" and web["max_agents"] == 4 and web["auto_approve_plans"] is True
    assert web["checks"] == [{"name": "lint", "command": "ruff check ."}, {"name": "test", "command": "make test"}]
    assert web["setup"] == ["make deps"]

    with pytest.raises(ValueError, match="already exists"):
        api.factory_save_project({"id": "web", "repo_url": "https://github.com/acme/web", "new": True})
    # Editing keeps what the form doesn't send and clears what it empties.
    api.factory_save_project({"id": "web", "repo_url": "https://github.com/acme/web", "checks": "", "review": False})
    web = store.get_project("web")
    assert "checks" not in web and web["review"] is False and web["max_agents"] == 4


def test_board_shows_queue_state_and_what_blocks_it(api, tracker):
    tracker.add(1, "Add login", "Depends on #2")
    tracker.add(2, "Add users table")
    sync.sync_project(store.get_project("demo"))
    store.claim_item("demo", "2", "session-1")
    store.acquire_slot("demo", 2, "session-1")

    overview = api.factory_overview()
    demo = overview["projects"][0]
    assert overview["connected"] and not overview["paused"]
    assert (demo["busy"], demo["max_agents"], demo["counts"]["READY"], demo["counts"]["CLAIMED"]) == (1, 2, 1, 1)
    assert [w["item_id"] for w in overview["working"]] == ["2"]

    board = api.factory_board("demo")
    by_id = {i["item_id"]: i for i in board["items"]}
    assert by_id["1"]["blocked_by"] == ["2"] and by_id["2"]["status"] == "CLAIMED"
    assert isinstance(by_id["1"]["created_at"], (int, float)) and "body" not in by_id["1"]

    item = api.factory_item("demo", "1")
    assert item["body"] == "Depends on #2" and item["deps_detail"][0]["title"] == "Add users table"
    assert item["events"][0]["kind"] == "queued" and item["artifacts"] == []
    assert api.factory_activity("demo")[0]["title"] in ("Add login", "Add users table")
    with pytest.raises(KeyError):
        api.factory_item("demo", "404")


def test_filing_and_steering_items(api, tracker):
    made = api.factory_create_issue("demo", "  Checkout PRD ", "Let people pay.", prd=True)
    issue = tracker.issues[made["item_id"]]
    assert issue.title == "Checkout PRD" and issue.labels == ["factory", "prd"]
    assert store.get_item("demo", made["item_id"])["kind"] == "prd"       # queued without waiting for a poll
    with pytest.raises(ValueError):
        api.factory_create_issue("demo", "   ")

    task = api.factory_create_issue("demo", "Fix typo")["item_id"]
    with pytest.raises(RuntimeError, match="failed or cancelled"):
        api.factory_retry("demo", task)
    api.factory_cancel("demo", task)
    assert store.get_item("demo", task)["status"] == store.CANCELLED
    # Cancelling takes the issue back from the agents: still open, no trigger label,
    # so a sync leaves it cancelled and it shows in the backlog again.
    assert tracker.issues[task].open and "factory" not in tracker.issues[task].labels
    sync.sync_project(store.get_project("demo"), tracker)
    assert store.get_item("demo", task)["status"] == store.CANCELLED
    tracker.list_backlog = lambda label, limit=100: [i for i in tracker.issues.values() if i.open and label not in i.labels]
    assert task in [i["id"] for i in api.factory_backlog("demo", True)["issues"]]
    api.factory_hand_off("demo", task)
    assert store.get_item("demo", task)["status"] == store.READY and "factory" in tracker.issues[task].labels
    api.factory_cancel("demo", task)
    api.factory_retry("demo", task)
    assert store.get_item("demo", task)["status"] == store.READY and "factory" in tracker.issues[task].labels
    sync.sync_project(store.get_project("demo"), tracker)
    assert store.get_item("demo", task)["status"] == store.READY

    with pytest.raises(RuntimeError, match="in review"):
        api.factory_fix("demo", task, "use tabs")
    store.update_unlocked("demo", task, (store.READY,), status=store.IN_REVIEW, branch="factory/x", pr_number=7)
    with pytest.raises(ValueError):
        api.factory_fix("demo", task, "  ")
    api.factory_fix("demo", task, "use tabs")
    reworked = store.get_item("demo", task)
    assert reworked["status"] == store.READY and reworked["rework"]["feedback"] == "use tabs"
    assert api.factory_item("demo", task)["rework"] == {"source": "desktop app", "feedback": "use tabs"}

    with pytest.raises(RuntimeError, match="planned PRD"):
        api.factory_approve("demo", task)


def test_pausing_and_removing(api, tracker):
    api.factory_pause("demo", True)
    assert api.factory_overview()["projects"][0]["paused"] is True
    api.factory_pause(None, True)
    assert api.factory_overview()["paused"] is True
    api.factory_pause(None, False)
    api.factory_pause("demo", False)

    tracker.add(3, "Busy")
    sync.sync_project(store.get_project("demo"))
    store.claim_item("demo", "3", "session-1")
    with pytest.raises(RuntimeError, match="1 agent"):
        api.factory_remove_project("demo")
    api.factory_remove_project("demo", True)
    assert store.get_project("demo") is None
    with pytest.raises(KeyError):
        api.factory_board("demo")


def test_artifact_keys_are_confined_to_the_item(api):
    with pytest.raises(ValueError):
        api.factory_artifact("demo", "1", "runs/other/9/attempt-1/transcript.json")
    with pytest.raises(ValueError):
        api.factory_artifact("demo", "1", "runs/demo/1/../../other/secret")


def test_backlog_lists_unlabelled_issues_and_hands_them_off(api, tracker, monkeypatch):
    tracker.list_backlog = lambda label, limit=100: [i for i in tracker.issues.values() if i.open and label not in i.labels]
    monkeypatch.setattr(FactoryApi, "_factory_backlogs", {})
    tracker.add(1, "Queued already")
    tracker.add(2, "Someday", "Tidy   the\nlogs", labels=())
    tracker.add(3, "Proposed by a plan", labels=("factory:proposed",))
    saved = api.factory_create_issue("demo", "Big feature", "Spec", prd=True, queue=False)
    assert saved["queued"] is False and store.get_item("demo", saved["item_id"]) is None
    assert tracker.issues[saved["item_id"]].labels == ["prd"]

    backlog = api.factory_backlog("demo")
    assert backlog["supported"] and [i["id"] for i in backlog["issues"]] == ["2", saved["item_id"]]
    assert backlog["issues"][0]["excerpt"] == "Tidy the logs" and backlog["issues"][1]["prd"] is True

    api.factory_hand_off("demo", "2")
    assert "factory" in tracker.issues["2"].labels and store.get_item("demo", "2")["status"] == store.READY
    assert [i["id"] for i in api.factory_backlog("demo")["issues"]] == [saved["item_id"]]     # cache was dropped
    api.factory_hand_off("demo", saved["item_id"])
    assert store.get_item("demo", saved["item_id"])["kind"] == "prd"
    with pytest.raises(KeyError):
        api.factory_hand_off("demo", "999")


def test_backlog_is_unsupported_for_trackers_that_cannot_list(api, monkeypatch):
    monkeypatch.setattr(FactoryApi, "_factory_backlogs", {})
    assert api.factory_backlog("demo") == {"supported": False, "issues": []}


def test_connecting_with_a_new_repo_creates_it_only_after_validation(api, monkeypatch):
    made = []

    def create(self, owner, name, description, private):
        made.append((owner, name, private))
        return {"url": f"https://github.com/{owner}/{name}", "full_name": f"{owner}/{name}", "default_branch": "trunk", "private": private}
    monkeypatch.setattr(FactoryApi, "_create_repo", create)
    form = {"id": "shop", "new": True, "repo_mode": "new", "repo_owner": "acme", "repo_name": "shop", "repo_private": True}
    with pytest.raises(ValueError, match="owner and a name"):
        api.factory_save_project({**form, "repo_name": "bad name!"})
    with pytest.raises(ValueError, match="between 1 and 20"):
        api.factory_save_project({**form, "max_agents": "0"})
    assert made == []
    result = api.factory_save_project(form)
    assert made == [("acme", "shop", True)] and result["repo_created"]["full_name"] == "acme/shop"
    shop = store.get_project("shop")
    assert shop["repo_url"] == "https://github.com/acme/shop" and shop["base_branch"] == "trunk"


def test_closing_an_issue_drops_it_for_good(api, tracker, monkeypatch):
    calls = []
    monkeypatch.setattr("desktop.factory_api.GitHub", lambda repo, token: type("G", (), {"call": lambda self, *a: calls.append(a)})())
    monkeypatch.setattr("desktop.factory_api.secrets.github_token", lambda project=None: "t")
    task = api.factory_create_issue("demo", "Not wanted after all")["item_id"]
    store.update_unlocked("demo", task, (store.READY,), status=store.IN_REVIEW, branch="factory/x", pr_number=7)

    done = api.factory_close_issue("demo", task, True)
    assert done == {"closed": True, "pr_closed": True, "pr_error": ""}
    assert calls == [("PATCH", "/pulls/7", {"state": "closed"})]
    assert not tracker.issues[task].open and "factory" not in tracker.issues[task].labels
    assert store.get_item("demo", task)["status"] == store.CANCELLED
    # A sync leaves it alone: not queued again, and not counted as finished work.
    sync.sync_project(store.get_project("demo"), tracker)
    assert store.get_item("demo", task)["status"] == store.CANCELLED

    # A backlog issue the factory never tracked closes too; one an agent holds does not.
    someday = tracker.add(900, "Someday", labels=())
    api.factory_close_issue("demo", someday.id)
    assert not someday.open and store.get_item("demo", someday.id) is None
    busy = api.factory_create_issue("demo", "In flight")["item_id"]
    store.update_unlocked("demo", busy, (store.READY,), status=store.RUNNING)
    with pytest.raises(RuntimeError, match="working on that item"):
        api.factory_close_issue("demo", busy)
    assert tracker.issues[busy].open


def test_related_repositories_are_validated_and_suggested_from_the_code(api, tracker, monkeypatch):
    import base64
    readable = {"acme/api", "acme/tokens", "acme/demo"}
    files = {"package.json": '{"dependencies": {"tokens": "git+https://github.com/acme/tokens.git", "react": "github.com/facebook/react"}}'}

    class Hub:
        def __init__(self, repo, token):
            self.repo = repo

        def call(self, method, path, body=None, absolute=False):
            if path.startswith("/contents/"):
                name = path.removeprefix("/contents/")
                if name not in files:
                    raise RuntimeError("404")
                return {"content": base64.b64encode(files[name].encode()).decode()}, {}
            if self.repo not in readable:
                raise factory_api.http.HttpError(404, "Not Found", "https://api.github.com")
            return {}, {}

        def pages(self, path, limit=1000, absolute=False):
            return [{"html_url": f"https://github.com/{n}", "full_name": n, "description": f"about {n}", "private": True}
                    for n in sorted(readable)]

    from desktop import factory_api
    monkeypatch.setattr(factory_api, "GitHub", Hub)
    monkeypatch.setattr(factory_api.secrets, "github_token", lambda project=None: "t")
    store.update_project("demo", repo_url="https://github.com/acme/demo")
    form = {"id": "demo", "repo_url": "https://github.com/acme/demo", "tracker_type": "github"}

    saved = api.factory_save_project({**form, "related_repos": [
        {"url": "acme/api", "note": "  The REST   API "}, {"url": "https://github.com/acme/api.git"}, {"url": "acme/demo"}]})
    assert saved["project"]["related_repos"] == [{"url": "https://github.com/acme/api", "note": "The REST API"}]
    with pytest.raises(ValueError, match="can't read acme/secret"):
        api.factory_save_project({**form, "related_repos": [{"url": "acme/secret"}]})
    # A form that doesn't mention the list (the connect form) leaves it alone.
    assert api.factory_save_project(form)["project"]["related_repos"] == [{"url": "https://github.com/acme/api", "note": "The REST API"}]

    found = api.factory_related_repos("demo")
    assert [c["name"] for c in found["candidates"]] == ["acme/api", "acme/tokens"]          # not the project's own repo
    assert [(s["name"], s["reason"]) for s in found["suggested"]] == [("acme/tokens", "referenced in package.json")]

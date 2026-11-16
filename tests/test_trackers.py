"""Tracker adapters and the webhook entrypoint."""

import hashlib
import hmac
import json

import pytest

from factory import handlers, http, secrets, store
from factory.trackers import base, for_project, github, jira, linear


def test_dependencies_and_priority_are_read_from_issue_text():
    assert base.parse_deps("Intro\nDepends on #12, #14 and ENG-7.\nblocked by: #12\nSee #99") == ["12", "14", "ENG-7"]
    assert base.parse_deps("no deps here") == []
    assert base.priority_from_labels(["bug", "priority:high"]) == 2 and base.priority_from_labels(["P0"]) == 0
    assert base.priority_from_labels(["bug"]) is None


def _github(monkeypatch, responses):
    calls = []

    def fake(method, url, headers=None, body=None, timeout=20):
        calls.append((method, url.replace("https://api.github.com", ""), body))
        return responses.pop(0)

    monkeypatch.setattr(http, "request", fake)
    monkeypatch.setattr(secrets, "github_token", lambda project=None: "t0ken")
    return for_project({"id": "demo", "repo_url": "https://github.com/acme/demo.git", "tracker": {"type": "github"}}), calls


def test_github_lists_issues_across_pages_and_skips_pull_requests(monkeypatch):
    raw = lambda n, **extra: {"number": n, "title": f"T{n}", "body": None, "html_url": f"u/{n}", "state": "open",  # noqa: E731
                              "labels": [{"name": "factory"}, {"name": "p1"}], **extra}
    tracker, calls = _github(monkeypatch, [
        ([raw(1), raw(2, pull_request={})], {"Link": '<https://api.github.com/next?page=2>; rel="next"'}),
        ([raw(3)], {}),
    ])
    issues = tracker.list_issues("factory")
    assert [(i.id, i.body, i.priority, i.open) for i in issues] == [("1", "", 2, True), ("3", "", 2, True)]
    assert calls[0][1].startswith("/repos/acme/demo/issues?state=open&labels=factory") and calls[1][1] == "/next?page=2"
    assert tracker.ref("5") == "#5" and tracker.closing_note("5", "u") == "Closes #5"


def test_github_writes_comments_labels_and_sub_issues(monkeypatch):
    tracker, calls = _github(monkeypatch, [(None, {}), (None, {}), ({"number": 8, "id": 555, "state": "open"}, {}), (None, {})])
    tracker.comment("4", "hello")
    tracker.add_label("4", "factory:in-progress")
    created = tracker.create_issue("Sub", "body", ["factory:proposed"], parent_id="4")
    assert created.id == "8"
    assert [c[:2] for c in calls] == [
        ("POST", "/repos/acme/demo/issues/4/comments"), ("POST", "/repos/acme/demo/issues/4/labels"),
        ("POST", "/repos/acme/demo/issues"), ("POST", "/repos/acme/demo/issues/4/sub_issues")]
    assert calls[3][2] == {"sub_issue_id": 555}


def test_only_actionable_github_events_from_trusted_people_get_through():
    n = github.normalize_webhook
    assert n("issues", {"action": "labeled", "issue": {"number": 3}}) == {"kind": "issue_changed", "issue_id": "3"}
    comment = {"action": "created", "issue": {"number": 3, "pull_request": {}},
               "comment": {"body": "/factory fix use a dict", "author_association": "MEMBER", "user": {"login": "dana"}}}
    assert n("issue_comment", comment) == {"kind": "command", "command": "fix use a dict", "number": 3, "is_pr": True, "user": "dana"}
    comment["comment"]["author_association"] = "NONE"                 # a drive-by commenter can't steer agents
    assert n("issue_comment", comment) is None
    assert n("pull_request", {"action": "closed", "pull_request": {"number": 9, "merged": True}}) == \
        {"kind": "pr_closed", "pr_number": 9, "merged": True}
    review = {"action": "submitted", "pull_request": {"number": 9}, "review": {"id": 1, "state": "approved", "user": {"login": "d"}}}
    assert n("pull_request_review", review) is None
    review["review"]["state"] = "changes_requested"
    assert n("pull_request_review", review)["kind"] == "review"
    suite = {"action": "completed", "check_suite": {"conclusion": "failure", "head_sha": "abc", "pull_requests": [{"number": 9}]}}
    assert n("check_suite", suite) == {"kind": "ci_failed", "pr_numbers": [9], "sha": "abc"}
    suite["check_suite"]["conclusion"] = "success"
    assert n("check_suite", suite) is None and n("push", {}) is None


def test_jira_rich_text_round_trips_and_config_is_validated():
    doc = jira.text_to_adf("First line\nsecond line\n\nDepends on ENG-3")
    assert jira.adf_to_text(doc).strip() == "First line\nsecond line\nDepends on ENG-3"
    nested = {"type": "doc", "content": [{"type": "bulletList", "content": [
        {"type": "listItem", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "one"}]}]}]},
        {"type": "codeBlock", "content": [{"type": "text", "text": "x = 1"}]}]}
    assert jira.adf_to_text(nested) == "- one\n```\nx = 1\n```\n"
    with pytest.raises(ValueError):
        jira.JiraTracker({"tracker": {"type": "jira", "base_url": "http://insecure", "project_key": "ENG"}}, {})
    with pytest.raises(ValueError):
        linear.LinearTracker({"tracker": {"type": "linear"}}, {})
    with pytest.raises(ValueError):
        for_project({"tracker": {"type": "trello"}})


def test_jira_search_maps_fields(monkeypatch):
    seen = []

    def fake(method, url, headers=None, body=None, timeout=20):
        seen.append((method, url, body))
        return {"issues": [{"key": "ENG-5", "fields": {
            "summary": "Fix it", "description": jira.text_to_adf("Blocked by ENG-4"), "labels": ["factory"],
            "status": {"statusCategory": {"key": "indeterminate"}}, "priority": {"name": "Highest"}}}]}, {}

    monkeypatch.setattr(http, "request", fake)
    tracker = jira.JiraTracker({"tracker": {"base_url": "https://acme.atlassian.net/", "project_key": "ENG"}},
                               {"email": "bot@acme.com", "token": "x"})
    issue = tracker.list_issues("factory")[0]
    assert (issue.id, issue.priority, issue.open, issue.url) == ("ENG-5", 0, True, "https://acme.atlassian.net/browse/ENG-5")
    assert base.parse_deps(issue.body) == ["ENG-4"]
    assert seen[0][1] == "https://acme.atlassian.net/rest/api/3/search/jql" and 'labels = "factory"' in seen[0][2]["jql"]


class _Queue:
    def __init__(self):
        self.sent = []

    def send_message(self, QueueUrl, MessageBody):
        self.sent.append(json.loads(MessageBody))


def _signed(body: dict, secret="s3cret", project="demo", event="issues", header="x-hub-signature-256"):
    raw = json.dumps(body)
    signature = "sha256=" + hmac.new(secret.encode(), raw.encode(), hashlib.sha256).hexdigest()
    headers = {header: signature, **({"X-GitHub-Event": event} if event else {})}
    return {"headers": headers, "body": raw, "pathParameters": {"project": project}}


def test_webhook_rejects_unsigned_requests_and_queues_signed_ones(project, monkeypatch):
    queue = _Queue()
    monkeypatch.setattr(handlers, "_sqs", queue)
    monkeypatch.setattr(secrets, "get", lambda secret_id: "s3cret")
    monkeypatch.setenv("WEBHOOK_SECRET_ID", "x")
    monkeypatch.setenv("EVENTS_QUEUE_URL", "q")
    body = {"action": "labeled", "issue": {"number": 3}}

    assert handlers.webhook(_signed(body, secret="wrong"), None)["statusCode"] == 401
    assert handlers.webhook({**_signed(body), "headers": {"X-GitHub-Event": "issues"}}, None)["statusCode"] == 401
    tampered = {**_signed(body), "body": json.dumps({**body, "issue": {"number": 4}})}
    assert handlers.webhook(tampered, None)["statusCode"] == 401
    assert handlers.webhook(_signed(body, project="nope"), None)["statusCode"] == 404
    assert queue.sent == []

    assert handlers.webhook(_signed(body), None)["statusCode"] == 202
    assert handlers.webhook(_signed({"zen": "hi"}, event="ping"), None)["statusCode"] == 200
    assert json.loads(handlers.webhook(_signed({}, event="push"), None)["body"])["message"] == "ignored"
    # Linear / Jira: a signed delivery just means "re-sync this project".
    assert handlers.webhook(_signed({"any": 1}, event=None, header="linear-signature"), None)["statusCode"] == 202
    assert queue.sent == [{"project_id": "demo", "event": {"kind": "issue_changed", "issue_id": "3"}},
                          {"project_id": "demo", "event": {"kind": "issue_changed"}}]


def test_queued_events_are_processed_and_failures_are_reported_for_retry(project, tracker, monkeypatch):
    from factory import dispatch
    monkeypatch.setattr(dispatch, "start_agent", lambda session_id, payload: None)
    tracker.add(3, "Ship it")
    good = {"messageId": "a", "body": json.dumps({"project_id": "demo", "event": {"kind": "issue_changed"}})}
    bad = {"messageId": "b", "body": "not json"}
    result = handlers.events({"Records": [good, bad]}, None)
    assert result == {"batchItemFailures": [{"itemIdentifier": "b"}]}
    assert store.get_item("demo", "3")["status"] == store.CLAIMED     # synced, then dispatched in the same invocation

"""Bring tracker state into the factory: issues become work items, and
things that happen to a pull request (merge, review, CI) move its item.

Nothing here touches an item an agent is holding. Every status change goes
through store.update_unlocked, which only applies when the item is in an
expected status and carries no live lock.
"""

import time

from . import board, metrics, secrets, store, trackers
from .config import project_setting
from .trackers.github import GitHub, repo_from_url


def issue_fields(project: dict, issue: trackers.Issue) -> dict:
    return {
        "title": issue.title, "body": issue.body, "url": issue.url, "labels": issue.labels,
        "deps": trackers.parse_deps(issue.body),
        "priority": 5 if issue.priority is None else issue.priority,
        "kind": "prd" if project_setting(project, "prd_label") in issue.labels else "task",
    }


def cancel(project: dict, item_id: str, message: str) -> bool:
    """Take an item back from the agents. The issue stays open but loses the trigger
    label (and any factory state label), so it is an ordinary backlog issue again.
    Leaving the trigger label on would make the next sync read it as "wanted again"
    and queue it straight back. False when an agent holds the item or it is finished."""
    if not store.update_unlocked(project["id"], item_id, (store.READY, store.FAILED, store.IN_REVIEW), status=store.CANCELLED):
        return False
    store.add_event(project["id"], item_id, "cancelled", message)
    board.reflect(project, item_id, None, previous=(*board.STATE_LABELS, project_setting(project, "trigger_label")))
    return True


def requeue(project: dict, item_id: str, message: str) -> bool:
    """Queue a failed or cancelled item again, putting back the trigger label a cancel removed."""
    if not store.update_unlocked(project["id"], item_id, (store.FAILED, store.CANCELLED), status=store.READY, attempts=0):
        return False
    store.add_event(project["id"], item_id, "queued", message)
    board.reflect(project, item_id, project_setting(project, "trigger_label"), previous=())
    return True


def sync_project(project: dict, tracker=None) -> dict:
    """Reconcile one project with its tracker. Returns counts for logging."""
    tracker = tracker or trackers.for_project(project)
    pid, label = project["id"], project_setting(project, "trigger_label")
    counts = {"new": 0, "done": 0, "cancelled": 0, "requeued": 0}

    seen = set()
    for issue in tracker.list_issues(label):
        seen.add(issue.id)
        before = store.upsert_item(pid, issue.id, issue_fields(project, issue))
        if before is None:
            counts["new"] += 1
            store.add_event(pid, issue.id, "queued", f"picked up from the tracker: {issue.title}")
            metrics.emit("ItemsQueued", project=pid)
        elif before.get("status") == store.CANCELLED:
            # The trigger label came back: the issue is wanted again.
            if store.update_unlocked(pid, issue.id, (store.CANCELLED,), status=store.READY, attempts=0):
                counts["requeued"] += 1
                store.add_event(pid, issue.id, "queued", "trigger label restored; queued again")

    # Items we track whose issue is no longer open-and-labelled.
    for item in store.list_items(pid):
        if item["item_id"] in seen or item["status"] in store.TERMINAL or item["status"] in store.ACTIVE:
            continue
        issue = tracker.get_issue(item["item_id"])
        if issue is None or not issue.open:
            if store.update_unlocked(pid, item["item_id"], (store.READY, store.IN_REVIEW, store.FAILED), status=store.DONE):
                counts["done"] += 1
                store.add_event(pid, item["item_id"], "done", "issue closed in the tracker")
                metrics.emit("ItemsDone", project=pid)
        elif label not in issue.labels:
            if store.update_unlocked(pid, item["item_id"], (store.READY, store.FAILED), status=store.CANCELLED):
                counts["cancelled"] += 1
                store.add_event(pid, item["item_id"], "cancelled", f"'{label}' label removed")

    store.update_project(pid, last_synced=int(time.time()))
    return counts


def code_host(project: dict) -> GitHub:
    return GitHub(repo_from_url(project["repo_url"]), secrets.github_token(project))


def open_pending_pr(project: dict, item: dict, who: str) -> dict:
    """The review gate's "yes": open the pull request an agent prepared and left
    waiting for a person (projects with approve_before_pr)."""
    pid, item_id = project["id"], item["item_id"]
    pending = item.get("pending_pr")
    if not pending or item.get("status") != store.IN_REVIEW or item.get("pr_number") or not item.get("branch"):
        raise ValueError("That item has no changes waiting for approval.")
    pr = code_host(project).open_pull_request(
        pending["title"], pending["body"], item["branch"], pending.get("base") or project_setting(project, "base_branch"))
    if not store.update_unlocked(pid, item_id, (store.IN_REVIEW,), pr_url=pr["html_url"], pr_number=pr["number"],
                                 phase="in review", removes=("pending_pr",)):
        raise RuntimeError("The item changed while the pull request was being opened. Refresh and look again.")
    store.link_pr(pid, pr["number"], item_id)
    store.add_event(pid, item_id, "published", f"pull request opened ({who}): {pr['html_url']}", pr_url=pr["html_url"])
    metrics.emit("PullRequestsOpened", project=pid)
    board.reflect(project, item_id, board.IN_REVIEW, comment=f"A pull request was opened for this: {pr['html_url']}")
    return pr


CONFLICT_FEEDBACK = (
    "This pull request no longer merges cleanly into `{base}`: other work was merged there since this branch was "
    "started, and it changes the same lines. Bring the branch up to date and resolve the conflicts:\n\n"
    "1. `git fetch origin` then `git merge origin/{base}` (merge, don't rebase: the branch is already pushed).\n"
    "2. Resolve every conflict so that BOTH changes survive: keep what `{base}` now does and re-apply what this "
    "issue asked for on top of it. Read both sides before choosing; never just take one side wholesale.\n"
    "3. Leave no conflict markers, commit the merge, and confirm with run_checks that everything still passes.")


def check_conflicts(project: dict) -> int:
    """Notice pull requests that stopped merging cleanly (another one merged first)
    and send each back to an agent to merge the base branch in. Returns how many were sent."""
    pid, sent = project["id"], 0
    waiting = [i for i in store.list_items(pid) if i["status"] == store.IN_REVIEW and i.get("pr_number")]
    if not waiting:
        return 0
    host = code_host(project)
    for item in waiting:
        item_id = item["item_id"]
        try:
            pr, _ = host.call("GET", f"/pulls/{int(item['pr_number'])}")
        except Exception as exc:  # noqa: BLE001 - one unreadable pull request must not stop the rest
            print(f"conflict check skipped for {pid}/{item_id}: {exc}")
            continue
        mergeable = pr.get("mergeable")
        if mergeable is None or pr.get("state") != "open":      # GitHub is still working it out
            continue
        if mergeable:
            if item.get("conflicted"):
                store.update_unlocked(pid, item_id, (store.IN_REVIEW,), removes=("conflicted", "conflict_key"))
                store.add_event(pid, item_id, "conflict", "the pull request merges cleanly again")
            continue
        # Act once per (branch tip, base tip): an agent that couldn't fix it isn't asked again
        # until one of them moves.
        key = f"{(pr.get('head') or {}).get('sha')}:{(pr.get('base') or {}).get('sha')}"
        if item.get("conflict_key") == key:
            continue
        base = (pr.get("base") or {}).get("ref") or project_setting(project, "base_branch")
        if not store.update_unlocked(pid, item_id, (store.IN_REVIEW,), conflicted=True, conflict_key=key):
            continue
        store.add_event(pid, item_id, "conflict", f"pull request #{item['pr_number']} conflicts with {base}")
        metrics.emit("Conflicts", project=pid)
        if project_setting(project, "resolve_conflicts") and rework(
                project, item, "merge conflict", CONFLICT_FEEDBACK.format(base=base)):
            sent += 1
    return sent


def rework(project: dict, item: dict, source: str, feedback: str) -> bool:
    """Send an item whose pull request needs changes back to the queue. The
    next agent checks out the same branch and addresses `feedback`."""
    pid, item_id = project["id"], item["item_id"]
    rounds = item.get("rework_count", 0)
    if rounds >= project_setting(project, "max_rework_rounds"):
        if not item.get("rework_exhausted"):
            store.update_unlocked(pid, item_id, (store.IN_REVIEW, store.FAILED), rework_exhausted=True)
            board.reflect(project, item_id, board.IN_REVIEW, previous=(), comment=(
                f"The factory has already reworked this pull request {rounds} times and won't try again on its own. "
                "A person should take it from here, or comment `/factory fix <instructions>` after raising "
                "`max_rework_rounds` for the project."))
        return False
    moved = store.update_unlocked(
        pid, item_id, (store.IN_REVIEW, store.FAILED), status=store.READY, attempts=0, rework_count=rounds + 1,
        rework={"source": source, "feedback": feedback[:20000], "branch": item.get("branch"),
                "pr_number": item.get("pr_number")},
    )
    if moved:
        store.add_event(pid, item_id, "rework", f"queued for rework ({source})", feedback=feedback[:1500])
        metrics.emit("ItemsReworked", project=pid)
    return moved


def _command(project: dict, event: dict) -> None:
    pid = project["id"]
    item = store.item_for_pr(pid, event["number"]) if event.get("is_pr") else store.get_item(pid, str(event["number"]))
    if not item:
        return
    item_id = item["item_id"]
    verb, _, rest = event.get("command", "").partition(" ")
    verb = verb.lower()
    if verb == "retry":
        requeue(project, item_id, f"retry requested by {event.get('user')}")
    elif verb == "fix" and rest.strip():
        rework(project, {**item, "rework_exhausted": False, "rework_count": min(
            item.get("rework_count", 0), project_setting(project, "max_rework_rounds") - 1)},
            f"comment from {event.get('user')}", rest.strip())
    elif verb == "cancel":
        cancel(project, item_id, f"cancelled by {event.get('user')}")
    elif verb == "approve" and item.get("kind") == "prd":
        approve_plan(project, item)


def approve_plan(project: dict, prd_item: dict) -> int:
    """Release a PRD's proposed sub-tasks to the agents by giving each the
    trigger label."""
    tracker = trackers.for_project(project)
    label = project_setting(project, "trigger_label")
    created = prd_item.get("plan_issues") or {}
    for issue_id in created.values():
        board.reflect(project, issue_id, label, previous=(board.PROPOSED,), tracker=tracker)
    store.add_event(project["id"], prd_item["item_id"], "approved", f"{len(created)} sub-tasks released to agents")
    sync_project(project, tracker)
    return len(created)


def process_event(project: dict, event: dict) -> None:
    """Act on one normalized webhook event (see trackers.github.normalize_webhook)."""
    pid, kind = project["id"], event.get("kind")
    if kind == "issue_changed":
        sync_project(project)
    elif kind == "command":
        _command(project, event)
    elif kind == "pr_closed":
        item = store.item_for_pr(pid, event["pr_number"])
        if not item:
            return
        if event.get("merged"):
            if store.update_unlocked(pid, item["item_id"], (store.IN_REVIEW, store.READY, store.FAILED), status=store.DONE,
                                     removes=("rework",)):
                store.add_event(pid, item["item_id"], "done", f"pull request #{event['pr_number']} merged")
                metrics.emit("ItemsDone", project=pid)
                board.reflect(project, item["item_id"], None)
        elif store.update_unlocked(pid, item["item_id"], (store.IN_REVIEW,), status=store.CANCELLED):
            store.add_event(pid, item["item_id"], "cancelled", f"pull request #{event['pr_number']} closed without merging")
            board.reflect(project, item["item_id"], None)
    elif kind == "review":
        item = store.item_for_pr(pid, event["pr_number"])
        if item and item["status"] == store.IN_REVIEW:
            feedback = code_host(project).review_feedback(event["pr_number"], event.get("review_id"))
            rework(project, item, f"review by {event.get('user')}", feedback or "Changes were requested without comments.")
    elif kind == "ci_failed":
        for number in event.get("pr_numbers", []):
            item = store.item_for_pr(pid, number)
            if item and item["status"] == store.IN_REVIEW:
                feedback = code_host(project).failed_checks(event["sha"]) if event.get("sha") else ""
                rework(project, item, "CI failure", feedback or "CI failed on the pull request; see its checks.")

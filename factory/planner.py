"""Turn a planned PRD into tracker issues.

The planning agent (agent/factory_run.py) explores the repo and proposes a
list of tasks. This module is the non-AI half: check the plan is usable, then
create one issue per task in dependency order, wiring up "Depends on" lines
so the dispatcher holds each task until the ones before it have merged.

A task:
    {"key": "api", "title": "...", "description": "...",
     "acceptance_criteria": ["..."], "depends_on": ["schema"],
     "files": ["src/api.py"], "size": "S" | "M" | "L"}
"""

from . import board
from .config import project_setting

SIZES = ("S", "M", "L")


def validate(tasks, max_tasks: int) -> list[str]:
    """Problems that make a plan unusable; empty when it's fine."""
    if not isinstance(tasks, list) or not tasks:
        return ["the plan must be a non-empty list of tasks"]
    errors = []
    if len(tasks) > max_tasks:
        errors.append(f"the plan has {len(tasks)} tasks; the limit is {max_tasks} - merge the smallest ones")
    keys: set[str] = set()
    for i, task in enumerate(tasks):
        if not isinstance(task, dict):
            errors.append(f"task {i + 1} is not an object")
            continue
        key = task.get("key")
        name = f"task '{key}'" if key else f"task {i + 1}"
        if not isinstance(key, str) or not key.strip():
            errors.append(f"task {i + 1} needs a short unique 'key'")
        elif key in keys:
            errors.append(f"key '{key}' is used by more than one task")
        else:
            keys.add(key)
        for field in ("title", "description"):
            if not isinstance(task.get(field), str) or not task[field].strip():
                errors.append(f"{name} needs a non-empty '{field}'")
        criteria = task.get("acceptance_criteria")
        if not isinstance(criteria, list) or not criteria or not all(isinstance(c, str) and c.strip() for c in criteria):
            errors.append(f"{name} needs 'acceptance_criteria': a list of checkable statements")
        if task.get("size") not in (None, *SIZES):
            errors.append(f"{name} has size '{task.get('size')}'; use one of {', '.join(SIZES)}")
    for task in tasks:
        if not isinstance(task, dict):
            continue
        deps = task.get("depends_on") or []
        if not isinstance(deps, list):
            errors.append(f"task '{task.get('key')}' has a 'depends_on' that isn't a list of keys")
            continue
        for dep in deps:
            if dep == task.get("key"):
                errors.append(f"task '{dep}' depends on itself")
            elif dep not in keys:
                errors.append(f"task '{task.get('key')}' depends on unknown key '{dep}'")
    if not errors and ordered(tasks) is None:
        errors.append("the tasks' depends_on form a cycle; no task in a cycle could ever start")
    return errors


def ordered(tasks: list[dict]) -> list[dict] | None:
    """Tasks with every dependency before its dependents; None on a cycle."""
    by_key = {t["key"]: t for t in tasks}
    result, state = [], {}

    def visit(key: str) -> bool:
        if state.get(key) == "done":
            return True
        if state.get(key) == "visiting":
            return False
        state[key] = "visiting"
        for dep in by_key[key].get("depends_on") or []:
            if not visit(dep):
                return False
        state[key] = "done"
        result.append(by_key[key])
        return True

    return result if all(visit(t["key"]) for t in tasks) else None


def task_body(task: dict, prd_ref: str, dep_refs: list[str]) -> str:
    parts = [task["description"].strip(), "", "### Acceptance criteria"]
    parts += [f"- [ ] {c.strip()}" for c in task["acceptance_criteria"]]
    if task.get("files"):
        parts += ["", "### Likely files"] + [f"- `{f}`" for f in task["files"]]
    parts.append("")
    if dep_refs:
        parts.append("Depends on " + ", ".join(dep_refs))
    parts.append(f"Part of {prd_ref}" + (f" · size {task['size']}" if task.get("size") else ""))
    return "\n".join(parts)


def create_issues(project: dict, prd_id: str, tasks: list[dict], tracker, created: dict, checkpoint) -> dict:
    """Create an issue per task. `created` maps task key -> issue id for tasks
    already created by an earlier attempt; `checkpoint(created)` is called
    after each new issue so a crash here never duplicates issues on retry."""
    auto = project_setting(project, "auto_approve_plans")
    labels = [project_setting(project, "trigger_label") if auto else board.PROPOSED]
    for task in ordered(tasks):
        if task["key"] in created:
            continue
        deps = [tracker.ref(created[d]) for d in task.get("depends_on") or []]
        issue = tracker.create_issue(task["title"].strip(), task_body(task, tracker.ref(prd_id), deps), labels, parent_id=prd_id)
        created[task["key"]] = issue.id
        checkpoint(created)
    return created


def summary_comment(project: dict, tasks: list[dict], created: dict, tracker) -> str:
    auto = project_setting(project, "auto_approve_plans")
    lines = [f"The factory planned this into {len(tasks)} tasks:", ""]
    for task in ordered(tasks):
        deps = ", ".join(tracker.ref(created[d]) for d in task.get("depends_on") or [])
        lines.append(f"- [ ] {tracker.ref(created[task['key']])} {task['title'].strip()}"
                     + (f" (after {deps})" if deps else ""))
    lines.append("")
    if auto:
        lines.append("Agents will pick these up in dependency order.")
    else:
        lines.append(f"They're labelled `{board.PROPOSED}` and won't start until approved. Edit or close any you "
                     f"disagree with, then comment `/factory approve` here to release them all, or add the "
                     f"`{project_setting(project, 'trigger_label')}` label to individual tasks.")
    return "\n".join(lines)

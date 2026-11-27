"""Tools the factory gives its agents on top of the usual shell and file tools.

The harness (agent/factory_run.py) sets the module-level state before each
run: which checks the gate will apply, and the size limit for a plan.
"""

from strands import tool

from factory import planner

from .. import checks, context
from ..workspace import WORKSPACE_ROOT

# Set by factory_run before the agent starts.
gate_checks: list[checks.Check] = []
check_timeout = 900
baseline_failing: set[str] = set()
plan_limit = 20
submitted_plan: list[dict] | None = None
progress_note = ""                    # the agent's own account of where the work stands (save_progress)
follow_up_allowed = False             # True once the harness has told the agent its budget is running low
follow_up: dict | None = None         # what file_follow_up recorded; the harness files it when the work is published


@tool
def get_code_context(query: str) -> str:
    """Find the code relevant to a topic: the best-matching files with the
    functions and classes they define, what imports what (the dependency
    map), matching HTTP routes and API schema files, and excerpts.

    Use this when the starting context doesn't cover something you need,
    e.g. "where are retries configured" or "callers of parse_config".

    Args:
        query: What you're looking for, in plain words, plus any identifiers
            or file names you already know.
    """
    return context.build(WORKSPACE_ROOT, query, budget=12000, top=10).markdown


@tool
def run_checks() -> str:
    """Run the same compiler / linter / test checks the factory will run
    before your work is allowed out of the sandbox, and get back each
    failing check's stdout and stderr. Run this before you say you're done.
    """
    if not gate_checks:
        return "No checks are configured or detected for this repo. Verify your change another way and say how."
    results = checks.run_all(gate_checks, WORKSPACE_ROOT, check_timeout)
    blocking = checks.blocking_failures(results, baseline_failing)
    lines = [f"{'PASS' if r.passed else 'SKIP' if r.unavailable else 'FAIL'}  {r.name}: {r.command}" for r in results]
    if not blocking:
        return "\n".join(lines) + "\n\nNothing you're responsible for is failing."
    return "\n".join(lines) + "\n\n" + checks.failure_report(results, baseline_failing)


@tool
def submit_plan(tasks: list[dict]) -> str:
    """Submit the task breakdown for the PRD. Call this exactly once, when
    the plan is ready. If it's rejected, fix the listed problems and call it
    again.

    Args:
        tasks: The tasks, each an object with:
            key: short unique id for cross-references, e.g. "schema"
            title: imperative, specific issue title
            description: what to build and where, with enough detail that an
                engineer who hasn't read the PRD could do it
            acceptance_criteria: list of statements that can be checked
            depends_on: keys of tasks that must be merged first (may be empty)
            files: repo paths the task will likely touch (optional)
            size: "S", "M" or "L" (optional)
    """
    global submitted_plan
    errors = planner.validate(tasks, plan_limit)
    if errors:
        return "error: the plan was rejected:\n" + "\n".join(f"- {e}" for e in errors)
    submitted_plan = tasks
    return f"plan accepted: {len(tasks)} tasks"


@tool
def save_progress(note: str) -> str:
    """Save a short note on where the work stands. It replaces the previous
    note. If this run is cut short, the agent that continues the work starts
    from your changes and this note, and nothing else you learned.

    Save one after each meaningful step.

    Args:
        note: Markdown, under about 400 words: what is done and working,
            what remains, decisions you made and why, and anything that
            didn't work so nobody tries it again.
    """
    global progress_note
    if not (note or "").strip():
        return "error: the note is empty"
    progress_note = note.strip()[:8000]
    return "progress note saved"


@tool
def file_follow_up(title: str, description: str, kind: str = "task") -> str:
    """Hand the part of this issue you won't get to on to a follow-up issue.
    Only for when the factory has told you this task's budget is running low.
    The factory files it once your pull request is open; calling this again
    replaces what you recorded.

    Args:
        title: Imperative, specific issue title for the remaining work.
        description: Written for an engineer who never saw this run: what
            the pull request you are leaving already does, what remains
            (name real files and functions), how to tell it is finished, and
            anything you tried that didn't work.
        kind: "task" when the rest is one modest change another agent can
            finish in a single run. "prd" when it is more than that: a
            planning agent then breaks it into smaller tasks.
    """
    global follow_up
    if not follow_up_allowed:
        return ("error: a follow-up is only for when the factory has told you this task's budget is running low. "
                "Finish the issue as asked.")
    title, description, kind = (title or "").strip(), (description or "").strip(), (kind or "task").strip().lower()
    if not title or len(description) < 80:
        return "error: give a specific title and a description someone could act on without having seen this run"
    if kind not in ("task", "prd"):
        return 'error: kind is "task" or "prd"'
    follow_up = {"title": title[:200], "description": description[:20000], "kind": kind}
    return f"follow-up recorded as a {'PRD' if kind == 'prd' else 'task'}; the factory files it once your pull request is open"

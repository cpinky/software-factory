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

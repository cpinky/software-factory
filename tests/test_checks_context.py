"""The quality gate's check runner and the code-context builder."""

import json
import subprocess
from pathlib import Path

from agent import checks, context


def _write(root: Path, files: dict):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def test_stdout_and_stderr_are_captured_separately(tmp_path):
    result = checks.run("echo compiling; echo 'main.c:3: error: expected ;' >&2; exit 2", tmp_path, 30, "build")
    assert (result.exit_code, result.stdout.strip(), result.stderr.strip()) == (2, "compiling", "main.c:3: error: expected ;")
    report = checks.failure_report([result])
    assert "## build failed (exit code 2)" in report
    assert report.index("--- stderr ---") < report.rindex("main.c:3: error") < report.index("--- stdout ---")


def test_a_hung_check_is_killed_and_reported(tmp_path):
    result = checks.run("echo started; sleep 30", tmp_path, 1, "test")
    assert result.timed_out and not result.passed and result.seconds < 10
    assert "timed out" in checks.failure_report([result])


def test_only_failures_the_agent_caused_block(tmp_path):
    results = [
        checks.run("true", tmp_path, 10, "build"),
        checks.run("echo old failure >&2; false", tmp_path, 10, "lint"),          # failing before the agent started
        checks.run("definitely-not-installed-tool --check", tmp_path, 10, "vet"),  # tool missing from the image
        checks.run("echo 'FAILED test_x' ; false", tmp_path, 10, "test"),
    ]
    blocking = checks.blocking_failures(results, baseline_failing={"lint"})
    assert [r.name for r in blocking] == ["test"]
    report = checks.failure_report(results, baseline_failing={"lint"})
    assert "FAILED test_x" in report and "old failure" not in report and "definitely-not" not in report
    table = checks.markdown_table(results, {"lint"})
    assert "failing before this change" in table and "tool not installed" in table


def test_long_output_keeps_the_first_error_and_the_final_summary():
    text = "first error line\n" + "noise\n" * 5000 + "3 failed, 10 passed"
    clipped = checks._clip(text, 600)
    assert clipped.startswith("first error line") and clipped.endswith("3 failed, 10 passed") and len(clipped) < 800


def test_checks_are_detected_from_manifests(tmp_path):
    _write(tmp_path, {
        "package.json": json.dumps({"scripts": {"lint": "eslint .", "build": "vite build", "test": "vitest run"},
                                    "devDependencies": {"typescript": "^5"}}),
        "pnpm-lock.yaml": "", "tsconfig.json": "{}",
        "pyproject.toml": "[build-system]\n[tool.ruff]\n[tool.mypy]\n", "tests/test_a.py": "",
    })
    setup, found = checks.detect(tmp_path)
    assert setup == ["pnpm install --frozen-lockfile", "pip install -q -e .", "python -c 'import pytest' 2>/dev/null || pip install -q pytest"]
    commands = {c.name: c.command for c in found}
    assert commands["lint"] == "pnpm run lint" and commands["typecheck"] == "npx tsc --noEmit"
    assert commands["lint-2"] == "ruff check ." and commands["typecheck-2"] == "python -m mypy ."
    assert commands["test"] == "pnpm test" and commands["test-2"] == "python -m pytest -q"


def test_configured_checks_override_detection(tmp_path):
    _write(tmp_path, {"package.json": json.dumps({"scripts": {"test": "jest"}}),
                      ".cloudagent/factory.json": json.dumps({"setup": ["make deps"], "checks": [{"name": "ci", "command": "make ci"}]})})
    assert checks.load(tmp_path) == (["make deps"], [checks.Check("ci", "make ci")], ".cloudagent/factory.json")
    setup, found, source = checks.load(tmp_path, {"checks": [{"command": "tox"}]})
    assert (setup, found[0].command, source) == ([], "tox", "project config")
    # Setup commands on their own keep the detected checks and run after the detected setup.
    setup, found, source = checks.load(tmp_path / "py", {"setup": ["apt-get install -y libpq-dev"]})
    assert (setup, found, source) == (["apt-get install -y libpq-dev"], [], "detected")
    _write(tmp_path / "py", {"requirements.txt": "boto3\n"})
    setup, found, source = checks.load(tmp_path / "py", {"setup": ["apt-get install -y libpq-dev"], "checks": None})
    assert setup == ["pip install -q -r requirements.txt", "apt-get install -y libpq-dev"] and [c.name for c in found] == ["compile"]


def _repo(tmp_path) -> Path:
    _write(tmp_path, {
        "app/billing/invoice.py": "from app.db import session\nfrom .tax import compute_tax\n\n"
                                  "class InvoiceService:\n    def create_invoice(self, customer_id, lines):\n"
                                  "        total = sum(l.amount for l in lines)\n        return total + compute_tax(total)\n",
        "app/billing/tax.py": "import decimal\n\ndef compute_tax(amount):\n    return amount * decimal.Decimal('0.2')\n",
        "app/billing/__init__.py": "",
        "app/db.py": "import sqlalchemy\n\nsession = None\n",
        "app/api/routes.py": "from fastapi import APIRouter\nfrom app.billing.invoice import InvoiceService\n\n"
                             "router = APIRouter()\n\n@router.post('/invoices')\ndef post_invoice(body):\n"
                             "    return InvoiceService().create_invoice(body.customer, body.lines)\n\n"
                             "@router.get('/health')\ndef health():\n    return 'ok'\n",
        "app/users.py": "def list_users():\n    return []\n",
        "tests/test_invoice.py": "from app.billing.invoice import InvoiceService\n\ndef test_total():\n    assert True\n",
        "web/src/api.ts": "import { http } from './http'\nexport async function createInvoice(lines: Line[]) {\n"
                          "  return http.post('/invoices', lines)\n}\n",
        "web/src/http.ts": "import axios from 'axios'\nexport const http = axios.create()\n",
        "openapi.yaml": "openapi: 3.0.0\npaths:\n  /invoices: {}\n",
        "requirements.txt": "fastapi==0.110\nsqlalchemy>=2\n",
        "node_modules/junk/index.js": "function createInvoice() {}\n",
    })
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / ".gitignore").write_text("node_modules/\n")
    return tmp_path


def test_context_pack_finds_files_dependencies_and_apis(tmp_path):
    root = _repo(tmp_path)
    index = context.RepoIndex(root)
    assert "node_modules/junk/index.js" not in index.files
    invoice = index.files["app/billing/invoice.py"]
    assert invoice.imports == {"app/db.py", "app/billing/tax.py"}          # absolute and relative imports resolve
    assert index.imported_by["app/billing/invoice.py"] == {"app/api/routes.py", "tests/test_invoice.py"}
    assert index.files["web/src/api.ts"].imports == {"web/src/http.ts"}
    assert index.files["web/src/http.ts"].external == {"axios"}
    assert ("POST", "/invoices") in [(m, p) for _, m, p in index.files["app/api/routes.py"].routes]

    pack = context.build(root, "Invoice totals are wrong: tax is applied twice when creating an invoice")
    assert set(pack.files[:2]) == {"app/billing/invoice.py", "app/billing/tax.py"}
    assert "app/users.py" not in pack.files
    text = pack.markdown
    assert "def create_invoice(self, customer_id, lines):" in text       # symbol with its signature
    assert "imported by (2): app/api/routes.py, tests/test_invoice.py" in text
    assert "tests: tests/test_invoice.py" in text
    assert "POST /invoices  (app/api/routes.py:6)" in text and "`openapi.yaml`" in text
    assert "requirements.txt: fastapi==0.110" in text
    assert "### app/billing/invoice.py" in text                            # excerpt of the top file


def test_a_file_named_in_the_issue_ranks_first_and_budget_is_respected(tmp_path):
    root = _repo(tmp_path)
    pack = context.build(root, "Please tidy up web/src/http.ts", budget=900)
    assert pack.files[0] == "web/src/http.ts" and len(pack.markdown) < 1000
    assert context.build(root, "zzzqqq").files == []


def test_a_python_projects_test_tools_are_installed_with_it(tmp_path):
    """The checks run the tests, so setup has to install what the tests need, not only what the package needs."""
    _write(tmp_path, {
        "pyproject.toml": "[build-system]\nrequires = ['setuptools']\n[project]\nname = 'x'\n"
                          "[project.optional-dependencies]\ndesktop = ['pywebview']\ndev = ['pytest', 'moto']\ntest = ['hypothesis']\n"
                          "[dependency-groups]\nlint = ['ruff']\ndocs = ['sphinx']\n",
        "requirements.txt": "boto3\n", "tests/test_a.py": "",
    })
    setup, found = checks.detect(tmp_path)
    assert setup == ["pip install -q -r requirements.txt", "pip install -q -e '.[dev,test]'", "pip install -q --group lint", "python -c 'import pytest' 2>/dev/null || pip install -q pytest"]
    assert [c.name for c in found] == ["compile", "test"]

    # No extras, no tests: nothing extra. A manifest that doesn't parse is treated as having none.
    _write(tmp_path / "plain", {"pyproject.toml": "[build-system]\n[project.optional-dependencies\n"})
    assert checks.detect(tmp_path / "plain")[0] == ["pip install -q -e ."]


def test_python_dependencies_are_installed_with_uv_when_the_sandbox_has_it(tmp_path, monkeypatch):
    _write(tmp_path, {"pyproject.toml": "[build-system]\n[project]\nname = 'x'\n[project.optional-dependencies]\ndev = ['pytest']\n",
                      "requirements.txt": "boto3\n", "tests/test_a.py": ""})
    monkeypatch.setattr(checks.shutil, "which", lambda name, *a, **k: "/usr/local/bin/uv" if name == "uv" else None)
    # pip is still there behind each one, for a project uv won't install.
    assert checks.detect(tmp_path)[0] == [
        "uv pip install -q -r requirements.txt || pip install -q -r requirements.txt",
        "uv pip install -q -e '.[dev]' || pip install -q -e '.[dev]'",
        "python -c 'import pytest' 2>/dev/null || uv pip install -q pytest || pip install -q pytest",
    ]
    # Setup a project wrote itself is run as written.
    setup, _, _ = checks.load(tmp_path, {"setup": ["pip install -q legacy-thing"]})
    assert setup[-1] == "pip install -q legacy-thing"

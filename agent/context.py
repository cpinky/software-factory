"""Code context for a task: given an issue's text, find the parts of the repo
an engineer would open first and hand them to the agent before it starts.

The pack that comes out has these parts:
    relevant files   ranked by how well they match the issue, with the
                     functions/classes each defines
    dependency map   what those files import and what imports them, so the
                     agent sees the blast radius of a change
    API definitions  HTTP routes and schema files (OpenAPI, protobuf, GraphQL)
    layout           the repo's directories, and its declared dependencies
    excerpts         the matching regions of the top files

Ranking is lexical (BM25 over identifiers, plus boosts for file paths and
symbol names the issue mentions) and then widened one hop along the import
graph. It needs no index service or embeddings model, runs in a second or
two on a normal repo, and gives the same answer every time.
"""

import json
import math
import os
import re
import subprocess
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

MAX_FILES = 6000
MAX_FILE_BYTES = 300_000
SKIP_DIRS = {"node_modules", "vendor", "dist", "build", ".git", "__pycache__", ".venv", "venv", "target", ".next",
             "coverage", ".idea", ".vscode", "out", "third_party"}
CODE_EXT = {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go", ".rs", ".java", ".kt", ".cs", ".rb", ".php",
            ".swift", ".c", ".h", ".cc", ".cpp", ".hpp", ".scala", ".sh", ".sql", ".vue", ".svelte"}
TEXT_EXT = CODE_EXT | {".md", ".json", ".yaml", ".yml", ".toml", ".html", ".css", ".scss", ".proto", ".graphql", ".gql",
                       ".tf", ".cfg", ".ini", ".txt"}
JS_EXT = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
STOPWORDS = set("""the and for that this with from have has are was were will should when then than into also not but can
could would must may add added adds use used using make makes need needs want fix fixes bug issue error new all any out
get set its it's does doesn't don't user users file files code change changes update updates work works currently
instead there which where what how why after before they them their about some more like just only""".split())

_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")

_SYMBOLS = {
    ".py": re.compile(r"^\s*(?:async\s+)?(?:def|class)\s+(\w+)"),
    ".go": re.compile(r"^(?:func\s+(?:\([^)]*\)\s*)?|type\s+)(\w+)"),
    ".rs": re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:fn|struct|enum|trait|mod)\s+(\w+)"),
    ".rb": re.compile(r"^\s*(?:def|class|module)\s+([\w.?!]+)"),
}
_JS_SYMBOL = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:async\s+)?"
    r"(?:(?:function\*?|class|interface|type|enum)\s+(\w+)|(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s*)?(?:\(|function|\w+\s*=>))")
_JVM_SYMBOL = re.compile(
    r"^\s*(?:(?:public|private|protected|internal|static|final|abstract|open|data|sealed|override|suspend)\s+)*"
    r"(?:class|interface|enum|record|object|fun)\s+(\w+)")
for _ext in JS_EXT + (".vue", ".svelte"):
    _SYMBOLS[_ext] = _JS_SYMBOL
for _ext in (".java", ".kt", ".cs", ".scala", ".swift", ".php"):
    _SYMBOLS[_ext] = _JVM_SYMBOL

_PY_IMPORT = re.compile(r"^\s*(?:from\s+([.\w]+)\s+import\s+([^#\n]+)|import\s+([^#\n]+))", re.MULTILINE)
_JS_IMPORT = re.compile(r"""(?:\bfrom\s+|\brequire\(\s*|\bimport\(\s*|\bimport\s+)['"]([^'"\n]+)['"]""")
_GO_IMPORT = re.compile(r'^\s*(?:import\s+)?(?:[\w.]+\s+)?"([\w./-]+)"\s*$', re.MULTILINE)

_ROUTES = [
    re.compile(r"@\w+\.(get|post|put|patch|delete|route|websocket)\(\s*['\"]([^'\"]+)"),
    re.compile(r"\b(?:app|router|api|server|route)\.(get|post|put|patch|delete|all)\(\s*['\"`]([^'\"`]+)"),
    re.compile(r"@(Get|Post|Put|Patch|Delete|Request)Mapping\(\s*(?:(?:value|path)\s*=\s*)?['\"]([^'\"]+)"),
]
_DJANGO_ROUTE = re.compile(r"\b(path|re_path|url)\(\s*r?['\"]([^'\"]*)['\"]")
_SPEC_NAME = re.compile(r"(openapi|swagger)[^/]*\.(json|ya?ml)$|\.(proto|graphql|gql)$", re.IGNORECASE)
_FILE_ROUTE = re.compile(r"(^|/)(app/.*/route\.(ts|js)|pages/api/.+\.(ts|js|tsx|jsx))$")
_MANIFESTS = ("package.json", "pyproject.toml", "requirements.txt", "go.mod", "Cargo.toml", "Gemfile", "pom.xml",
              "build.gradle", "build.gradle.kts")


def split_identifier(word: str) -> list[str]:
    """getUserById / get_user_by_id -> [get, user, by, id]"""
    parts = []
    for chunk in word.split("_"):
        parts.extend(p.lower() for p in _CAMEL.findall(chunk))
    return parts


def tokenize(text: str) -> list[str]:
    tokens = []
    for word in _WORD.findall(text):
        lower = word.lower()
        parts = split_identifier(word)
        tokens.append(lower)
        if len(parts) > 1:
            tokens.extend(parts)
    return [t for t in tokens if len(t) >= 3 and t not in STOPWORDS]


@dataclass
class FileInfo:
    path: str
    tokens: Counter = field(default_factory=Counter)
    length: int = 0
    lines: int = 0
    symbols: list = field(default_factory=list)      # (line number, name, signature line)
    imports: set = field(default_factory=set)        # repo files this file imports
    external: set = field(default_factory=set)       # third-party packages it imports
    routes: list = field(default_factory=list)       # (line number, method, path)


class RepoIndex:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.files: dict[str, FileInfo] = {}
        self.imported_by: dict[str, set] = defaultdict(set)
        self.doc_freq: Counter = Counter()
        self.avg_length = 1.0
        self.built_at = time.time()
        raw_imports: dict[str, str] = {}
        for path in self._list_files():
            text = self._read(path)
            if text is None:
                continue
            info = FileInfo(path, Counter(tokenize(text)), 0, text.count("\n") + 1)
            info.length = sum(info.tokens.values())
            ext = PurePosixPath(path).suffix
            pattern = _SYMBOLS.get(ext)
            is_urls = path.endswith("urls.py")
            if pattern or ext in CODE_EXT:
                for number, line in enumerate(text.splitlines(), 1):
                    if pattern and len(info.symbols) < 200:
                        match = pattern.match(line)
                        if match:
                            info.symbols.append((number, next(g for g in match.groups() if g), line.strip()[:160]))
                    if len(line) < 400 and len(info.routes) < 100:
                        for route in _ROUTES + ([_DJANGO_ROUTE] if is_urls else []):
                            found = route.search(line)
                            if found:
                                info.routes.append((number, found.group(1).upper(), found.group(2)))
                                break
            self.files[path] = info
            if ext in CODE_EXT:
                raw_imports[path] = text
        self._resolve_imports(raw_imports)
        for info in self.files.values():
            self.doc_freq.update(info.tokens.keys())
            for target in info.imports:
                self.imported_by[target].add(info.path)
        if self.files:
            self.avg_length = max(1.0, sum(f.length for f in self.files.values()) / len(self.files))

    # ---- reading the repo --------------------------------------------------

    def _list_files(self) -> list[str]:
        try:
            out = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                                 cwd=str(self.root), capture_output=True, text=True, timeout=60, check=True).stdout
            paths = [p for p in out.split("\0") if p]
        except (subprocess.SubprocessError, OSError):
            paths = [str(Path(d, f).relative_to(self.root)) for d, _, names in os.walk(self.root) for f in names]
        kept = []
        for path in paths:
            pure = PurePosixPath(path)
            if SKIP_DIRS.intersection(pure.parts) or pure.suffix not in TEXT_EXT:
                continue
            if pure.name.endswith((".min.js", ".min.css", ".lock")) or pure.name in ("package-lock.json",):
                continue
            kept.append(path)
        return sorted(kept)[:MAX_FILES]

    def _read(self, path: str) -> str | None:
        full = self.root / path
        try:
            if not full.is_file() or full.stat().st_size > MAX_FILE_BYTES:
                return None
            return full.read_text(errors="replace")
        except OSError:
            return None

    # ---- import graph ------------------------------------------------------

    def _resolve_imports(self, sources: dict[str, str]) -> None:
        modules: dict[str, str] = {}   # dotted python module -> path
        for path in self.files:
            if path.endswith(".py"):
                parts = list(PurePosixPath(path).with_suffix("").parts)
                if parts[-1] == "__init__":
                    parts = parts[:-1]
                if parts:
                    modules.setdefault(".".join(parts), path)
                    if parts[0] in ("src", "lib") and len(parts) > 1:
                        modules.setdefault(".".join(parts[1:]), path)
        go_module = ""
        go_mod = self._read("go.mod") or ""
        found = re.search(r"^module\s+(\S+)", go_mod, re.MULTILINE)
        if found:
            go_module = found.group(1)
        go_dirs: dict[str, list[str]] = defaultdict(list)
        for path in self.files:
            if path.endswith(".go") and not path.endswith("_test.go"):
                go_dirs[str(PurePosixPath(path).parent)].append(path)

        for path, text in sources.items():
            info, ext = self.files[path], PurePosixPath(path).suffix
            if ext == ".py":
                package = list(PurePosixPath(path).parent.parts)
                for module, names, plain in _PY_IMPORT.findall(text):
                    if plain:
                        targets = [m.strip().split(" as ")[0].strip() for m in plain.split(",")]
                    else:
                        dots = len(module) - len(module.lstrip("."))
                        base = module.lstrip(".")
                        if dots:
                            prefix = package[: len(package) - (dots - 1)] if dots > 1 else package
                            base = ".".join([*prefix, base] if base else prefix)
                        targets = [base] + [f"{base}.{n.strip().split(' as ')[0].strip(' ()')}" for n in names.split(",")]
                    resolved = False
                    for target in targets:
                        if target in modules:
                            info.imports.add(modules[target])
                            resolved = True
                    if not resolved and targets and targets[0] and not module.startswith("."):
                        info.external.add(targets[0].split(".")[0])
            elif ext in JS_EXT + (".vue", ".svelte"):
                directory = PurePosixPath(path).parent
                for spec in _JS_IMPORT.findall(text):
                    if spec.startswith("."):
                        base = os.path.normpath(str(directory / spec)).replace(os.sep, "/")
                    elif spec.startswith(("@/", "~/")):
                        base = "src/" + spec[2:]
                    else:
                        info.external.add("/".join(spec.split("/")[:2]) if spec.startswith("@") else spec.split("/")[0])
                        continue
                    for candidate in [base] + [base + e for e in JS_EXT] + [f"{base}/index{e}" for e in JS_EXT]:
                        if candidate in self.files:
                            info.imports.add(candidate)
                            break
            elif ext == ".go" and go_module:
                for spec in _GO_IMPORT.findall(text):
                    if spec == go_module or spec.startswith(go_module + "/"):
                        info.imports.update(go_dirs.get(spec[len(go_module):].strip("/") or ".", []))
                    elif "." in spec.split("/")[0]:
                        info.external.add(spec)
            info.imports.discard(path)

    # ---- ranking -----------------------------------------------------------

    def rank(self, query: str, top: int = 12) -> list[tuple[str, float, list[str]]]:
        """[(path, score, matched terms)], best first."""
        terms = Counter(tokenize(query))
        if not terms or not self.files:
            return []
        n = len(self.files)
        mentioned = self._mentioned_paths(query)
        scores: dict[str, float] = {}
        why: dict[str, list[str]] = {}
        for path, info in self.files.items():
            score, matched = 0.0, []
            path_tokens = set(tokenize(path.replace("/", " ").replace(".", " ").replace("-", " ")))
            symbol_tokens = {s[1].lower() for s in info.symbols}
            for term in terms:
                tf = info.tokens.get(term, 0)
                idf = math.log(1 + (n - self.doc_freq.get(term, 0) + 0.5) / (self.doc_freq.get(term, 0) + 0.5))
                if tf:
                    score += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * info.length / self.avg_length))
                    matched.append(term)
                if term in path_tokens:
                    score += 2.5 * max(idf, 0.5)
                    if term not in matched:
                        matched.append(term)
                if term in symbol_tokens:
                    score += 2.0 * max(idf, 0.5)
            if path in mentioned:
                score += 50
                matched.insert(0, "named in the issue")
            # Tests, docs and config are useful context but rarely the place to start.
            if PurePosixPath(path).suffix not in CODE_EXT:
                score *= 0.6
            if score > 0:
                scores[path], why[path] = score, matched
        # Widen along the import graph: a file next to a strong match matters
        # even if it shares no words with the issue.
        seeds = sorted(scores, key=scores.get, reverse=True)[: max(4, top // 2)]
        for seed in seeds:
            for neighbour in self.files[seed].imports | self.imported_by.get(seed, set()):
                bonus = 0.25 * scores[seed]
                if neighbour not in scores or scores[neighbour] < bonus:
                    scores[neighbour] = scores.get(neighbour, 0) + bonus
                    why.setdefault(neighbour, []).append(f"linked to {seed}")
        best = sorted(scores, key=lambda p: (-scores[p], p))[:top]
        return [(p, round(scores[p], 2), why[p][:6]) for p in best]

    def _mentioned_paths(self, query: str) -> set[str]:
        found = set()
        for token in set(re.findall(r"[\w./-]*[\w-]+\.[A-Za-z]{1,5}\b|[\w.-]+(?:/[\w.-]+)+", query)):
            token = token.strip("./")
            if len(token) < 4:
                continue
            for path in self.files:
                if path == token or path.endswith("/" + token):
                    found.add(path)
        return found

    def tests_for(self, path: str) -> list[str]:
        stem = PurePosixPath(path).stem
        names = {f"test_{stem}", f"{stem}_test", f"{stem}.test", f"{stem}.spec", f"{stem}Test", f"{stem}Tests"}
        return [p for p in self.files if PurePosixPath(p).stem in names and p != path]

    # ---- rendering ---------------------------------------------------------

    def excerpt(self, path: str, terms: set[str], max_lines: int = 60) -> str:
        text = self._read(path) or ""
        lines = text.splitlines()
        if len(lines) <= max_lines:
            chosen = range(len(lines))
        else:
            hits = Counter()
            for i, line in enumerate(lines):
                count = len(terms.intersection(tokenize(line)))
                if count:
                    hits[i] = count
            keep: set[int] = set()
            for i, _ in hits.most_common(4):
                keep.update(range(max(0, i - 6), min(len(lines), i + 9)))
                if len(keep) >= max_lines:
                    break
            chosen = sorted(keep)[:max_lines] or range(min(len(lines), 40))
        out, previous = [], None
        for i in chosen:
            if previous is not None and i != previous + 1:
                out.append("     ...")
            out.append(f"{i + 1:5d}  {lines[i]}")
            previous = i
        return "\n".join(out)


def _layout(index: RepoIndex, limit: int = 30) -> list[str]:
    """The shape of the repo: every file when it's tiny, otherwise the
    directories (two levels deep) with how many files each holds."""
    if len(index.files) <= limit:
        return [f"- {path}" for path in index.files]
    counts: Counter = Counter()
    for path in index.files:
        parts = PurePosixPath(path).parts
        counts["/".join(parts[:2]) + "/" if len(parts) > 2 else (parts[0] + "/" if len(parts) == 2 else "(root)")] += 1
    return [f"- {name} ({count} files)" for name, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]]


def _manifest_summary(index: RepoIndex) -> list[str]:
    lines = []
    for name in _MANIFESTS:
        text = index._read(name)
        if not text:
            continue
        if name == "package.json":
            try:
                package = json.loads(text)
            except ValueError:
                continue
            for group in ("dependencies", "devDependencies"):
                deps = package.get(group) or {}
                if deps:
                    lines.append(f"- package.json {group}: " + ", ".join(f"{k}@{v}" for k, v in list(deps.items())[:40]))
            if package.get("scripts"):
                lines.append("- package.json scripts: " + ", ".join(list(package["scripts"])[:20]))
        elif name == "requirements.txt":
            reqs = [line.strip() for line in text.splitlines() if line.strip() and not line.startswith(("#", "-"))]
            lines.append("- requirements.txt: " + ", ".join(reqs[:40]))
        elif name == "go.mod":
            reqs = re.findall(r"^\s+([\w./-]+\s+v[\w.+-]+)", text, re.MULTILINE)
            lines.append("- go.mod requires: " + ", ".join(reqs[:40]))
        elif name == "pyproject.toml":
            block = re.search(r"^dependencies\s*=\s*\[(.*?)\]", text, re.MULTILINE | re.DOTALL)
            if block:
                reqs = re.findall(r"['\"]([^'\"]+)['\"]", block.group(1))
                lines.append("- pyproject.toml dependencies: " + ", ".join(reqs[:40]))
        else:
            lines.append(f"- {name} is present (read it for dependency versions)")
    return lines


@dataclass
class ContextPack:
    markdown: str
    files: list[str]


_cache: dict[str, RepoIndex] = {}


def index_for(root: Path, max_age: float = 45) -> RepoIndex:
    """The repo index, rebuilt when it's older than `max_age` seconds so it
    keeps up with the agent's own edits."""
    key = str(root)
    cached = _cache.get(key)
    if cached is None or time.time() - cached.built_at > max_age:
        cached = _cache[key] = RepoIndex(root)
    return cached


def build(root: Path, query: str, budget: int = 24000, top: int = 12) -> ContextPack:
    """The context pack for `query` (an issue's title and body), as markdown
    no longer than about `budget` characters."""
    index = index_for(root)
    ranked = index.rank(query, top)
    terms = set(tokenize(query))
    paths = [p for p, _, _ in ranked]
    out = [f"# Code context ({len(index.files)} files indexed)"]

    if not ranked:
        out.append("No file matched the task's wording. Explore with list_dir and get_code_context.")
    else:
        out.append("\n## Relevant files (best match first)")
        for path, score, matched in ranked:
            info = index.files[path]
            out.append(f"- `{path}` ({info.lines} lines) - {', '.join(matched) or 'related'}")
            symbols = [s for s in info.symbols if terms.intersection(tokenize(s[1]))] or info.symbols[:6]
            for number, _name, signature in symbols[:8]:
                out.append(f"    L{number}: {signature}")

        out.append("\n## Dependency map")
        for path in paths[:8]:
            info = index.files[path]
            users = sorted(index.imported_by.get(path, ()))
            tests = index.tests_for(path)
            if not (info.imports or users or tests or info.external):
                continue
            out.append(f"- `{path}`")
            if info.imports:
                out.append("    imports: " + ", ".join(sorted(info.imports)[:10]))
            if users:
                out.append(f"    imported by ({len(users)}): " + ", ".join(users[:10]))
            if tests:
                out.append("    tests: " + ", ".join(tests[:4]))
            if info.external:
                out.append("    packages: " + ", ".join(sorted(info.external)[:12]))

    routes = []
    for path in paths + [p for p in index.files if p not in paths]:
        for number, method, route in index.files[path].routes:
            if path in paths or terms.intersection(tokenize(route)):
                routes.append(f"- {method} {route}  ({path}:{number})")
        if len(routes) >= 40:
            break
    specs = [p for p in index.files if _SPEC_NAME.search(p) or _FILE_ROUTE.search(p)]
    if routes or specs:
        out.append("\n## API definitions")
        out.extend(routes[:40])
        if specs:
            out.append("- schema / route files: " + ", ".join(f"`{p}`" for p in specs[:20]))

    out.append("\n## Repo layout")
    out.extend(_layout(index))

    manifests = _manifest_summary(index)
    if manifests:
        out.append("\n## Project dependencies")
        out.extend(manifests)

    text = "\n".join(out)
    if ranked:
        text += "\n\n## Excerpts"
        for path in paths[:5]:
            block = f"\n### {path}\n```\n{index.excerpt(path, terms)}\n```"
            if len(text) + len(block) > budget:
                break
            text += block
    if len(text) > budget:
        text = text[:budget] + "\n... [context truncated]"
    return ContextPack(text, paths)

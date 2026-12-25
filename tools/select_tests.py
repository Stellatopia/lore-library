"""Select the tests to run for a change.

The rules are in ``tools/test-selection.toml``: source path -> test files, the small
smoke set, and the paths that select the whole non-model suite explicitly.

    python3 tools/select_tests.py origin/feature/library-on-disk...HEAD \
        [--pr-body-file FILE | --pr-body-env VAR] [--run] [--list-file FILE] \
        [--only-under PREFIX | --exclude-under PREFIX]

The selection is the union of:

* the tests mapped to the changed files (plus the tests of their direct callers
  within ``lore_library/``, and the test modules that import a changed test helper);
  a deleted file is matched by its old path, and the callers of a deleted module
  are read from the old side of the range. ``[callers].narrow`` in the map lists
  private implementation modules whose ordinary edits do not add the tests of
  every direct caller; their related regressions are declared in the map itself.
  Deletion and rename keep the caller expansion from the old source graph;
* the acceptance-item tests named in the pull request body between the markers
  ``<!-- lorelibrary-acceptance-tests`` and ``-->``, one pytest node id per line;
* the tests named on the command line for a smoke run (``--smoke``).

``--only-under PREFIX`` and ``--exclude-under PREFIX`` partition the same selection
into two disjoint groups (for CI: ``tests/files`` and the remaining tests); an empty
group is reported as not run (exit code 0, never a fake test pass).

Documentation or comment-only changes select no tests: the doc checks of the map
are reported with the reason. Real-model tests are never selected.

Exit codes:
  0  a valid selection was produced (with --run: tests or doc checks passed)
  1  --run: the selected tests or doc checks failed
  2  usage, map or git error
  3  at least one changed file has no corresponding test in the map
  4  nothing changed in the range, or nothing was selected (never a pass)
"""

from __future__ import annotations

import argparse
import ast
import copy
import os
import re
import subprocess
import sys
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MAP = Path(__file__).resolve().with_name("test-selection.toml")

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_ERROR = 2
EXIT_UNMATCHED = 3
EXIT_EMPTY = 4

REAL_MODEL_TESTS = ("tests/test_llm_pipeline.py", "tests/files/test_llm_live.py")
ACCEPTANCE_OPEN = "<!-- lorelibrary-acceptance-tests"
ACCEPTANCE_RE = re.compile(r"<!--\s*lorelibrary-acceptance-tests\s*\n(.*?)-->", re.DOTALL)
ACCEPTANCE_ITEM_RE = re.compile(r"^[A-Za-z0-9_./:-]+$")
ACCEPTANCE_WHITELIST = "[A-Za-z0-9_./:-]"


class SelectionError(Exception):
    """A usage, map or git error (exit code 2)."""


class NoChanges(Exception):
    """The range contains no changed files (exit code 4)."""


class EmptySelection(Exception):
    """The change matched no tests at all (exit code 4)."""


@dataclass
class Selection:
    changed: list[str] = field(default_factory=list)
    selected: list[str] = field(default_factory=list)
    mapped: dict[str, list[str]] = field(default_factory=dict)
    callers: list[tuple[str, str, list[str]]] = field(default_factory=list)
    acceptance: list[str] = field(default_factory=list)
    skipped_acceptance: list[str] = field(default_factory=list)
    all_reason: str | None = None
    docs: list[str] = field(default_factory=list)
    doc_reason: str = ""
    doc_commands: list[list[str]] = field(default_factory=list)
    unmatched: list[str] = field(default_factory=list)
    smoke: bool = False

    @property
    def code_changed(self) -> bool:
        return any(path not in self.docs for path in self.changed)


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-c", f"safe.directory={root.resolve()}", "-C", str(root), *args],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise SelectionError(f"git {' '.join(args)} 失败：{result.stderr.strip()}")
    return result.stdout


def load_map(map_path: Path) -> dict:
    try:
        with map_path.open("rb") as handle:
            config = tomllib.load(handle)
    except OSError as error:
        raise SelectionError(f"对应关系文件读不到：{map_path}（{error}）") from error
    except tomllib.TOMLDecodeError as error:
        raise SelectionError(f"对应关系文件不是合法的 TOML：{map_path}（{error}）") from error
    for section in ("paths", "all", "doc", "smoke"):
        if section not in config:
            raise SelectionError(f"对应关系文件缺少 [{section}]：{map_path}")
    callers = config.get("callers", {})
    if not isinstance(callers, dict):
        raise SelectionError(f"对应关系文件的 [callers] 必须是表：{map_path}")
    narrow = callers.get("narrow", [])
    if not isinstance(narrow, list) or not all(isinstance(path, str) for path in narrow):
        raise SelectionError(f"对应关系文件的 [callers].narrow 必须是路径列表：{map_path}")
    return config


def _diff_names(root: Path, range_spec: str, diff_filter: str) -> list[str]:
    output = _git(
        root,
        "diff",
        "--name-only",
        "-z",
        "--no-renames",
        f"--diff-filter={diff_filter}",
        range_spec,
    )
    return sorted({path for path in output.split("\0") if path})


def changed_files(root: Path, range_spec: str) -> list[str]:
    return _diff_names(root, range_spec, "ACMRD")


def deleted_files(root: Path, range_spec: str) -> set[str]:
    return set(_diff_names(root, range_spec, "D"))


def _range_sides(range_spec: str) -> tuple[str | None, str | None]:
    if "..." in range_spec:
        left, right = range_spec.split("...", 1)
        return left or None, right or None
    if ".." in range_spec:
        left, right = range_spec.split("..", 1)
        return left or None, right or None
    return range_spec, None


def old_ref(root: Path, range_spec: str) -> str:
    left, right = _range_sides(range_spec)
    if left is None:
        raise SelectionError(f"提交范围缺少左侧：{range_spec}")
    if "..." in range_spec:
        if right is None:
            raise SelectionError(f"提交范围缺少右侧：{range_spec}")
        return _git(root, "merge-base", left, right).strip()
    return left


def _tree_files(root: Path, ref: str, prefix: str) -> list[str]:
    output = _git(root, "ls-tree", "-r", "--name-only", "-z", ref, "--", prefix)
    return [path for path in output.split("\0") if path]


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def _show(root: Path, ref: str, path: str) -> str | None:
    result = subprocess.run(
        ["git", "-c", f"safe.directory={root.resolve()}", "-C", str(root), "show", f"{ref}:{path}"],
        capture_output=True,
        text=True,
    )
    return result.stdout if result.returncode == 0 else None


def _new_text(root: Path, range_spec: str, path: str) -> str | None:
    _, right = _range_sides(range_spec)
    if right is not None:
        text = _show(root, right, path)
        if text is not None:
            return text
    target = root / path
    if not target.is_file():
        return None
    return target.read_text(encoding="utf-8")


def _strip_docstrings(tree: ast.AST) -> ast.AST:
    tree = copy.deepcopy(tree)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                node.body = node.body[1:] or [ast.Pass()]
    return tree


def _ast_signature(text: str) -> str | None:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    return ast.dump(_strip_docstrings(tree), include_attributes=False)


def _python_code_unchanged(root: Path, range_spec: str, path: str) -> bool:
    """Whether a Python file changed only in comments, docstrings or whitespace."""
    old_text = _show(root, old_ref(root, range_spec), path)
    new_text = _new_text(root, range_spec, path)
    if old_text is None or new_text is None:
        return False
    old_signature = _ast_signature(old_text)
    return old_signature is not None and old_signature == _ast_signature(new_text)


def _is_doc_path(path: str, doc: dict) -> bool:
    if any(path.startswith(prefix) for prefix in doc.get("paths", [])):
        return True
    if path in doc.get("files", []):
        return True
    return any(path.endswith(ext) for ext in doc.get("extensions", []))


def _matching_keys(path: str, table: dict) -> list[str]:
    keys = []
    for key in table:
        if key.endswith("/"):
            if path.startswith(key):
                keys.append(key)
        elif path == key:
            keys.append(key)
    return keys


def _matches_prefix(path: str, prefixes: list[str]) -> bool:
    for item in prefixes:
        if item.endswith("/"):
            if path.startswith(item):
                return True
        elif path == item:
            return True
    return False


def _all_test_files(root: Path) -> list[str]:
    tests_dir = root / "tests"
    if not tests_dir.is_dir():
        return []
    files = []
    for path in tests_dir.rglob("test_*.py"):
        rel = path.relative_to(root).as_posix()
        if rel not in REAL_MODEL_TESTS:
            files.append(rel)
    return sorted(files)


def _dotted_candidates(rel_to_tests: str) -> set[str]:
    dotted = rel_to_tests[:-3].replace("/", ".")
    parts = dotted.split(".")
    candidates = {".".join(parts[i:]) for i in range(len(parts))}
    candidates.add("tests." + dotted)
    return candidates


def _test_import_graph(root: Path, ref: str | None = None) -> dict[str, set[str]]:
    """Reverse import edges among files below tests/ (imported -> importers)."""
    tests_dir = root / "tests"
    if ref is None:
        if not tests_dir.is_dir():
            return {}
        files = [path.relative_to(tests_dir).as_posix() for path in sorted(tests_dir.rglob("*.py"))]
        texts = {rel: _read_text(tests_dir / rel) for rel in files}
    else:
        files = [path[len("tests/") :] for path in _tree_files(root, ref, "tests/") if path.endswith(".py")]
        texts = {rel: _show(root, ref, f"tests/{rel}") for rel in files}
    candidates = {rel: _dotted_candidates(rel) for rel in files}
    imports: dict[str, set[str]] = {}
    for rel in files:
        text = texts.get(rel)
        if text is None:
            imports[rel] = set()
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            imports[rel] = set()
            continue
        names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                names.add(node.module)
                for alias in node.names:
                    names.add(f"{node.module}.{alias.name}")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    names.add(alias.name)
        imports[rel] = names
    reverse: dict[str, set[str]] = {rel: set() for rel in imports}
    for src, names in imports.items():
        for dst, names_of_dst in candidates.items():
            if src != dst and names & names_of_dst:
                reverse[dst].add(src)
    return reverse


def _affected_test_files(root: Path, rel_to_tests: str, ref: str | None = None) -> list[str]:
    reverse = _test_import_graph(root, ref)
    seen = {rel_to_tests}
    queue = [rel_to_tests]
    while queue:
        current = queue.pop(0)
        for importer in reverse.get(current, ()):
            if importer not in seen:
                seen.add(importer)
                queue.append(importer)
    affected = []
    for rel in seen:
        if Path(rel).name.startswith("test_"):
            full = f"tests/{rel}"
            if full not in REAL_MODEL_TESTS and (root / full).is_file():
                affected.append(full)
    return sorted(affected)


def _source_imports(text: str) -> list[str]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    candidates: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            if not node.module.startswith("lore_library"):
                continue
            candidates.append(node.module)
            candidates.extend(f"{node.module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Import):
            candidates.extend(alias.name for alias in node.names if alias.name.startswith("lore_library"))
    return candidates


def _source_graph(root: Path, ref: str | None = None) -> dict[str, set[str]]:
    """Direct importers within lore_library: changed module -> importing modules."""
    base = root / "lore_library"
    if ref is None:
        if not base.is_dir():
            return {}
        files = [path.relative_to(root).as_posix() for path in sorted(base.rglob("*.py"))]
    else:
        files = sorted(path for path in _tree_files(root, ref, "lore_library/") if path.endswith(".py"))
    modules: dict[str, str] = {}
    for rel in files:
        module = "lore_library." + rel[len("lore_library/") : -3].replace("/", ".")
        if module.endswith(".__init__"):
            module = module[: -len(".__init__")]
        modules[rel] = module
    by_module = {module: rel for rel, module in modules.items()}
    reverse: dict[str, set[str]] = {rel: set() for rel in modules}
    for rel in files:
        text = _read_text(root / rel) if ref is None else _show(root, ref, rel)
        if text is None:
            continue
        for candidate in _source_imports(text):
            target = by_module.get(candidate)
            if target is not None and target != rel:
                reverse[target].add(rel)
    return reverse


def _tests_for_path(path: str, paths: dict) -> tuple[bool, list[str]]:
    keys = _matching_keys(path, paths)
    if not keys:
        return False, []
    tests: list[str] = []
    for key in keys:
        tests.extend(paths[key])
    return True, tests


def parse_acceptance(body: str) -> list[str]:
    items: list[str] = []
    for block in ACCEPTANCE_RE.findall(body):
        for raw in block.splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith(("- ", "* ")):
                line = line[2:].strip()
            if line.startswith("`") and line.endswith("`") and len(line) > 1:
                line = line[1:-1].strip()
            if line:
                items.append(line)
    if ACCEPTANCE_OPEN in body and not items:
        raise SelectionError("PR 正文的验收项用例标记里没有用例")
    return items


def _add_unique(target: list[str], items) -> None:
    for item in items:
        if item not in target:
            target.append(item)


def _check_acceptance_path(root: Path, item: str) -> None:
    path = Path(item.split("::", 1)[0])
    if not path.is_relative_to("tests") or ".." in path.parts:
        raise SelectionError(f"验收项须使用 tests/ 下不含 .. 的相对路径：{item}")
    try:
        target = (root / path).resolve(strict=True)
    except FileNotFoundError as error:
        raise SelectionError(f"PR 正文点名的验收项用例不存在：{item}") from error
    except (OSError, RuntimeError) as error:
        raise SelectionError(f"无法解析 tests/ 下的验收项路径：{item}") from error
    if not target.is_relative_to(root / "tests"):
        raise SelectionError(f"验收项路径解析后超出本仓 tests/ 目录：{item}")
    if not target.is_file():
        raise SelectionError(f"PR 正文点名的验收项用例不存在：{item}")


def select(
    root: Path,
    config: dict,
    range_spec: str | None,
    *,
    pr_body: str | None = None,
    smoke: bool = False,
) -> Selection:
    root = root.resolve()
    result = Selection()
    if smoke:
        result.smoke = True
        result.selected = list(dict.fromkeys(config["smoke"].get("tests", [])))
        if not result.selected:
            raise EmptySelection("冒烟集是空的（不会当作通过）")
        return result

    if not range_spec:
        raise SelectionError("需要一个提交范围，例如 origin/feature/library-on-disk...HEAD")

    changed = changed_files(root, range_spec)
    if not changed:
        raise NoChanges("提交范围内没有改动文件（不会当作通过）")
    result.changed = changed
    deleted = deleted_files(root, range_spec)

    paths = config["paths"]
    support = config.get("support", {})
    narrowed_callers = set(config.get("callers", {}).get("narrow", []))
    all_cfg = config["all"]
    doc_cfg = config["doc"]
    result.doc_reason = doc_cfg.get("reason", "")
    result.doc_commands = [list(cmd) for cmd in doc_cfg.get("commands", [])]

    source_callers: dict[str, set[str]] | None = None
    old_source_callers: dict[str, set[str]] | None = None
    for path in changed:
        if path.endswith(".py") and _python_code_unchanged(root, range_spec, path):
            result.docs.append(path)
            continue

        if _matches_prefix(path, all_cfg.get("paths", [])):
            excluded = set(all_cfg.get("exclude", []))
            tests = [t for t in _all_test_files(root) if t not in excluded]
            result.all_reason = all_cfg.get("reason", "")
            result.mapped.setdefault(path, [])
            _add_unique(result.mapped[path], tests)
            _add_unique(result.selected, tests)
            continue

        matched, tests = _tests_for_path(path, paths)
        if matched:
            result.mapped.setdefault(path, [])
            _add_unique(result.mapped[path], tests)
            _add_unique(result.selected, tests)
            if (
                path.startswith("lore_library/")
                and path.endswith(".py")
                and (path not in narrowed_callers or path in deleted)
            ):
                if path in deleted:
                    if old_source_callers is None:
                        old_source_callers = _source_graph(root, old_ref(root, range_spec))
                    callers = old_source_callers.get(path, set())
                else:
                    if source_callers is None:
                        source_callers = _source_graph(root)
                    callers = source_callers.get(path, set())
                for caller_path in sorted(callers):
                    caller_matched, caller_tests = _tests_for_path(caller_path, paths)
                    if caller_matched and caller_tests:
                        result.callers.append((path, caller_path, caller_tests))
                        _add_unique(result.selected, caller_tests)
            continue

        if path.startswith("tests/") and path.endswith(".py"):
            rel_to_tests = path[len("tests/") :]
            if path in support:
                tests = list(support[path])
            elif path in deleted:
                tests = _affected_test_files(root, rel_to_tests, old_ref(root, range_spec))
            else:
                tests = _affected_test_files(root, rel_to_tests)
            if tests:
                result.mapped.setdefault(path, [])
                _add_unique(result.mapped[path], tests)
                _add_unique(result.selected, tests)
                continue

        if _is_doc_path(path, doc_cfg):
            result.docs.append(path)
            continue

        result.unmatched.append(path)

    if pr_body:
        for item in parse_acceptance(pr_body):
            if not ACCEPTANCE_ITEM_RE.fullmatch(item):
                result.skipped_acceptance.append(item)
                continue
            _check_acceptance_path(root, item)
            result.acceptance.append(item)
        _add_unique(result.selected, result.acceptance)

    if result.unmatched:
        return result
    if not result.selected and result.code_changed:
        raise EmptySelection("改动没有选中任何用例（不会当作通过）")
    if result.selected:
        result.selected = _drop_redundant_nodes(result.selected)
    return result


def _drop_redundant_nodes(items: list[str]) -> list[str]:
    files = {item for item in items if "::" not in item}
    kept = []
    for item in items:
        if "::" in item and item.split("::", 1)[0] in files:
            continue
        kept.append(item)
    return sorted(kept)


def _under_prefix(item: str, prefix: str) -> bool:
    path = item.split("::", 1)[0]
    directory = prefix.rstrip("/") + "/"
    return path == prefix or path.startswith(directory)


def _write_list(path: Path, items: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"{item}\n" for item in items), encoding="utf-8")


def _doc_env() -> dict[str, str]:
    env = dict(os.environ)
    bindir = str(Path(sys.executable).parent)
    env["PATH"] = bindir + os.pathsep + env.get("PATH", "")
    return env


def run_doc_checks(root: Path, commands: list[list[str]]) -> int:
    env = _doc_env()
    started = time.monotonic()
    for command in commands:
        print(f"文档检查：{' '.join(command)}")
        result = subprocess.run(command, cwd=root, env=env)
        if result.returncode != 0:
            elapsed = time.monotonic() - started
            print(f"文档检查失败（退出码 {result.returncode}），耗时 {elapsed:.2f}s")
            return EXIT_FAILED
    elapsed = time.monotonic() - started
    print(f"文档检查通过（{len(commands)} 条命令，耗时 {elapsed:.2f}s）")
    return EXIT_OK


def run_pytest(root: Path, items: list[str]) -> tuple[int, float]:
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        "--rootdir",
        str(root),
    ]
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        command += ["-c", str(pyproject)]
    command += ["-m", "not llm and not llm_basic and not llm_integration", *items]
    started = time.monotonic()
    result = subprocess.run(command, cwd=root, env=_doc_env())
    elapsed = time.monotonic() - started
    return (EXIT_OK if result.returncode == 0 else EXIT_FAILED), elapsed


def _read_pr_body(args: argparse.Namespace) -> str | None:
    if args.pr_body_file and args.pr_body_env:
        raise SelectionError("--pr-body-file 和 --pr-body-env 只能给一个")
    if args.pr_body_file:
        try:
            return Path(args.pr_body_file).read_text(encoding="utf-8")
        except OSError as error:
            raise SelectionError(f"PR 正文文件读不到：{args.pr_body_file}（{error}）") from error
    if args.pr_body_env:
        value = os.environ.get(args.pr_body_env)
        if value is None:
            raise SelectionError(f"环境变量没有 PR 正文：{args.pr_body_env}")
        return value
    return None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="select_tests.py",
        description="按改动选测试。输出选中的测试，--run 直接执行。",
        epilog=(
            "退出码：0 选中有效（--run 时测试通过）；1 --run 时测试或文档检查失败；"
            "2 用法/对应关系/git 错误；3 有改动文件没有对应的用例；"
            "4 范围内没有改动或没有选中任何用例（不会当作通过）。"
        ),
    )
    parser.add_argument(
        "range",
        nargs="?",
        help="提交范围，例如 origin/feature/library-on-disk...HEAD（右侧为 HEAD 或给定提交）",
    )
    parser.add_argument("--map", default=str(DEFAULT_MAP), help="对应关系 TOML 文件")
    parser.add_argument("--root", default=str(ROOT), help="仓库根目录（默认本仓库）")
    parser.add_argument("--pr-body-file", help="从文件读 PR 正文，取出验收项用例")
    parser.add_argument("--pr-body-env", help="从环境变量读 PR 正文，取出验收项用例")
    parser.add_argument("--smoke", action="store_true", help="只选冒烟集")
    parser.add_argument("--run", action="store_true", help="直接执行选中的用例或文档检查")
    parser.add_argument("--list-file", help="把选中的测试逐行写到这个文件")
    filters = parser.add_mutually_exclusive_group()
    filters.add_argument(
        "--only-under",
        help="只保留这个路径下的选中用例（例：tests/files）；被过滤为空时报告未执行且退出 0",
    )
    filters.add_argument(
        "--exclude-under",
        help="只保留不在这个路径下的选中用例（例：tests/files）；被过滤为空时报告未执行且退出 0",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.smoke and not args.range:
        parser.error("需要提交范围，或者用 --smoke 选冒烟集")
    if args.smoke and (args.pr_body_file or args.pr_body_env):
        parser.error("--smoke 不能和 PR 正文选项一起用")
    root = Path(args.root).resolve()
    try:
        config = load_map(Path(args.map).resolve())
        pr_body = None if args.smoke else _read_pr_body(args)
        selection = select(
            root,
            config,
            args.range,
            pr_body=pr_body,
            smoke=args.smoke,
        )
    except SelectionError as error:
        print(f"选测错误：{error}", file=sys.stderr)
        return EXIT_ERROR
    except NoChanges as error:
        if args.list_file:
            _write_list(Path(args.list_file), [])
        print(str(error))
        return EXIT_EMPTY
    except EmptySelection as error:
        if args.list_file:
            _write_list(Path(args.list_file), [])
        print(str(error))
        return EXIT_EMPTY

    selected = list(selection.selected)
    if args.only_under:
        selected = [item for item in selected if _under_prefix(item, args.only_under)]
    elif args.exclude_under:
        selected = [item for item in selected if not _under_prefix(item, args.exclude_under)]
    if args.list_file:
        _write_list(Path(args.list_file), selected)

    if selection.unmatched:
        _print_report(selection, selected)
        print("有改动文件未匹配到用例（退出码 3，不会当作通过）")
        return EXIT_UNMATCHED

    if (args.only_under or args.exclude_under) and not selected:
        scope = f"落在 {args.only_under} 下" if args.only_under else f"落在 {args.exclude_under} 之外"
        if selection.smoke or selection.code_changed:
            print(f"没有{scope}的选中用例，未执行（不算运行了测试）")
            return EXIT_OK
        print("只有文档改动；文档检查由静态检查负责，这里未执行测试（不算运行了测试）")
        return EXIT_OK

    _print_report(selection, selected)

    doc_only = not selected and not selection.code_changed and bool(selection.docs)
    if not selected and not doc_only:
        print("没有选中任何用例（不会当作通过）")
        return EXIT_EMPTY

    if not args.run:
        return EXIT_OK

    if doc_only:
        if not selection.doc_commands:
            print("文档改动没有配置文档检查命令（不会当作通过）")
            return EXIT_EMPTY
        return run_doc_checks(root, selection.doc_commands)

    code, elapsed = run_pytest(root, selected)
    status = "通过" if code == EXIT_OK else "失败"
    print(f"选测执行：{len(selected)} 项，耗时 {elapsed:.2f}s，结果：{status}")
    return code


def _print_report(selection: Selection, selected: list[str]) -> None:
    if selection.smoke:
        print(f"冒烟集（{len(selected)} 项）：")
        for item in selected:
            print(f"  {item}")
        return
    print(f"改动文件（{len(selection.changed)}）：")
    for path in selection.changed:
        print(f"  {path}")
    if selection.all_reason:
        print(f"全量选择原因：{selection.all_reason}")
    if selection.mapped:
        print("按改动选中的用例：")
        for path, tests in selection.mapped.items():
            if tests:
                print(f"  {path} -> {len(tests)} 个测试文件")
            else:
                print(f"  {path} -> 没有对应测试")
    if selection.callers:
        print("直接受影响的调用方：")
        for changed_path, caller_path, tests in selection.callers:
            print(f"  {changed_path} 的调用方 {caller_path} -> {', '.join(tests)}")
    if selection.acceptance:
        print("PR 正文点名的验收项用例：")
        for item in selection.acceptance:
            print(f"  {item}")
    if selection.skipped_acceptance:
        print("PR 正文验收项里字符不合法、已跳过的：")
        for item in selection.skipped_acceptance:
            print(f"  {item}（不在白名单 {ACCEPTANCE_WHITELIST} 内）")
    if selection.docs:
        print(f"文档改动（{len(selection.docs)}）：理由：{selection.doc_reason}")
        for path in selection.docs:
            print(f"  {path}")
        for command in selection.doc_commands:
            print(f"  文档检查：{' '.join(command)}")
    if selection.unmatched:
        print(f"未匹配到用例的改动文件（{len(selection.unmatched)}）：")
        for path in selection.unmatched:
            print(f"  {path}")
    print(f"选中的用例（{len(selected)}）：")
    for item in selected:
        print(f"  {item}")


if __name__ == "__main__":
    raise SystemExit(main())

"""The test selector: path-to-test mapping, acceptance items, smoke set and exit codes."""

import ast
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tools import select_tests
from tools.select_tests import REAL_MODEL_TESTS, SelectionError, load_map, parse_acceptance

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools/select_tests.py"
MAP = ROOT / "tools/test-selection.toml"

GIT = [
    "git",
    "-c",
    "user.name=Selection Test",
    "-c",
    "user.email=selection@example.invalid",
    "-c",
    "commit.gpgsign=false",
    "-c",
    "init.defaultBranch=main",
]


def git(repo, *args):
    subprocess.run([*GIT, "-C", str(repo), *args], check=True, capture_output=True, text=True)


def write(repo, rel, text):
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


TEMPLATE_MAP = """\
[paths]
"lore_library/a.py" = ["tests/test_a.py"]
"lore_library/b.py" = ["tests/test_b.py"]
"lore_library/c.py" = ["tests/test_c.py"]
"lore_library/empty.py" = []
"lore_library/pkg/" = ["tests/test_pkg.py"]

[all]
paths = ["deps.txt"]
exclude = ["tests/test_model.py"]
reason = "all-reason"

[doc]
extensions = [".md", ".rst", ".txt"]
paths = ["docs/"]
files = ["LICENSE"]
reason = "doc-reason"
commands = [["sh", "-c", "printf ran > doccheck.out"]]

[support]
"tests/helper.py" = ["tests/test_a.py"]

[smoke]
tests = ["tests/test_c.py::test_c"]
"""


@pytest.fixture
def repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    files = {
        "lore_library/__init__.py": "",
        "lore_library/a.py": "def one():\n    return 1\n",
        "lore_library/b.py": "def two():\n    return 2\n",
        "lore_library/c.py": ("from lore_library.a import one\n\n\ndef three():\n    return one()\n"),
        "lore_library/empty.py": "X = 1\n",
        "lore_library/pkg/__init__.py": "",
        "lore_library/pkg/x.py": "X = 3\n",
        "tests/test_a.py": "def test_one():\n    assert True\n",
        "tests/test_b.py": "def test_two():\n    assert True\n",
        "tests/test_c.py": "def test_c():\n    assert True\n",
        "tests/test_pkg.py": "def test_pkg():\n    assert True\n",
        "tests/test_user.py": "from test_a import test_one  # noqa: F401\n",
        "tests/test_model.py": "def test_model():\n    assert True\n",
        "tests/helper.py": "HELPER = 1\n",
        "README.md": "# Demo\n",
        "LICENSE": "MIT\n",
        "notes.bin": "opaque\n",
        "deps.txt": "deps\n",
        "pyproject.toml": '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
    }
    for rel, text in files.items():
        write(repo, rel, text)
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "baseline")
    map_path = tmp_path / "map.toml"
    map_path.write_text(TEMPLATE_MAP, encoding="utf-8")
    return repo, map_path


def commit(repo, rel, text, message="change"):
    write(repo, rel, text)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message)


def run(repo, map_path, *args, env=None):
    command = [
        sys.executable,
        str(SCRIPT),
        "--root",
        str(repo),
        "--map",
        str(map_path),
        *args,
    ]
    environment = dict(os.environ)
    if env:
        environment.update(env)
    return subprocess.run(command, capture_output=True, text=True, env=environment, cwd=str(repo))


def selected_lines(output):
    match = re.search(r"(?:选中的用例|冒烟集)（\d+[^）]*）：\n(.*)\Z", output, re.S)
    if not match:
        return []
    return [line.strip() for line in match.group(1).splitlines() if line.strip()]


def test_one_module_selects_its_tests_and_direct_source_callers(repo):
    repo, map_path = repo
    commit(repo, "lore_library/a.py", "def one():\n    return 10\n")
    result = run(repo, map_path, "HEAD~1...HEAD")
    assert result.returncode == 0, result.stdout + result.stderr
    tests = selected_lines(result.stdout)
    assert tests == ["tests/test_a.py", "tests/test_c.py"]
    assert "直接受影响的调用方" in result.stdout
    assert "lore_library/c.py" in result.stdout


def test_two_modules_select_the_union_of_their_tests(repo):
    repo, map_path = repo
    write(repo, "lore_library/a.py", "def one():\n    return 11\n")
    write(repo, "lore_library/b.py", "def two():\n    return 22\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "two modules")
    result = run(repo, map_path, "HEAD~1...HEAD")
    assert result.returncode == 0, result.stdout + result.stderr
    assert selected_lines(result.stdout) == [
        "tests/test_a.py",
        "tests/test_b.py",
        "tests/test_c.py",
    ]


def test_documentation_change_selects_no_tests_and_runs_only_doc_checks(repo):
    repo, map_path = repo
    commit(repo, "README.md", "# Demo\n\nMore docs.\n")
    result = run(repo, map_path, "HEAD~1...HEAD")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "doc-reason" in result.stdout
    assert "README.md" in result.stdout
    assert "选中的用例（0）" in result.stdout
    assert selected_lines(result.stdout) == []

    listed = repo.parent / "listed.txt"
    result = run(repo, map_path, "HEAD~1...HEAD", "--list-file", str(listed))
    assert result.returncode == 0
    assert listed.read_text(encoding="utf-8") == ""

    result = run(repo, map_path, "HEAD~1...HEAD", "--run")
    assert result.returncode == 0, result.stdout + result.stderr
    assert (repo / "doccheck.out").read_text(encoding="utf-8") == "ran"
    assert "文档检查通过" in result.stdout


def test_a_comment_only_python_change_is_documentation(repo):
    repo, map_path = repo
    commit(repo, "lore_library/a.py", "# a comment only\ndef one():\n    return 1\n")
    result = run(repo, map_path, "HEAD~1...HEAD")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "lore_library/a.py" in result.stdout
    assert "doc-reason" in result.stdout
    assert selected_lines(result.stdout) == []


def test_a_changed_file_without_a_test_is_reported_with_its_own_exit_code(repo):
    repo, map_path = repo
    commit(repo, "notes.bin", "opaque 2\n")
    result = run(repo, map_path, "HEAD~1...HEAD")
    assert result.returncode == 3, result.stdout + result.stderr
    assert "notes.bin" in result.stdout
    assert result.returncode not in (0, 1)


def test_no_changes_is_not_a_pass(repo):
    repo, map_path = repo
    result = run(repo, map_path, "HEAD...HEAD")
    assert result.returncode == 4, result.stdout + result.stderr
    assert "没有改动" in result.stdout


def test_an_unmatched_file_does_not_pass_even_when_filtered(repo):
    repo, map_path = repo
    commit(repo, "notes.bin", "opaque 3\n")
    result = run(repo, map_path, "HEAD~1...HEAD", "--only-under", "tests/files")
    assert result.returncode == 3, result.stdout + result.stderr
    assert "notes.bin" in result.stdout


def test_an_empty_mapping_is_not_a_pass(repo):
    repo, map_path = repo
    commit(repo, "lore_library/empty.py", "X = 2\n")
    result = run(repo, map_path, "HEAD~1...HEAD")
    assert result.returncode == 4, result.stdout + result.stderr
    assert "没有选中任何用例" in result.stdout


def test_the_all_paths_section_selects_every_non_model_test(repo):
    repo, map_path = repo
    commit(repo, "deps.txt", "deps 2\n")
    result = run(repo, map_path, "HEAD~1...HEAD")
    assert result.returncode == 0, result.stdout + result.stderr
    assert selected_lines(result.stdout) == [
        "tests/test_a.py",
        "tests/test_b.py",
        "tests/test_c.py",
        "tests/test_pkg.py",
        "tests/test_user.py",
    ]
    assert "all-reason" in result.stdout
    assert "tests/test_model.py" not in result.stdout.split("选中的用例", 1)[1]


def test_a_dynamic_test_helper_uses_the_support_list(repo):
    repo, map_path = repo
    commit(repo, "tests/helper.py", "HELPER = 2\n")
    result = run(repo, map_path, "HEAD~1...HEAD")
    assert result.returncode == 0, result.stdout + result.stderr
    assert selected_lines(result.stdout) == ["tests/test_a.py"]


def test_changing_a_test_module_selects_tests_that_import_it(repo):
    repo, map_path = repo
    commit(repo, "tests/test_a.py", "def helper():\n    return 1\n\ndef test_one():\n    assert True\n")
    result = run(repo, map_path, "HEAD~1...HEAD")
    assert result.returncode == 0, result.stdout + result.stderr
    assert selected_lines(result.stdout) == ["tests/test_a.py", "tests/test_user.py"]


def test_deleting_a_module_selects_its_tests_and_old_direct_importers(repo):
    repo, map_path = repo
    git(repo, "rm", "-q", "lore_library/a.py")
    git(repo, "commit", "-qm", "delete a")
    result = run(repo, map_path, "HEAD~1...HEAD")
    assert result.returncode == 0, result.stdout + result.stderr
    assert selected_lines(result.stdout) == ["tests/test_a.py", "tests/test_c.py"]
    assert "直接受影响的调用方" in result.stdout
    assert "lore_library/c.py" in result.stdout


def test_deleting_several_modules_builds_the_old_source_graph_once(repo, monkeypatch):
    repo, map_path = repo
    git(repo, "rm", "-q", "lore_library/a.py", "lore_library/b.py")
    git(repo, "commit", "-qm", "delete a and b")
    graph_calls = []
    original = select_tests._source_graph

    def counting_source_graph(root, ref=None):
        graph_calls.append(ref)
        return original(root, ref)

    monkeypatch.setattr(select_tests, "_source_graph", counting_source_graph)
    result = select_tests.select(repo, load_map(map_path), "HEAD~1...HEAD")
    assert len(graph_calls) == 1
    assert graph_calls[0] == select_tests.old_ref(repo, "HEAD~1...HEAD")
    assert result.selected == ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py"]


def test_batch_deleting_modules_selects_the_same_tests_as_deleting_them_one_by_one(repo):
    repo, map_path = repo
    config = load_map(map_path)
    modules = ["lore_library/a.py", "lore_library/b.py"]

    git(repo, "rm", "-q", *modules)
    git(repo, "commit", "-qm", "delete together")
    batch = select_tests.select(repo, config, "HEAD~1...HEAD")

    git(repo, "reset", "--hard", "-q", "HEAD~1")
    one_by_one = set()
    for module in modules:
        git(repo, "rm", "-q", module)
        git(repo, "commit", "-qm", f"delete {module}")
        one_by_one.update(select_tests.select(repo, config, "HEAD~1...HEAD").selected)
        git(repo, "reset", "--hard", "-q", "HEAD~1")

    assert batch.selected == sorted(one_by_one)


def test_renaming_a_module_across_directories_selects_old_and_new_locations(repo):
    repo, map_path = repo
    git(repo, "mv", "lore_library/a.py", "lore_library/pkg/a.py")
    git(repo, "commit", "-qm", "move a into pkg")
    result = run(repo, map_path, "HEAD~1...HEAD")
    assert result.returncode == 0, result.stdout + result.stderr
    assert selected_lines(result.stdout) == [
        "tests/test_a.py",
        "tests/test_c.py",
        "tests/test_pkg.py",
    ]
    assert "lore_library/a.py" in result.stdout
    assert "lore_library/pkg/a.py" in result.stdout
    assert "直接受影响的调用方" in result.stdout
    assert "lore_library/c.py" in result.stdout


def test_deleting_a_test_module_selects_the_existing_tests_that_import_it(repo):
    repo, map_path = repo
    git(repo, "rm", "-q", "tests/test_a.py")
    git(repo, "commit", "-qm", "delete test_a")
    result = run(repo, map_path, "HEAD~1...HEAD")
    assert result.returncode == 0, result.stdout + result.stderr
    assert selected_lines(result.stdout) == ["tests/test_user.py"]


def test_deleting_a_test_helper_uses_the_support_list(repo):
    repo, map_path = repo
    git(repo, "rm", "-q", "tests/helper.py")
    git(repo, "commit", "-qm", "delete helper")
    result = run(repo, map_path, "HEAD~1...HEAD")
    assert result.returncode == 0, result.stdout + result.stderr
    assert selected_lines(result.stdout) == ["tests/test_a.py"]


def test_deleting_an_unmapped_file_is_reported_with_exit_code_three(repo):
    repo, map_path = repo
    git(repo, "rm", "-q", "notes.bin")
    git(repo, "commit", "-qm", "delete notes")
    result = run(repo, map_path, "HEAD~1...HEAD")
    assert result.returncode == 3, result.stdout + result.stderr
    assert "notes.bin" in result.stdout


def test_deleting_a_doc_file_runs_only_doc_checks(repo):
    repo, map_path = repo
    git(repo, "rm", "-q", "README.md")
    git(repo, "commit", "-qm", "delete readme")
    result = run(repo, map_path, "HEAD~1...HEAD")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "README.md" in result.stdout
    assert selected_lines(result.stdout) == []
    result = run(repo, map_path, "HEAD~1...HEAD", "--run")
    assert result.returncode == 0, result.stdout + result.stderr
    assert (repo / "doccheck.out").read_text(encoding="utf-8") == "ran"


@pytest.mark.parametrize("transport", ["file", "env"])
def test_acceptance_tests_named_in_the_pr_body_are_added(repo, tmp_path, transport):
    repo, map_path = repo
    commit(repo, "lore_library/a.py", "def one():\n    return 12\n")
    body = "Some PR text.\n<!-- lorelibrary-acceptance-tests\n- `tests/test_b.py::test_two`\n-->\n"
    if transport == "file":
        path = tmp_path / "pr-body.md"
        path.write_text(body, encoding="utf-8")
        result = run(repo, map_path, "HEAD~1...HEAD", "--pr-body-file", str(path))
    else:
        result = run(repo, map_path, "HEAD~1...HEAD", "--pr-body-env", "PR_BODY", env={"PR_BODY": body})
    assert result.returncode == 0, result.stdout + result.stderr
    assert selected_lines(result.stdout) == [
        "tests/test_a.py",
        "tests/test_b.py::test_two",
        "tests/test_c.py",
    ]


def test_acceptance_parsing_names_node_ids_and_markers():
    body = "x\n<!-- lorelibrary-acceptance-tests\n# comment\n`tests/a.py::test_a`\n- tests/b.py\n-->\n"
    assert parse_acceptance(body) == ["tests/a.py::test_a", "tests/b.py"]
    with pytest.raises(SelectionError):
        parse_acceptance("<!-- lorelibrary-acceptance-tests\n# only a comment\n-->")


def test_a_missing_acceptance_test_is_a_usage_error(repo, tmp_path):
    repo, map_path = repo
    commit(repo, "lore_library/a.py", "def one():\n    return 13\n")
    path = tmp_path / "pr-body.md"
    path.write_text("<!-- lorelibrary-acceptance-tests\ntests/missing.py::test_x\n-->\n", encoding="utf-8")
    result = run(repo, map_path, "HEAD~1...HEAD", "--pr-body-file", str(path))
    assert result.returncode == 2
    assert "验收项用例不存在" in result.stderr


def test_acceptance_keeps_a_nested_pytest_node(repo, tmp_path):
    repo, map_path = repo
    path = "tests/nested/test_sample.py"
    commit(repo, path, "class TestSample:\n    def test_ok(self): pass\n")
    commit(repo, "README.md", "More docs\n")
    item = f"{path}::TestSample::test_ok"
    output = tmp_path / "selected"
    result = run(
        repo,
        map_path,
        "HEAD~1...HEAD",
        "--pr-body-env",
        "PR_BODY",
        "--list-file",
        str(output),
        "--run",
        env={"PR_BODY": f"<!-- lorelibrary-acceptance-tests\n{item}\n-->"},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert output.read_text().splitlines() == [item]
    assert "1 passed" in result.stdout


@pytest.mark.parametrize(
    "case", ["absolute", "parent", "sibling", "file-link", "dir-link", "root-link", "loop"]
)
def test_acceptance_rejects_paths_outside_the_test_boundary(repo, tmp_path, case):
    repo, map_path = repo
    commit(repo, "lore_library/a.py", "X = 1\n")
    write(repo, "tests_other/example.py", "# inert file\n")
    write(tmp_path, "outside/example.py", "# inert file\n")
    if case == "absolute":
        path = str(repo / "tests/test_b.py")
    elif case == "parent":
        path = "tests/../tests/test_b.py"
    elif case == "sibling":
        path = "tests_other/example.py"
    elif case == "file-link":
        path = "tests/example.py"
        (repo / path).symlink_to(repo / "tests_other/example.py")
    elif case == "dir-link":
        path = "tests/nested/example.py"
        (repo / "tests/nested").symlink_to(tmp_path / "outside")
    elif case == "root-link":
        path = "tests/example.py"
        (repo / "tests").rename(repo / "original_tests")
        (repo / "tests").symlink_to(tmp_path / "outside")
    else:
        path = "tests/loop.py"
        (repo / path).symlink_to("loop.py")
    item = f"{path}::test_example"
    output = tmp_path / "selected"
    result = run(
        repo,
        map_path,
        "HEAD~1...HEAD",
        "--pr-body-env",
        "PR_BODY",
        "--list-file",
        str(output),
        env={"PR_BODY": f"<!-- lorelibrary-acceptance-tests\n{item}\n-->"},
    )
    assert result.returncode == 2, result.stdout + result.stderr
    assert "tests/" in result.stderr and item in result.stderr
    assert not output.exists()


@pytest.mark.parametrize(
    "bad",
    ["tests/test_b.py::test_two; touch /tmp/x", "tests/test_b.py::test_two$(id)"],
)
def test_an_acceptance_item_with_disallowed_characters_is_skipped_and_named(repo, tmp_path, bad):
    repo, map_path = repo
    commit(repo, "lore_library/a.py", "def one():\n    return 15\n")
    path = tmp_path / "pr-body.md"
    path.write_text(
        f"<!-- lorelibrary-acceptance-tests\ntests/test_b.py::test_two\n{bad}\n-->\n",
        encoding="utf-8",
    )
    result = run(repo, map_path, "HEAD~1...HEAD", "--pr-body-file", str(path))
    assert result.returncode == 0, result.stdout + result.stderr
    assert selected_lines(result.stdout) == [
        "tests/test_a.py",
        "tests/test_b.py::test_two",
        "tests/test_c.py",
    ]
    assert f"  {bad}（不在白名单 [A-Za-z0-9_./:-] 内）" in result.stdout
    assert "已跳过" in result.stdout


def test_smoke_lists_and_runs_its_own_set(repo, tmp_path):
    repo, map_path = repo
    result = run(repo, map_path, "--smoke")
    assert result.returncode == 0, result.stdout + result.stderr
    assert selected_lines(result.stdout) == ["tests/test_c.py::test_c"]
    result = run(repo, map_path, "--smoke", "--run")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "选测执行：1 项，耗时" in result.stdout


def test_smoke_failure_has_exit_code_one(repo, tmp_path):
    repo, map_path = repo
    write(repo, "tests/test_fail.py", "def test_fail():\n    assert False\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "failing test")
    map_text = map_path.read_text(encoding="utf-8").replace(
        'tests = ["tests/test_c.py::test_c"]',
        'tests = ["tests/test_fail.py::test_fail"]',
    )
    map_path.write_text(map_text, encoding="utf-8")
    result = run(repo, map_path, "--smoke", "--run")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "结果：失败" in result.stdout


def test_only_under_filters_selected_tests(repo):
    repo, map_path = repo
    commit(repo, "lore_library/a.py", "def one():\n    return 14\n")
    listed = repo.parent / "filtered.txt"
    result = run(
        repo,
        map_path,
        "HEAD~1...HEAD",
        "--only-under",
        "tests/files",
        "--list-file",
        str(listed),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert listed.read_text(encoding="utf-8") == ""
    assert "没有落在 tests/files 下的选中用例" in result.stdout

    result = run(
        repo,
        map_path,
        "HEAD~1...HEAD",
        "--only-under",
        "tests/test_a.py",
        "--list-file",
        str(listed),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert listed.read_text(encoding="utf-8") == "tests/test_a.py\n"


def test_the_repository_map_covers_the_tree_and_names_existing_tests():
    config = load_map(MAP)
    source_files = sorted(path.relative_to(ROOT).as_posix() for path in (ROOT / "lore_library").rglob("*.py"))
    for rel in source_files:
        matched = (
            any((key.endswith("/") and rel.startswith(key)) or key == rel for key in config["paths"])
            or rel in config["all"]["paths"]
        )
        assert matched, f"no mapping for {rel}"
    for key in config["paths"]:
        target = ROOT / key
        assert target.exists(), f"mapping key does not exist: {key}"
        for test in config["paths"][key]:
            test_path = test.split("::", 1)[0]
            assert (ROOT / test_path).is_file(), f"mapped test does not exist: {test}"
            assert test_path not in REAL_MODEL_TESTS, f"real-model test mapped: {test}"
    for key, tests in config.get("support", {}).items():
        assert (ROOT / key).is_file(), f"support key does not exist: {key}"
        for test in tests:
            assert (ROOT / test.split("::", 1)[0]).is_file(), f"support test missing: {test}"
            assert test.split("::", 1)[0] not in REAL_MODEL_TESTS
    for rel in config["all"]["paths"]:
        assert (ROOT / rel).exists(), f"all path does not exist: {rel}"
    for rel in config.get("callers", {}).get("narrow", []):
        assert rel.startswith("lore_library/") and rel.endswith(".py"), rel
        assert (ROOT / rel).is_file(), f"narrow caller path does not exist: {rel}"
        assert rel in config["paths"] or any(
            key.endswith("/") and rel.startswith(key) for key in config["paths"]
        ), f"narrow caller path has no direct mapping: {rel}"
    for test in config["all"]["exclude"]:
        assert test in REAL_MODEL_TESTS

    smoke = config["smoke"]["tests"]
    assert 4 <= len(smoke) <= 6
    assert len(set(smoke)) == len(smoke)
    for item in smoke:
        test_file, function = item.split("::", 1)
        assert test_file not in REAL_MODEL_TESTS
        tree = ast.parse((ROOT / test_file).read_text(encoding="utf-8"))
        names = {node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        assert function in names, f"smoke test not found: {item}"

    referenced = set()
    for tests in config["paths"].values():
        referenced.update(tests)
    for tests in config.get("support", {}).values():
        referenced.update(tests)
    all_test_files = {path.relative_to(ROOT).as_posix() for path in (ROOT / "tests").rglob("test_*.py")}
    missing = sorted(all_test_files - referenced - set(REAL_MODEL_TESTS))
    assert not missing, f"test files not referenced by the map: {missing}"


@pytest.mark.parametrize("source", ["lore_library/files_ask.py", "lore_library/files_search.py"])
def test_cross_library_tests_are_selected_for_each_source(repo, source):
    repo, _ = repo
    commit(repo, source, "X = 1\n")
    result = select_tests.select(repo, load_map(MAP), "HEAD~1...HEAD")
    assert "tests/files/test_cross_library.py" in result.selected


def test_the_repository_spec_selects_contract_and_conformance_tests(repo):
    config = load_map(MAP)
    assert config["paths"]["specs/"] == [
        "tests/files/test_contract.py",
        "tests/test_f18_sources.py",
        "tests/test_f19_generation.py",
        "tests/test_f20_index.py",
        "tests/test_f22_answers.py",
        "tests/test_f22_resolution.py",
        "tests/test_knowledge_contract.py",
        "tests/test_pipeline_conformance.py",
        "tests/test_t10_contract.py",
    ]


def test_the_repository_acceptance_required_items_are_bound_and_exist():
    config = load_map(MAP)
    acceptance = config["acceptance"]
    files = acceptance["files"]
    database = acceptance["database"]
    assert files and database
    assert set(config["smoke"]["tests"]) <= set(files)
    assert len(set(files)) == len(files)
    assert len(set(database)) == len(database)
    for group in (files, database):
        for item in group:
            test_path, name = item.split("::", 1)
            assert test_path.startswith("tests/")
            assert test_path not in REAL_MODEL_TESTS
            target = ROOT / test_path
            assert target.is_file(), item
            tree = ast.parse(target.read_text(encoding="utf-8"))
            functions = {
                node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
            assert name in functions, f"required acceptance test not found: {item}"
    all_paths = set(config["all"]["paths"])
    assert {"lore_library/__init__.py", "pyproject.toml", "uv.lock", "tests/conftest.py"} <= all_paths


SPLIT_MAP = """\
[paths]
"lore_library/files_mod.py" = ["tests/files/test_files_a.py"]
"lore_library/core_mod.py" = ["tests/test_core.py"]
"lore_library/mixed.py" = ["tests/files/test_files_b.py", "tests/test_other.py"]
"lore_library/empty.py" = []

[all]
paths = ["deps.txt"]
exclude = ["tests/test_model.py"]
reason = "all-reason"

[doc]
extensions = [".md", ".rst", ".txt"]
paths = ["docs/"]
files = ["LICENSE"]
reason = "doc-reason"
commands = [["sh", "-c", "printf ran > doccheck.out"]]

[support]

[smoke]
tests = ["tests/test_core.py::test_core"]
"""


@pytest.fixture
def split_repo(tmp_path):
    repo = tmp_path / "split"
    repo.mkdir()
    files = {
        "lore_library/__init__.py": "",
        "lore_library/files_mod.py": "X = 1\n",
        "lore_library/core_mod.py": "Y = 1\n",
        "lore_library/mixed.py": "Z = 1\n",
        "lore_library/empty.py": "E = 1\n",
        "tests/files/test_files_a.py": "def test_files_a():\n    assert True\n",
        "tests/files/test_files_b.py": "def test_files_b():\n    assert True\n",
        "tests/files/test_body_files.py": "def test_body_files():\n    assert True\n",
        "tests/test_core.py": "def test_core():\n    assert True\n",
        "tests/test_other.py": "def test_other():\n    assert True\n",
        "tests/test_body_core.py": "def test_body_core():\n    assert True\n",
        "README.md": "# Demo\n",
        "deps.txt": "deps\n",
        "notes.bin": "opaque\n",
        "pyproject.toml": '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
    }
    for rel, text in files.items():
        write(repo, rel, text)
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "baseline")
    map_path = tmp_path / "split-map.toml"
    map_path.write_text(SPLIT_MAP, encoding="utf-8")
    return repo, map_path


def split_run(repo, map_path, *args, env=None):
    results = {}
    for name, flags in (
        ("full", ()),
        ("files", ("--only-under", "tests/files")),
        ("rest", ("--exclude-under", "tests/files")),
    ):
        listed = repo.parent / f"selected-{name}.txt"
        if listed.exists():
            listed.unlink()
        result = run(repo, map_path, *args, *flags, "--list-file", str(listed), env=env)
        results[name] = (result, listed.read_text(encoding="utf-8").splitlines() if listed.exists() else None)
    return results


def assert_disjoint_union(results):
    full = results["full"][1]
    files = results["files"][1]
    rest = results["rest"][1]
    assert set(files).isdisjoint(rest)
    assert sorted(set(files) | set(rest)) == sorted(set(full))
    assert len(files) + len(rest) == len(full)


def test_a_files_only_change_selects_only_the_files_group_and_marks_the_rest_not_run(split_repo):
    repo, map_path = split_repo
    commit(repo, "lore_library/files_mod.py", "X = 2\n")
    results = split_run(repo, map_path, "HEAD~1...HEAD")
    assert all(result.returncode == 0 for result, _ in results.values())
    assert results["full"][1] == ["tests/files/test_files_a.py"]
    assert results["files"][1] == ["tests/files/test_files_a.py"]
    assert results["rest"][1] == []
    assert "未执行" in results["rest"][0].stdout
    assert_disjoint_union(results)


def test_a_non_files_change_selects_only_the_rest_group_and_marks_the_files_group_not_run(split_repo):
    repo, map_path = split_repo
    commit(repo, "lore_library/core_mod.py", "Y = 2\n")
    results = split_run(repo, map_path, "HEAD~1...HEAD")
    assert all(result.returncode == 0 for result, _ in results.values())
    assert results["full"][1] == ["tests/test_core.py"]
    assert results["files"][1] == []
    assert results["rest"][1] == ["tests/test_core.py"]
    assert "未执行" in results["files"][0].stdout
    assert_disjoint_union(results)


def test_a_mixed_change_splits_disjoint_groups_whose_union_is_the_old_selection(split_repo):
    repo, map_path = split_repo
    write(repo, "lore_library/files_mod.py", "X = 2\n")
    write(repo, "lore_library/core_mod.py", "Y = 2\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "mixed")
    results = split_run(repo, map_path, "HEAD~1...HEAD")
    assert all(result.returncode == 0 for result, _ in results.values())
    assert results["full"][1] == ["tests/files/test_files_a.py", "tests/test_core.py"]
    assert results["files"][1] == ["tests/files/test_files_a.py"]
    assert results["rest"][1] == ["tests/test_core.py"]
    assert_disjoint_union(results)


def test_a_mixed_single_file_mapping_splits_without_overlap(split_repo):
    repo, map_path = split_repo
    commit(repo, "lore_library/mixed.py", "Z = 2\n")
    results = split_run(repo, map_path, "HEAD~1...HEAD")
    assert all(result.returncode == 0 for result, _ in results.values())
    assert results["files"][1] == ["tests/files/test_files_b.py"]
    assert results["rest"][1] == ["tests/test_other.py"]
    assert_disjoint_union(results)


def test_a_doc_only_change_selects_nothing_in_both_groups_and_never_pretends_to_run(split_repo):
    repo, map_path = split_repo
    commit(repo, "README.md", "# Demo\n\nMore docs.\n")
    results = split_run(repo, map_path, "HEAD~1...HEAD")
    assert all(result.returncode == 0 for result, _ in results.values())
    assert results["full"][1] == []
    assert results["files"][1] == []
    assert results["rest"][1] == []
    assert "未执行" in results["files"][0].stdout
    assert "未执行" in results["rest"][0].stdout
    assert "文档" in results["full"][0].stdout


def test_an_unmapped_change_fails_both_groups_with_exit_code_three(split_repo):
    repo, map_path = split_repo
    commit(repo, "notes.bin", "opaque 2\n")
    results = split_run(repo, map_path, "HEAD~1...HEAD")
    for name in ("full", "files", "rest"):
        result, listed = results[name]
        assert result.returncode == 3, (name, result.stdout, result.stderr)
        assert "notes.bin" in result.stdout
        assert listed == []


def test_acceptance_nodes_in_the_pr_body_go_to_their_own_group(split_repo):
    repo, map_path = split_repo
    commit(repo, "lore_library/core_mod.py", "Y = 3\n")
    body = (
        "<!-- lorelibrary-acceptance-tests\n"
        "tests/files/test_body_files.py::test_body_files\n"
        "tests/test_body_core.py::test_body_core\n"
        "-->\n"
    )
    results = split_run(repo, map_path, "HEAD~1...HEAD", "--pr-body-env", "PR_BODY", env={"PR_BODY": body})
    assert all(result.returncode == 0 for result, _ in results.values())
    assert results["files"][1] == ["tests/files/test_body_files.py::test_body_files"]
    assert results["rest"][1] == ["tests/test_body_core.py::test_body_core", "tests/test_core.py"]
    assert results["full"][1] == [
        "tests/files/test_body_files.py::test_body_files",
        "tests/test_body_core.py::test_body_core",
        "tests/test_core.py",
    ]
    assert_disjoint_union(results)


def test_selection_failures_are_not_turned_into_an_empty_group(split_repo, tmp_path):
    repo, map_path = split_repo
    commit(repo, "lore_library/empty.py", "E = 2\n")
    results = split_run(repo, map_path, "HEAD~1...HEAD")
    for name in ("full", "files", "rest"):
        result, listed = results[name]
        assert result.returncode == 4, (name, result.stdout, result.stderr)
        assert listed == []

    git(repo, "reset", "--hard", "-q", "HEAD~1")
    commit(repo, "lore_library/core_mod.py", "Y = 4\n")
    body = tmp_path / "bad-body.md"
    body.write_text(
        "<!-- lorelibrary-acceptance-tests\ntests/missing.py::test_missing\n-->\n", encoding="utf-8"
    )
    results = split_run(repo, map_path, "HEAD~1...HEAD", "--pr-body-file", str(body))
    for name in ("full", "files", "rest"):
        result, listed = results[name]
        assert result.returncode == 2, (name, result.stdout, result.stderr)
        assert "验收项" in result.stderr
        assert listed is None


def test_narrowed_private_implementation_skips_ordinary_caller_expansion(repo):
    repo, map_path = repo
    config = load_map(map_path)
    config["callers"] = {"narrow": ["lore_library/a.py"]}
    commit(repo, "lore_library/a.py", "def one():\n    return 101\n")
    selection = select_tests.select(repo, config, "HEAD~1...HEAD")
    assert selection.selected == ["tests/test_a.py"]
    assert selection.callers == []


def test_narrowing_still_adds_acceptance_items_named_in_the_pr_body(repo):
    repo, map_path = repo
    config = load_map(map_path)
    config["callers"] = {"narrow": ["lore_library/a.py"]}
    commit(repo, "lore_library/a.py", "def one():\n    return 102\n")
    body = "<!-- lorelibrary-acceptance-tests\ntests/test_b.py::test_two\n-->\n"
    selection = select_tests.select(repo, config, "HEAD~1...HEAD", pr_body=body)
    assert selection.selected == ["tests/test_a.py", "tests/test_b.py::test_two"]


def test_a_narrowed_module_deleted_or_renamed_keeps_the_old_caller_expansion(repo):
    repo, map_path = repo
    config = load_map(map_path)
    config["callers"] = {"narrow": ["lore_library/a.py"]}
    git(repo, "rm", "-q", "lore_library/a.py")
    git(repo, "commit", "-qm", "delete a")
    deleted = select_tests.select(repo, config, "HEAD~1...HEAD")
    assert deleted.selected == ["tests/test_a.py", "tests/test_c.py"]
    assert "lore_library/c.py" in {caller for _, caller, _ in deleted.callers}

    git(repo, "reset", "--hard", "-q", "HEAD~1")
    git(repo, "mv", "lore_library/a.py", "lore_library/pkg/a.py")
    git(repo, "commit", "-qm", "move a")
    renamed = select_tests.select(repo, config, "HEAD~1...HEAD")
    assert renamed.selected == ["tests/test_a.py", "tests/test_c.py", "tests/test_pkg.py"]
    assert "lore_library/c.py" in {caller for _, caller, _ in renamed.callers}


def test_the_private_implementations_are_narrowed_with_related_regressions_mapped():
    config = load_map(MAP)
    narrow = set(config["callers"]["narrow"])
    assert {
        "lore_library/files_compile.py",
        "lore_library/files_ask.py",
        "lore_library/files_index.py",
        "lore_library/page/routes.py",
    } <= narrow
    assert "lore_library/files_api.py" not in narrow, "public interface keeps caller expansion"
    assert "tests/files/test_citations_verify.py" in config["paths"]["lore_library/files_compile.py"]
    assert "tests/files/test_wiki_generate.py" in config["paths"]["lore_library/files_compile.py"]
    assert "tests/files/test_files_index.py" in config["paths"]["lore_library/files_index.py"]
    assert "tests/files/test_pages_reads.py" in config["paths"]["lore_library/files_index.py"]
    assert "tests/files/test_ask.py" in config["paths"]["lore_library/files_ask.py"]
    assert "tests/files/test_pages_actions.py" in config["paths"]["lore_library/page/"]


def test_an_invalid_callers_section_is_a_map_error(tmp_path):
    bad = tmp_path / "bad.toml"
    bad.write_text(TEMPLATE_MAP + '\n[callers]\nnarrow = "lore_library/a.py"\n', encoding="utf-8")
    with pytest.raises(SelectionError):
        load_map(bad)

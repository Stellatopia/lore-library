"""The service under ``files`` starts, or refuses to (LL-L2d-1a).

Two kinds of tests. In one the service is made by ``create_app()`` and given its library root and
its runtime directory as parameters. In the other it is a process of its own, ``python -m
lore_library``, told by variables: only a process ends with an exit code, and a variable that is
not given cannot be imitated by a parameter. No database is configured anywhere here.
"""

from pathlib import Path

import pytest
from library_tools import tree

from files.files_tools import (
    Running,
    environment,
    files_client,  # noqa: F401 - the fixture, imported for pytest
    free_port,
    holding,
    in_checkout,
    library_root,
    lock_is_free,
    not_a_root,
    refusal,
    run_service,
    runtime_dir,
    service,
    service_environment,
    through_link,
)
from lore_library.config import DEFAULT_NETWORK_MAX_HOPS, NETWORK_MAX_HOPS_VARIABLE
from lore_library.files_api import OpenLibraries, StartupRefused, served_contract
from lore_library.library_hub import LibraryHub

HELD = "another process holds the library root"
LIBRARY_PATHS = {  # the libraries (LL-L2d-1b) and the sources (LL-L2d-1c); content, resolve and
    # citations/verify are LL-L2d-2's; the reads of the Wiki and the run records are LL-L4b-1's
    "/v1/libraries",
    "/v1/libraries/adopt",
    "/v1/libraries/{library_id}",
    "/v1/libraries/{library_id}/archive",
    "/v1/libraries/{library_id}/restore",
    "/v1/libraries/{library_id}/sources",
    "/v1/libraries/{library_id}/sources/{source_id}",
    "/v1/libraries/{library_id}/sources/{source_id}/content",
    "/v1/libraries/{library_id}/sources/resolve",
    "/v1/libraries/{library_id}/citations/verify",
    "/v1/libraries/{library_id}/wiki",  # the reads of the Wiki and the run records are LL-L4b-1's
    "/v1/libraries/{library_id}/wiki/{filename}",
    "/v1/libraries/{library_id}/wiki/backlog",
    "/v1/libraries/{library_id}/wiki/generate",  # the compile (LL-L4b-2 #141)
    "/v1/libraries/{library_id}/index",  # the state of the search index (LL-L6a-1 #143)
    "/v1/libraries/{library_id}/relations",  # the relations (LL-L4d #142)
    "/v1/runs/{run_id}",
    "/v1/libraries/{library_id}/search",  # the search (LL-L6a-2 #144)
    "/v1/search",  # the search of several libraries (LL-L6b #145)
    "/v1/libraries/{library_id}/sources/{source_id}/expire",  # versions (LL-L8a-1 #147)
    "/v1/libraries/{library_id}/sources/{source_id}/reinstate",
    "/v1/libraries/{library_id}/sources/{source_id}/remove",  # the removal (LL-L8a-2 #148)
    "/v1/libraries/{library_id}/history",
    "/v1/libraries/{library_id}/history/{revision}",
    "/v1/libraries/{library_id}/ask",  # the ask (LL-L7a #146)
    "/v1/ask",
}


def absent(tmp_path):
    return tmp_path / "absent"  # never made


def empty(tmp_path):
    root = library_root(tmp_path)
    root.mkdir()
    return root


def snapshot(root):
    """What anyone can see below ``root``, or None when there is no such directory."""
    return tree(root) if root.exists() else None


# -- the service made by create_app() ---------------------------------------------------------


def test_the_service_starts_on_an_empty_root_without_a_database(files_client):
    assert (
        files_client.get("/openapi.json").status_code == 200
    )  # the guard against the database is in the fixture
    assert isinstance(files_client.app.state.hub, LibraryHub)
    assert isinstance(files_client.app.state.libraries, OpenLibraries)


def test_the_routes_and_the_contract_of_the_database_storage_are_not_served(files_client):
    assert files_client.get("/runtime").status_code == 404
    served = files_client.get("/openapi.json").json()
    assert served == served_contract()  # the contracts below specs/contracts/files/, never those of postgres
    assert "/runtime" not in served["paths"]
    assert set(served["paths"]) == LIBRARY_PATHS


# A library root that cannot be used, each by the reason the service names.
UNUSABLE = {
    "hub-unavailable": absent,
    "library-inside-repository": in_checkout,
    "symbolic-link": through_link,
    "hub-misconfigured": not_a_root,
}


@pytest.mark.parametrize(("reason", "make_root"), UNUSABLE.items(), ids=list(UNUSABLE))
def test_a_library_root_that_cannot_be_used_refuses_the_start(
    tmp_path, monkeypatch, capsys, reason, make_root
):
    root = make_root(tmp_path)
    before = snapshot(root)
    with pytest.raises(StartupRefused, match=reason) as refused:
        with service(monkeypatch, tmp_path, library_root=root):
            pytest.fail("the service started")
    assert capsys.readouterr().err.strip() == f"Service startup refused: {refused.value}"
    assert snapshot(root) == before  # a refused start adds nothing to the library root


@pytest.mark.parametrize(
    ("parameter", "variable"),
    [("library_root", "LORE_LIBRARY_ROOT"), ("runtime_dir", "LORE_LIBRARY_RUNTIME_DIR")],
)
def test_a_relative_path_refuses_the_start(tmp_path, monkeypatch, capsys, parameter, variable):
    reason = f"{variable} must be an absolute path"
    with pytest.raises(StartupRefused, match=reason):
        with service(monkeypatch, tmp_path, **{parameter: Path("somewhere/below/the/checkout")}):
            pytest.fail("the service started")
    assert capsys.readouterr().err.strip() == f"Service startup refused: {reason}"


def test_one_service_at_a_time_holds_a_library_root(tmp_path, monkeypatch, capsys):
    runtime = runtime_dir(tmp_path)
    with service(monkeypatch, tmp_path) as first:
        root = first.app.state.hub.path
        before = tree(root)
        assert not lock_is_free(runtime, root)  # held while the service runs
        with pytest.raises(StartupRefused, match=HELD):
            with service(monkeypatch, tmp_path):
                pytest.fail("a second service started on the same root")
        assert tree(root) == before  # a refused start adds nothing to the library root
        assert capsys.readouterr().err.strip() == f"Service startup refused: {HELD} {root}"
    assert lock_is_free(runtime, root)  # released when the service stopped
    with service(monkeypatch, tmp_path) as second:  # so the next service starts on the same root
        assert second.app.state.hub.path == root


# -- the service as a process of its own ------------------------------------------------------


def configured(tmp_path, *, root, **changes):
    """The variables of a service under ``files`` on ``root``. A change set to None leaves its
    variable out."""
    variables = service_environment(root=root, runtime_dir=runtime_dir(tmp_path))
    for name, value in changes.items():
        variables.pop(name, None)  # a change set to None leaves the variable out
        if value is not None:
            variables[name] = value
    return variables


def assert_refused(result, reason):
    assert result.returncode != 0, result.stderr
    lines = refusal(result.stderr)
    assert len(lines) == 1 and reason in lines[0], result.stderr


# What the process is told, and the reason it names: each variable of the two paths by its
# mistake, and each state of the library root by what is wrong with it.
UNSTARTABLE = [
    ("LORE_LIBRARY_ROOT is required", absent, {"LORE_LIBRARY_ROOT": None}),
    ("LORE_LIBRARY_ROOT must be an absolute path", absent, {"LORE_LIBRARY_ROOT": "libraries"}),
    ("hub-unavailable", absent, {}),
    ("library-inside-repository", in_checkout, {}),
    ("symbolic-link", through_link, {}),
    ("hub-misconfigured", not_a_root, {}),
    ("LORE_LIBRARY_RUNTIME_DIR is required", empty, {"LORE_LIBRARY_RUNTIME_DIR": None}),
    (
        "LORE_LIBRARY_NETWORK_MAX_HOPS must be a non-negative integer",
        empty,
        {"LORE_LIBRARY_NETWORK_MAX_HOPS": "-1"},
    ),
]


@pytest.mark.parametrize(
    ("reason", "make_root", "changes"), UNSTARTABLE, ids=[reason for reason, _, _ in UNSTARTABLE]
)
def test_the_process_refuses_to_start_and_says_why(tmp_path, reason, make_root, changes):
    root = make_root(tmp_path)
    before = snapshot(root)
    assert_refused(run_service(configured(tmp_path, root=root, **changes)), reason)
    assert snapshot(root) == before  # a refused start adds nothing to the library root


@pytest.mark.parametrize(
    ("given", "expected"),
    [(None, DEFAULT_NETWORK_MAX_HOPS), ("0", 0), ("1", 1), ("3", 3), ("7", 7)],
    ids=["default", "zero", "custom-one", "custom-three", "custom-seven"],
)
def test_the_network_max_hops_setting_is_fixed_at_startup(monkeypatch, tmp_path, given, expected):
    if given is None:
        monkeypatch.delenv(NETWORK_MAX_HOPS_VARIABLE, raising=False)
    else:
        monkeypatch.setenv(NETWORK_MAX_HOPS_VARIABLE, given)
    with service(monkeypatch, tmp_path) as client:
        assert client.app.state.settings.network_max_hops == expected


def test_changing_the_network_max_hops_environment_after_startup_does_not_change_the_instance(
    monkeypatch, tmp_path
):
    monkeypatch.setenv(NETWORK_MAX_HOPS_VARIABLE, "1")
    with service(monkeypatch, tmp_path) as client:
        assert client.app.state.settings.network_max_hops == 1
        monkeypatch.setenv(NETWORK_MAX_HOPS_VARIABLE, "0")
        assert client.app.state.settings.network_max_hops == 1


@pytest.mark.parametrize(
    "given",
    ["", " ", " 1", "1 ", "two", "-1", "1.0", "0x2", "١"],
    ids=[
        "empty",
        "space",
        "leading-space",
        "trailing-space",
        "word",
        "negative",
        "float",
        "hex",
        "non-ascii",
    ],
)
def test_an_invalid_network_max_hops_setting_refuses_the_start(monkeypatch, tmp_path, given):
    monkeypatch.setenv(NETWORK_MAX_HOPS_VARIABLE, given)
    with pytest.raises(StartupRefused, match=NETWORK_MAX_HOPS_VARIABLE):
        with service(monkeypatch, tmp_path):
            pytest.fail("the service started")


def test_a_personal_library_starts_without_lightrag_and_uses_the_default_network_hops(monkeypatch, tmp_path):
    for name in (
        "LORE_LIBRARY_LIGHTRAG_URL",
        "LORE_LIBRARY_LIGHTRAG_KEY_COMMAND",
    ):
        monkeypatch.delenv(name, raising=False)
    with service(monkeypatch, tmp_path) as client:
        assert client.get("/openapi.json").status_code == 200
        assert client.app.state.settings.network_max_hops == DEFAULT_NETWORK_MAX_HOPS


def test_the_process_refuses_to_start_while_another_holds_the_lock_of_its_root(tmp_path):
    root = empty(tmp_path)
    before = tree(root)
    with holding(runtime_dir(tmp_path), root):
        assert_refused(run_service(configured(tmp_path, root=root)), HELD)
    assert tree(root) == before


def test_the_process_refuses_to_start_when_the_storage_is_not_one_of_the_two(tmp_path):
    variables = configured(tmp_path, root=empty(tmp_path), LORE_LIBRARY_STORAGE="elsewhere")
    assert_refused(run_service(variables), "LORE_LIBRARY_STORAGE is one of postgres, files")


@pytest.mark.parametrize(
    "database",
    [None, "postgresql://nobody@127.0.0.1:1/none"],
    ids=["no-database-url", "database-url-ignored"],
)
def test_the_process_starts_without_a_database_and_starts_again_once_stopped(tmp_path, database):
    root = empty(tmp_path)
    variables = configured(tmp_path, root=root, LORE_LIBRARY_DATABASE_URL=database)
    with Running(variables) as running:
        served = running.get("/openapi.json")
        assert served.status_code == 200 and served.json()["openapi"] == "3.1.0"
        assert not lock_is_free(runtime_dir(tmp_path), root)
    assert lock_is_free(runtime_dir(tmp_path), root)  # the lock went with the process
    with Running(variables) as again:  # so the next one starts on the same root
        assert again.get("/openapi.json").status_code == 200


def test_the_database_storage_still_refuses_to_start_without_a_database():
    result = run_service(environment(LORE_LIBRARY_PORT=str(free_port())))
    assert result.returncode == 1
    assert_refused(result, "invalid configuration or unavailable schema/database")

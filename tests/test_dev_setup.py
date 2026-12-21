"""The parts of ``scripts/dev_setup.py`` that need neither macOS, Docker nor the network.

The script itself runs only on macOS, where CI does not go. These cases hold the pieces that decide
what it admits and what it leaves behind: the tool lookup off ``PATH``, the model catalog, the plugin
SDK, the settings files, and the isolation contract it is expected to share with CI.
"""

import importlib.util
import json
import os
import pathlib
import shutil
import tarfile

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("dev_setup", ROOT / "scripts" / "dev_setup.py")
dev_setup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(dev_setup)

URL = "LORELIBRARY_TEST_DATABASE_URL"
TEST_SETTINGS = {
    URL: "postgresql://lore_library_test:ci@127.0.0.1:5433/lore_library_test",
    "LORELIBRARY_TEST_ADMIN_URL": "postgresql://postgres@127.0.0.1:5433/postgres",
    "LORELIBRARY_TEST_ADMIN_TRANSPORT": "tcp",
    "LORELIBRARY_TEST_CLUSTER_ID": "7481234567890123456",
    "LORE_LIBRARY_TEST_QMD_BIN": "/opt/homebrew/bin/qmd",
}


@pytest.fixture(autouse=True)
def own_reports(monkeypatch):
    """The lists of what a run created are per run."""
    monkeypatch.setattr(dev_setup, "CHANGES", [])
    monkeypatch.setattr(dev_setup, "OFF_PATH", [])


@pytest.fixture
def nowhere(monkeypatch, tmp_path):
    """A PATH that holds only an empty directory, as on a new Mac for the uv of this script."""
    directory = tmp_path / "path"
    directory.mkdir()
    monkeypatch.setenv("PATH", str(directory))
    return directory


def fake_tool(path, version):
    """A stand-in executable that reports ``version`` to ``--version``."""
    path.write_text(f"#!/bin/sh\necho {path.name} {version}\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def never_called():
    pytest.fail("the installer ran although the pinned tool was there")


def was_stopped(capsys, *words):
    """The script ended with status 1 and a message on stderr that names each of ``words``."""
    error = capsys.readouterr().err
    assert error.startswith("[dev-setup] STOP: "), error
    for word in words:
        assert word in error, error


# ---- tool lookup -----------------------------------------------------------------


def test_unpacked_tool_off_path_is_used_by_its_path(nowhere, tmp_path):
    unpacked = tmp_path / "bin"
    unpacked.mkdir()
    uv = fake_tool(unpacked / "uv", "0.14.0")

    dev_setup.ensure_tool("uv", "0.14.0", never_called, replaceable=False, unpacked_into=unpacked)

    assert shutil.which("uv") == str(uv)
    assert os.environ["PATH"].split(os.pathsep) == [str(unpacked), str(nowhere)]
    assert dev_setup.CHANGES == []  # an earlier run installed it; this one changes nothing
    assert dev_setup.OFF_PATH == [unpacked]


def test_an_install_outside_path_finishes_the_run_by_that_path(nowhere, tmp_path):
    unpacked = tmp_path / "bin"

    def install():
        unpacked.mkdir()
        fake_tool(unpacked / "uv", "0.14.0")

    dev_setup.ensure_tool("uv", "0.14.0", install, replaceable=False, unpacked_into=unpacked)

    assert shutil.which("uv") == str(unpacked / "uv")
    assert os.environ["PATH"].split(os.pathsep) == [str(unpacked), str(nowhere)]
    assert dev_setup.CHANGES == [f"uv 0.14.0 at {unpacked / 'uv'}"]
    assert dev_setup.OFF_PATH == [unpacked]


def test_another_version_off_path_is_reported_and_never_replaced(nowhere, tmp_path, capsys):
    unpacked = tmp_path / "bin"
    unpacked.mkdir()
    uv = fake_tool(unpacked / "uv", "0.9.0")

    with pytest.raises(SystemExit):
        dev_setup.ensure_tool("uv", "0.14.0", never_called, replaceable=False, unpacked_into=unpacked)
    was_stopped(capsys, "Nothing is replaced")

    assert uv.read_text(encoding="utf-8").endswith("0.9.0\n")
    assert os.environ["PATH"] == str(nowhere)
    assert dev_setup.CHANGES == []


def test_an_unrunnable_file_off_path_is_reported_and_never_replaced(nowhere, tmp_path, capsys):
    unpacked = tmp_path / "bin"
    unpacked.mkdir()
    (unpacked / "uv").write_text("not an executable", encoding="utf-8")

    with pytest.raises(SystemExit):
        dev_setup.ensure_tool("uv", "0.14.0", never_called, replaceable=False, unpacked_into=unpacked)
    was_stopped(capsys, "reports no version")

    assert (unpacked / "uv").read_text(encoding="utf-8") == "not an executable"


def test_a_dangling_link_off_path_is_reported_and_never_followed(nowhere, tmp_path, capsys):
    unpacked = tmp_path / "bin"
    unpacked.mkdir()
    target = tmp_path / "elsewhere" / "uv"
    (unpacked / "uv").symlink_to(target)

    with pytest.raises(SystemExit):
        dev_setup.ensure_tool("uv", "0.14.0", never_called, replaceable=False, unpacked_into=unpacked)
    was_stopped(capsys, "Nothing is replaced")

    assert (unpacked / "uv").is_symlink() and not target.exists() and not dev_setup.CHANGES
    assert os.environ["PATH"] == str(nowhere)


def test_another_version_on_path_is_reported_and_never_replaced(nowhere, capsys):
    fake_tool(nowhere / "uv", "0.9.0")

    with pytest.raises(SystemExit):
        dev_setup.ensure_tool("uv", "0.14.0", never_called, replaceable=False, unpacked_into=nowhere)
    was_stopped(capsys, "nothing is replaced")

    assert os.environ["PATH"] == str(nowhere)


def test_the_pinned_tool_on_path_leaves_path_alone(nowhere):
    fake_tool(nowhere / "uv", "0.14.0")

    dev_setup.ensure_tool("uv", "0.14.0", never_called, replaceable=False, unpacked_into=nowhere)

    assert os.environ["PATH"] == str(nowhere)
    assert dev_setup.CHANGES == [] and dev_setup.OFF_PATH == []


def test_a_different_npm_tool_version_is_replaced(nowhere):
    fake_tool(nowhere / "qmd", "2.8.0")

    dev_setup.ensure_tool("qmd", "2.9.0", lambda: fake_tool(nowhere / "qmd", "2.9.0"), replaceable=True)

    assert dev_setup.CHANGES == [f"qmd 2.9.0 at {nowhere / 'qmd'}"]


def test_use_directory_changes_only_the_path_of_this_process(monkeypatch):
    monkeypatch.setenv("PATH", f"/a{os.pathsep}/b")
    dev_setup.use_directory(pathlib.Path("/c"))
    dev_setup.use_directory(pathlib.Path("/c"))
    assert os.environ["PATH"] == f"/c{os.pathsep}/a{os.pathsep}/b"
    assert dev_setup.OFF_PATH == [pathlib.Path("/c")]

    monkeypatch.delenv("PATH")
    dev_setup.use_directory(pathlib.Path("/c"))
    assert os.environ["PATH"] == "/c"  # no empty entry, which would be the working directory


def archive_of(tmp_path, names):
    base = tmp_path / "uv-aarch64-apple-darwin"
    base.mkdir()
    for name in names:
        (base / name).parent.mkdir(parents=True, exist_ok=True)
        (base / name).write_bytes(b"#!/bin/sh\n" + name.encode())
    packed = tmp_path / "uv.tar.gz"
    with tarfile.open(packed, "w:gz") as tar:
        tar.add(base, arcname=base.name)
    return packed


def test_only_the_executables_of_the_archive_reach_the_bin_directory(tmp_path):
    unpacked = tmp_path / "bin"
    unpacked.mkdir()

    dev_setup.unpack_uv(
        archive_of(tmp_path, ["uv", "uvx", "README.md", "LICENSE-APACHE", "LICENSE-MIT"]), unpacked
    )

    assert sorted(item.name for item in unpacked.iterdir()) == ["uv", "uvx"]
    assert (unpacked / "uvx").read_bytes() == b"#!/bin/sh\nuvx"
    assert all(item.stat().st_mode & 0o111 for item in unpacked.iterdir())


@pytest.mark.parametrize("names", [["uv"], ["uvx"], ["uv", "nested/uv", "uvx"]])
def test_an_archive_without_exactly_one_of_each_executable_is_refused(tmp_path, names, capsys):
    unpacked = tmp_path / "bin"
    unpacked.mkdir()

    with pytest.raises(SystemExit):
        dev_setup.unpack_uv(archive_of(tmp_path, names), unpacked)
    was_stopped(capsys, "not one")

    assert "uvx" not in [item.name for item in unpacked.iterdir()]  # no complete pair is left behind


def test_a_link_where_an_executable_goes_is_refused_before_anything_is_written(tmp_path, capsys):
    unpacked = tmp_path / "bin"
    unpacked.mkdir()
    target = tmp_path / "elsewhere" / "uvx"
    (unpacked / "uvx").symlink_to(target)

    with pytest.raises(SystemExit):
        dev_setup.unpack_uv(
            archive_of(tmp_path, ["uv", "uvx", "README.md", "LICENSE-APACHE", "LICENSE-MIT"]), unpacked
        )
    was_stopped(capsys, "symbolic link")

    assert (unpacked / "uvx").is_symlink() and not target.exists()
    assert [item.name for item in unpacked.iterdir()] == ["uvx"]  # uv was not written either


# ---- model runtime assets --------------------------------------------------------


def test_a_valid_model_catalog_is_admitted(tmp_path):
    catalog = tmp_path / "models.json"
    catalog.write_text(json.dumps({"a": {"models": {"m": {}}}, "b": {"models": {"n": {}}}}))

    assert dev_setup.valid_catalog(catalog) is True


@pytest.mark.parametrize(
    "content",
    [
        "",
        "not json",
        "[]",
        "{}",
        '{"a": {}}',
        '{"a": {"models": {}}}',
        '{"a": {"models": []}}',
        '{"a": 1}',
        '{"a": {"models": {"m": {}}}, "b": {}}',
    ],
)
def test_any_other_model_catalog_is_refused(tmp_path, content):
    catalog = tmp_path / "models.json"
    catalog.write_text(content)

    assert dev_setup.valid_catalog(catalog) is False


def test_a_missing_model_catalog_is_refused(tmp_path):
    assert dev_setup.valid_catalog(tmp_path / "absent.json") is False


@pytest.fixture
def sdk(tmp_path):
    """A configuration directory that holds the plugin SDK the product requires."""

    def make(version="1.19.6"):
        config = tmp_path / "config"
        plugin = config / "node_modules" / "@opencode-ai" / "plugin"
        (plugin / "dist").mkdir(parents=True)
        (config / "package.json").write_text("{}", encoding="utf-8")
        (config / "package-lock.json").write_text("{}", encoding="utf-8")
        (plugin / "package.json").write_text(
            json.dumps({"name": "@opencode-ai/plugin", "version": version}), encoding="utf-8"
        )
        (plugin / "dist" / "index.js").write_text("export {};\n", encoding="utf-8")
        return config

    return make


@pytest.mark.parametrize("extra", ["opencode.json", ".gitignore"])
def test_the_plugin_sdk_of_the_pinned_version_is_admitted(sdk, extra):
    config = sdk()
    content = dev_setup.RUNTIME_GITIGNORE if extra == ".gitignore" else b"{}"
    (config / extra).write_bytes(content)

    dev_setup.verify_sdk(config, "1.19.6")


def test_the_sdk_rules_of_the_script_are_those_of_the_product():
    from lore_library.knowledge import opencode

    assert dev_setup.RUNTIME_GITIGNORE == opencode.RUNTIME_GITIGNORE
    assert dev_setup.CONFIG_ENTRIES == opencode.CONFIG_ENTRIES


@pytest.mark.parametrize("content", [b"", b"node_modules\n", dev_setup.RUNTIME_GITIGNORE + b"dist\n"])
def test_a_runtime_gitignore_of_another_content_is_refused(sdk, content, capsys):
    config = sdk()
    (config / ".gitignore").write_bytes(content)

    with pytest.raises(SystemExit):
        dev_setup.verify_sdk(config, "1.19.6")
    was_stopped(capsys, ".gitignore holds unexpected content")


def test_a_directory_where_the_runtime_gitignore_goes_is_refused(sdk, capsys):
    config = sdk()
    (config / ".gitignore").mkdir()

    with pytest.raises(SystemExit):
        dev_setup.verify_sdk(config, "1.19.6")
    was_stopped(capsys, ".gitignore is not a regular file")


def test_a_link_where_the_runtime_gitignore_goes_is_refused(tmp_path, sdk):
    config = sdk()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (config / ".gitignore").symlink_to(elsewhere / "absent")

    with pytest.raises(SystemExit):
        dev_setup.verify_sdk(config, "1.19.6")
    assert not (elsewhere / "absent").exists()


@pytest.mark.parametrize("name", ["package.json", "package-lock.json"])
@pytest.mark.parametrize("content", ["", "not json", "[]", "null"])
def test_a_sdk_manifest_that_is_no_json_object_is_refused(sdk, name, content, capsys):
    config = sdk()
    (config / name).write_text(content, encoding="utf-8")

    with pytest.raises(SystemExit):
        dev_setup.verify_sdk(config, "1.19.6")
    was_stopped(capsys, f"{name} in {config} is not a JSON object")


def test_a_link_inside_the_plugin_sdk_directory_is_admitted(sdk):
    config = sdk()
    (config / "node_modules" / "alias").symlink_to(config / "node_modules" / "@opencode-ai")

    dev_setup.verify_sdk(config, "1.19.6")


@pytest.mark.parametrize("extra", ["bun.lock", "README.md", "opencode.jsonc", "sessions"])
def test_an_unexpected_entry_of_the_configuration_directory_is_refused(sdk, extra, capsys):
    config = sdk()
    (config / extra).mkdir() if extra == "sessions" else (config / extra).write_text("x")

    with pytest.raises(SystemExit):
        dev_setup.verify_sdk(config, "1.19.6")
    was_stopped(capsys, "unexpected entries")


def test_another_plugin_sdk_version_is_refused(sdk, capsys):
    with pytest.raises(SystemExit):
        dev_setup.verify_sdk(sdk("1.19.5"), "1.19.6")
    was_stopped(capsys, "must be @opencode-ai/plugin 1.19.6; found @opencode-ai/plugin 1.19.5")


@pytest.mark.parametrize(
    "remove",
    ["package.json", "package-lock.json", "node_modules/@opencode-ai/plugin/dist/index.js"],
)
def test_an_incomplete_plugin_sdk_is_refused(sdk, remove, capsys):
    config = sdk()
    (config / remove).unlink()

    with pytest.raises(SystemExit):
        dev_setup.verify_sdk(config, "1.19.6")
    was_stopped(capsys, "incomplete")


@pytest.mark.parametrize("linked", ["package.json", "node_modules"])
def test_a_link_where_the_product_requires_a_regular_file_or_directory_is_refused(tmp_path, sdk, linked):
    config = sdk()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    target = config / linked
    real = elsewhere / "real"
    target.rename(real)
    target.symlink_to(real)

    with pytest.raises(SystemExit):
        dev_setup.verify_sdk(config, "1.19.6")


def test_a_plugin_sdk_link_leaving_its_directory_is_refused(tmp_path, sdk, capsys):
    config = sdk()
    (config / "node_modules" / "escape").symlink_to(tmp_path)

    with pytest.raises(SystemExit):
        dev_setup.verify_sdk(config, "1.19.6")
    was_stopped(capsys, "leaves its directory")


# ---- settings --------------------------------------------------------------------


def test_the_generated_test_settings_are_what_the_fixtures_read():
    cluster = "7481234567890123456"

    lines = dev_setup.settings_lines(cluster, "/opt/homebrew/bin/qmd", "/opt/homebrew/bin/opencode")

    def values(which):
        return dict(line.split("=", 1) for line in lines[which] if line and not line.startswith("#"))

    assert values("test") == TEST_SETTINGS
    dev = values("dev")
    assert (
        dev["LORE_LIBRARY_DATABASE_URL"] == "postgresql://lore_library_dev:ci@127.0.0.1:5433/lore_library_dev"
    )
    assert dev["LORE_LIBRARY_MIGRATION_URL"] == "postgresql://postgres@127.0.0.1:5433/lore_library_dev"
    assert dev["LORE_LIBRARY_RUNTIME_DIR"] == str(dev_setup.RUNTIME_DIR)
    assert dev["LORE_LIBRARY_SOURCE_ROOT"] == str(dev_setup.SOURCE_ROOT)
    assert dev["LORE_LIBRARY_QMD_BIN"] == "/opt/homebrew/bin/qmd"
    assert dev["LORE_LIBRARY_OPENCODE_BIN"] == "/opt/homebrew/bin/opencode"
    # No provider default and no credential command is written as a setting.
    assert not {"LORE_LIBRARY_MODEL", "LORE_LIBRARY_LLM_BASE_URL", "LORE_LIBRARY_TOKEN_COMMAND"} & set(dev)
    assert all(name.startswith(("LORE_LIBRARY_", "LORELIBRARY_")) for name in dev | values("test"))


def test_settings_are_written_once_with_a_final_newline(tmp_path):
    path = tmp_path / "env" / "lore-library-test.env"

    dev_setup.write_settings(path, ["A=1", "B=2"], "748")

    assert path.read_bytes() == b"A=1\nB=2\n"
    assert dev_setup.CHANGES == [f"settings in {path}"]


def test_existing_settings_are_kept_byte_for_byte(tmp_path):
    path = tmp_path / "settings.env"
    path.write_bytes(b"# mine\nLORELIBRARY_TEST_CLUSTER_ID=748\nA=1")

    dev_setup.write_settings(path, ["A=2"], "748")

    assert path.read_bytes() == b"# mine\nLORELIBRARY_TEST_CLUSTER_ID=748\nA=1"
    assert dev_setup.CHANGES == []


def test_existing_settings_without_a_cluster_line_are_kept(tmp_path):
    path = tmp_path / "settings.env"
    path.write_text("A=1\n")

    dev_setup.write_settings(path, ["A=2"], "748")

    assert path.read_text() == "A=1\n"


def test_existing_settings_of_another_cluster_are_kept_and_reported(tmp_path, capsys):
    path = tmp_path / "settings.env"
    path.write_text("LORELIBRARY_TEST_CLUSTER_ID=1\n")

    with pytest.raises(SystemExit):
        dev_setup.write_settings(path, ["A=2"], "748")
    was_stopped(capsys, "names cluster 1")

    assert path.read_text() == "LORELIBRARY_TEST_CLUSTER_ID=1\n"
    assert dev_setup.CHANGES == []


def test_a_link_where_the_settings_go_is_refused_and_never_followed(tmp_path, capsys):
    path = tmp_path / "settings.env"
    target = tmp_path / "elsewhere" / "settings.env"
    path.symlink_to(target)

    with pytest.raises(SystemExit):
        dev_setup.write_settings(path, ["A=1"], "748")
    was_stopped(capsys, str(path), "symbolic link")

    assert path.is_symlink() and not target.exists() and not dev_setup.CHANGES


def test_the_source_root_is_created_once_and_listed(tmp_path, monkeypatch):
    root = tmp_path / "runtime" / "source-root"
    monkeypatch.setattr(dev_setup, "SOURCE_ROOT", root)

    dev_setup.ensure_source_root()

    assert root.is_dir() and dev_setup.CHANGES == [f"directory {root}"]
    dev_setup.CHANGES.clear()
    dev_setup.ensure_source_root()
    assert dev_setup.CHANGES == []


# ---- the isolation contract of CI --------------------------------------------------


def ci_statements():
    """The SQL of ``.github/workflows/ci.yml`` as statements without their whitespace."""
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    start = text.index("<<'SQL'")
    lines = [line.strip() for line in text[start:].splitlines()[1:]]
    return {
        tuple(sorted(statement.split()))
        for statement in " ".join(
            line for line in lines[: lines.index("SQL")] if not line.startswith(("--", "\\c"))
        ).split(";")
        if statement.strip()
    }


def test_the_logins_and_databases_of_the_script_are_those_of_ci():
    statements = ci_statements()
    test_login = "lore_library_test"  # the only runtime login CI creates
    issued = [
        dev_setup.CREATE_ROLE.format(
            login=test_login, limit=dev_setup.CONNECTION_LIMIT, password=dev_setup.PLACEHOLDER
        ),
        *(dev_setup.CREATE_DATABASE.format(database=database) for database in dev_setup.DATABASES),
        *(
            part
            for part in dev_setup.GRANTS.format(database=test_login, login=test_login).split(";")
            if part.strip()
        ),
        *(f"REVOKE ALL ON DATABASE {database} FROM PUBLIC" for database in dev_setup.DATABASES),
        "REVOKE ALL ON DATABASE postgres FROM PUBLIC",
        "REVOKE ALL ON DATABASE template1 FROM PUBLIC",
    ]

    missing = [statement for statement in issued if tuple(sorted(statement.split())) not in statements]

    assert not missing, missing  # the contract of the script is the contract of CI

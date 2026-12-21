"""Where ``run_dsn`` and ``admin_url`` find their settings when the environment names none.

``scripts/dev-setup.sh`` leaves the test settings in a file of the configuration directory. The
session fixtures read that file only when their own variable is unset, apply what the environment
does not set, and keep their outcome when neither names the variable: the run fails for the test
database, and the tests of the migration authority are skipped. These cases need no database: the
fixture function is called directly under a configuration directory of its own.
"""

import pytest

import conftest

URL = "LORELIBRARY_TEST_DATABASE_URL"
ADMIN = "LORELIBRARY_TEST_ADMIN_URL"
TRANSPORT = "LORELIBRARY_TEST_ADMIN_TRANSPORT"
OTHER = "postgresql://other@127.0.0.1:5434/other"
OTHER_ADMIN = "postgresql://postgres@127.0.0.1:5434/postgres"
NAMES = (
    URL,
    ADMIN,
    TRANSPORT,
    "LORELIBRARY_TEST_CLUSTER_ID",
    "LORE_LIBRARY_TEST_QMD_BIN",
)
GENERATED = {
    URL: "postgresql://lore_library_test:ci@127.0.0.1:5433/lore_library_test",
    "LORELIBRARY_TEST_ADMIN_URL": "postgresql://postgres@127.0.0.1:5433/postgres",
    "LORELIBRARY_TEST_ADMIN_TRANSPORT": "tcp",
    "LORELIBRARY_TEST_CLUSTER_ID": "7481234567890123456",
    "LORE_LIBRARY_TEST_QMD_BIN": "/opt/homebrew/bin/qmd",
}


@pytest.fixture
def settings(monkeypatch, tmp_path):
    """The settings file of this test, under a configuration directory that holds nothing yet."""
    for name in NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    return tmp_path / "stellatopia" / "env" / "lore-library-test.env"


def write(path, text=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        text if text is not None else "".join(f"{name}={value}\n" for name, value in GENERATED.items()),
        encoding="utf-8",
    )
    return path


def test_unset_variable_is_read_from_the_generated_settings(settings, monkeypatch):
    write(settings)

    assert conftest.run_dsn.__wrapped__() == GENERATED[URL]

    assert {name: conftest.env(name) for name in NAMES} == GENERATED


def test_set_variable_never_reads_the_file(settings, monkeypatch):
    # This line ends the run if the file is read.
    write(settings, "LORELIBRARY_TEST_DATABASE_URL postgresql://wrong\n")
    monkeypatch.setenv(URL, OTHER)

    assert conftest.run_dsn.__wrapped__() == OTHER

    assert all(conftest.env(name) is None for name in NAMES if name != URL)


def test_a_variable_of_the_environment_wins_over_the_file(settings, monkeypatch):
    write(settings)
    monkeypatch.setenv("LORELIBRARY_TEST_CLUSTER_ID", "1")

    assert conftest.run_dsn.__wrapped__() == GENERATED[URL]
    assert {name: conftest.env(name) for name in NAMES} == {
        **GENERATED,
        "LORELIBRARY_TEST_CLUSTER_ID": "1",
    }


@pytest.mark.parametrize(
    "text, reason",
    [
        (None, "does not exist"),
        ("LORELIBRARY_TEST_CLUSTER_ID=1\n", "is not set"),
        ("LORELIBRARY_TEST_DATABASE_URL postgresql://wrong\n", "is not NAME=value"),
    ],
)
def test_without_a_usable_database_setting_the_run_fails(settings, text, reason):
    if text is not None:
        write(settings, text)

    with pytest.raises(pytest.fail.Exception, match=reason):
        conftest.run_dsn.__wrapped__()

    assert conftest.env(URL) is None


def test_an_unset_admin_address_is_read_from_the_generated_settings(settings):
    # Nothing has loaded the file for this run: only the migration authority is asked for.
    write(settings)

    address = conftest.admin_url.__wrapped__()

    assert conftest.conninfo_to_dict(address) == {
        "host": "127.0.0.1",
        "port": "5433",
        "user": "postgres",
        "dbname": "postgres",
    }
    assert {name: conftest.env(name) for name in NAMES} == GENERATED


def test_a_set_admin_address_never_reads_the_file(settings, monkeypatch):
    # This line ends the run if the file is read.
    write(settings, "LORELIBRARY_TEST_DATABASE_URL postgresql://wrong\n")
    monkeypatch.setenv(ADMIN, OTHER_ADMIN)
    monkeypatch.setenv(TRANSPORT, "tcp")

    assert conftest.conninfo_to_dict(conftest.admin_url.__wrapped__()) == {
        "host": "127.0.0.1",
        "port": "5434",
        "user": "postgres",
        "dbname": "postgres",
    }

    assert all(conftest.env(name) is None for name in NAMES if name not in (ADMIN, TRANSPORT))


def test_without_the_generated_settings_the_admin_address_is_still_skipped(settings):
    with pytest.raises(pytest.skip.Exception, match="LORELIBRARY_TEST_ADMIN_URL is not set"):
        conftest.admin_url.__wrapped__()

    assert all(conftest.env(name) is None for name in NAMES)


def test_a_missing_file_is_required_only_for_the_test_database(settings):
    # One function serves both fixtures; whether the file has to be there is the one difference.
    with pytest.raises(pytest.fail.Exception, match="does not exist"):
        conftest.test_setting(URL, file_required=True)

    assert conftest.test_setting(ADMIN, file_required=False) is None
    assert all(conftest.env(name) is None for name in NAMES)


def test_settings_file_lines(tmp_path):
    path = write(tmp_path / "settings.env", "A=1\n")
    assert conftest.read_settings(path) == {"A": "1"}

    path.write_text(
        "# a comment\n"
        "\n"
        "  \n"
        "A=1\n"
        "B=a=b\n"
        'C="quoted value"\n'
        "D='single quoted'\n"
        'E="unbalanced\n'
        "F=/path with spaces/x\n",
        encoding="utf-8",
    )
    assert conftest.read_settings(path) == {
        "A": "1",
        "B": "a=b",
        "C": "quoted value",
        "D": "single quoted",
        "E": '"unbalanced',
        "F": "/path with spaces/x",
    }

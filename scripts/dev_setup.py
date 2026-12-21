#!/usr/bin/env python3
"""Development environment of this repository on one Mac; the entry point is ``scripts/dev-setup.sh``.

Every step first looks for what it would create, so a second run changes nothing:

1. The pinned tools: uv, ``@tobilu/qmd`` and ``opencode-ai`` through npm, and the locked project
   environment.
2. One PostgreSQL 16 container ``lore-library-pg16``, bound to ``127.0.0.1:5433``.
3. The runtime logins and databases of the isolation contract that CI uses, and the migrations.
4. The runtime directory ``~/.local/share/stellatopia/runtime``, outside every repository and
   installed once for every checkout: the public OpenCode model catalog and the plugin SDK of the
   pinned OpenCode version, which the product requires before any model run.
5. Non-secret local settings under ``~/.config/stellatopia/env/``. An existing file is kept.

The script uses no sudo and changes no system, shell or npm configuration. It removes no tool,
container, volume, database or role. It handles no credential: the container trusts every loopback
connection, so the password in a generated URL is the throwaway placeholder that CI uses.

A new Mac has neither uv nor its directory on ``PATH``. The script uses the uv it unpacked by its
path for its own commands, so one run finishes; the shell is told to put the directory on ``PATH``.
"""

import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

UV_VERSION = "0.14.0"
UV_EXECUTABLES = ("uv", "uvx")  # the release archive also holds a README and two licence files
UV_ASSET = {("Darwin", "arm64"): "aarch64-apple-darwin", ("Darwin", "x86_64"): "x86_64-apple-darwin"}
QMD_PACKAGE, QMD_VERSION = "@tobilu/qmd", "2.9.0"
OPENCODE_PACKAGE, OPENCODE_VERSION = "opencode-ai", "1.19.6"
PYTHON_VERSION = "3.12"
MINIMUM_PYTHON = (3, 9)  # of the python3 that runs this script; the product needs PYTHON_VERSION

IMAGE = "postgres:16"
CONTAINER = "lore-library-pg16"
VOLUME = "lore-library-pg16-data"
DB_HOST, DB_PORT = "127.0.0.1", 5433
ADMIN = f"postgresql://postgres@{DB_HOST}:{DB_PORT}"
PLACEHOLDER = "ci"
LOGINS = ("lore_library_dev", "lore_library_test")
DATABASES = (*LOGINS, "ai_compose_kit_dev", "ai_compose_kit_test")
CONNECTION_LIMIT = 5

MODEL_CATALOG_URL = "https://models.dev/api.json"
# Outside every repository, installed once and shared by every checkout: the place of runtime state.
RUNTIME_DIR = (
    Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "stellatopia" / "runtime"
)
SOURCE_ROOT = RUNTIME_DIR / "source-root"  # the originals the development service stores
CURL = ("curl", "--fail", "--location", "--silent", "--show-error", "--retry", "3")
PSQL = (
    "psql",
    "--no-psqlrc",
    "--quiet",
    "--tuples-only",
    "--no-align",
    "--set",
    "ON_ERROR_STOP=1",
    "--username",
    "postgres",
)

CONFIG_HOME = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
ENV_DIR = CONFIG_HOME / "stellatopia" / "env"
DEV_ENV = ENV_DIR / "lore-library-dev.env"
TEST_ENV = ENV_DIR / "lore-library-test.env"
CLUSTER_ID = "LORELIBRARY_TEST_CLUSTER_ID"

CHANGES = []
OFF_PATH = []  # tool directories this run uses by their path because PATH does not name them


def say(message):
    print(f"[dev-setup] {message}", flush=True)


def fail(message):
    print(f"[dev-setup] STOP: {message}", file=sys.stderr, flush=True)
    sys.exit(1)


def changed(what):
    CHANGES.append(what)
    say(f"created: {what}")


def run(*command, env=None, stdin=None, check=True, show=False):
    """One command with its output captured. A failing command ends the setup with that output."""
    command = [str(part) for part in command]
    result = subprocess.run(command, env=env, input=stdin, text=True, capture_output=True)
    output = (result.stdout + result.stderr).strip()
    if result.returncode != 0 and check:
        fail(f"this command exited with status {result.returncode}:\n$ {shlex.join(command)}\n{output}")
    if show and output:
        print("\n".join("    " + line for line in output.splitlines()[-12:]), flush=True)
    return result


def product_environment(**values):
    """The ambient environment without any LORE_LIBRARY_* or LORELIBRARY_* setting, plus ``values``.

    A settings file passed to uv never replaces a variable that is already set, so commands that
    must see exactly the generated settings start from this environment.
    """
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("LORE_LIBRARY_", "LORELIBRARY_"))
    }
    environment.update(values)
    return environment


# ---- tools ---------------------------------------------------------------------


def version_of(command):
    """The first version number that ``command --version`` prints, or None when it does not run."""
    try:
        result = subprocess.run([command, "--version"], text=True, capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    found = re.search(r"\d+\.\d+\.\d+", result.stdout + result.stderr) if result.returncode == 0 else None
    return found.group(0) if found else None


def use_directory(directory):
    """Put ``directory`` first on the PATH of the commands this script runs; the shell is not changed."""
    entries = [str(directory), *(entry for entry in os.environ.get("PATH", "").split(os.pathsep) if entry)]
    os.environ["PATH"] = os.pathsep.join(dict.fromkeys(entries))
    if directory not in OFF_PATH:
        OFF_PATH.append(directory)


def ensure_tool(command, version, install, *, replaceable, unpacked_into=None):
    """Install ``command`` at ``version`` unless the one on PATH already reports that version.

    A different version of a package manager tool is replaced by the pinned one. Anything else that
    differs was installed by other means and is reported, because the script cannot pin it.

    ``unpacked_into`` is the directory where ``install`` puts the command when it is not on PATH.
    The copy there is then used by its path, so that this run goes on; a different version there is
    reported like one on PATH and is never overwritten.
    """
    found = shutil.which(command)
    present = version_of(found) if found else None
    if present == version:
        say(f"{command} {version} is installed: {found}")
        return
    if present is not None and not replaceable:
        fail(
            f"{command} {present} is installed at {found} and this repository pins {version}. "
            "Put the pinned version first on PATH and run again; nothing is replaced."
        )
    unpacked = unpacked_into / command if unpacked_into is not None else None
    if not found and unpacked is not None:
        # A link there, even to nothing, is not an absent file: a new copy would be written to its target.
        if (unpacked.exists() or unpacked.is_symlink()) and version_of(str(unpacked)) != version:
            fail(
                f"{command} at {unpacked} reports {version_of(str(unpacked)) or 'no version'} "
                f"and this repository pins {version}. Nothing is replaced; remove it and run again."
            )
        if unpacked.is_file():
            use_directory(unpacked_into)
            say(f"{command} {version} is installed but not on PATH: used by its path, {unpacked}")
            return
    install()
    found = shutil.which(command)
    if not found and unpacked is not None and version_of(str(unpacked)) == version:
        use_directory(unpacked_into)
        found = shutil.which(command)
    if not found or version_of(found) != version:
        fail(
            f"{command} {version} was installed but is not usable on PATH (found {found}). "
            "Put its directory on PATH and run again."
        )
    changed(f"{command} {version} at {found}")


def uv_directory():
    """Where this script unpacks uv. A new Mac does not have this directory on PATH."""
    return Path(os.environ.get("XDG_BIN_HOME") or Path.home() / ".local" / "bin")


def unpack_uv(archive, directory):
    """Only the executables of the verified archive, each exactly once, executable and regular.

    Each is checked, and each place it goes is seen to be no link, before anything is written: the
    bytes written through a link would reach its target, wherever that is.
    """
    with tarfile.open(archive) as tar:
        executables = []
        for name in UV_EXECUTABLES:
            members = [item for item in tar.getmembers() if item.isfile() and Path(item.name).name == name]
            if len(members) != 1:
                fail(f"the uv {UV_VERSION} archive holds {len(members)} files named {name}, not one")
            target = directory / name
            if target.is_symlink():
                fail(
                    f"{target} is a symbolic link and nothing is written through it; remove it and run again"
                )
            executables.append((target, members[0]))
        for target, member in executables:
            target.write_bytes(tar.extractfile(member).read())
            target.chmod(0o755)


def install_uv():
    """The pinned uv release: downloaded with its published checksum, unpacked into the bin directory."""
    asset = UV_ASSET.get((platform.system(), platform.machine()))
    if not asset:
        fail(
            f"this script installs uv {UV_VERSION} on macOS only; "
            f"found {platform.system()} {platform.machine()}"
        )
    directory = uv_directory()
    release = f"https://github.com/astral-sh/uv/releases/download/{UV_VERSION}/uv-{asset}.tar.gz"
    say(f"installing uv {UV_VERSION} into {directory}")
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="lore-library-uv-") as scratch:
        # The download is untrusted content: it stays in this new, empty directory, and only regular
        # files of the verified archive are copied out of it.
        archive, checksum = Path(scratch) / "uv.tar.gz", Path(scratch) / "uv.tar.gz.sha256"
        for path, url in ((archive, release), (checksum, release + ".sha256")):
            run(*CURL, "--output", path, url)
        expected = checksum.read_text(encoding="utf-8").split()[0]
        if hashlib.sha256(archive.read_bytes()).hexdigest() != expected:
            fail(f"uv {UV_VERSION}: the downloaded archive does not match its published checksum")
        unpack_uv(archive, directory)


def refuse_inside_repository(path):
    """The runtime directory belongs outside every Git working tree.

    OpenCode takes the working tree above its own directory for its project; a runtime directory
    inside a checkout would make that checkout the project of every model run.
    """
    existing = path
    while not existing.exists():
        existing = existing.parent
    toplevel = run("git", "-C", existing, "rev-parse", "--show-toplevel", check=False)
    if toplevel.returncode == 0:
        fail(
            f"{path} lies inside the Git working tree {toplevel.stdout.strip()}. "
            "The runtime directory belongs outside every repository."
        )


def ensure_tools():
    for command in ("docker", "node", "npm", "git", "curl"):
        if not shutil.which(command):
            fail(f"{command} is required on PATH before the environment can be set up")
    ensure_tool("uv", UV_VERSION, install_uv, replaceable=False, unpacked_into=uv_directory())
    ensure_tool(
        "qmd",
        QMD_VERSION,
        lambda: run("npm", "install", "--global", f"{QMD_PACKAGE}@{QMD_VERSION}", show=True),
        replaceable=True,
    )
    ensure_tool(
        "opencode",
        OPENCODE_VERSION,
        lambda: run("npm", "install", "--global", f"{OPENCODE_PACKAGE}@{OPENCODE_VERSION}", show=True),
        replaceable=True,
    )


def ensure_project():
    """The locked environment and its Python interpreter; uv downloads the interpreter when absent."""
    say(f"checking the locked environment with Python {PYTHON_VERSION}")
    run("uv", "--directory", ROOT, "sync", "--frozen", "--python", PYTHON_VERSION, show=True)
    say(f"project environment ready in {ROOT / '.venv'}")


# ---- database ------------------------------------------------------------------


def docker(*arguments, stdin=None, check=True):
    return run("docker", *arguments, stdin=stdin, check=check)


def psql(sql, database="postgres", container=CONTAINER):
    """Rows of SQL run as the bootstrap superuser inside the container; each value is one line."""
    result = docker("exec", "--interactive", container, *PSQL, "--dbname", database, stdin=sql, check=False)
    if result.returncode != 0:
        fail(f"SQL on {container}/{database} failed:\n{result.stdout}{result.stderr}")
    return [line for line in result.stdout.splitlines() if line]


def claim_port(container):
    """Nothing else may hold the database port before the container is created on it."""
    holders = docker("ps", "--filter", f"publish={DB_PORT}", "--format", "{{.Names}}").stdout.split()
    if holders:
        fail(
            f"port {DB_HOST}:{DB_PORT} is published by another container ({', '.join(holders)}). "
            f"{container} cannot be created beside it, and nothing is stopped or removed here. "
            "Stop or remove that container yourself, then run again."
        )
    try:
        with socket.create_connection((DB_HOST, DB_PORT), timeout=1):
            busy = True
    except OSError:
        busy = False
    if busy:
        fail(
            f"another program on this machine accepts connections on {DB_HOST}:{DB_PORT}. "
            f"{container} cannot be created beside it, and nothing is stopped here."
        )


def ensure_container(container=CONTAINER, volume=VOLUME):
    """One running container with the expected image, loopback binding and data volume."""
    state = docker("inspect", container, check=False)
    if state.returncode != 0:
        claim_port(container)
        docker(
            "run",
            "--detach",
            "--name",
            container,
            "--mount",
            f"source={volume},target=/var/lib/postgresql/data",
            "--publish",
            f"{DB_HOST}:{DB_PORT}:5432",
            "--env",
            "POSTGRES_HOST_AUTH_METHOD=trust",
            "--env",
            f"POSTGRES_PASSWORD={PLACEHOLDER}",
            IMAGE,
        )
        changed(f"container {container} ({IMAGE}) with volume {volume}, bound to {DB_HOST}:{DB_PORT}")
    else:
        info = json.loads(state.stdout)[0]
        mounts = [item for item in info["Mounts"] if item["Destination"] == "/var/lib/postgresql/data"]
        differences = []
        if info["Config"]["Image"] != IMAGE:
            differences.append(f"image {info['Config']['Image']} instead of {IMAGE}")
        binding = info["HostConfig"]["PortBindings"].get("5432/tcp")
        if binding != [{"HostIp": DB_HOST, "HostPort": str(DB_PORT)}]:
            differences.append(f"port binding {binding} instead of {DB_HOST}:{DB_PORT}")
        if len(mounts) != 1 or mounts[0].get("Name") != volume:
            differences.append(f"data mount {[item.get('Name') for item in mounts]} instead of {volume}")
        if differences:
            fail(
                f"container {container} exists but differs from what this script creates: "
                f"{'; '.join(differences)}. It is left untouched."
            )
        if info["State"]["Running"]:
            say(f"container {container} is running: reused")
        else:
            docker("start", container)
            changed(f"start of the stopped container {container}")
    deadline = time.monotonic() + 90
    while docker(
        "exec", container, "pg_isready", "--host", "127.0.0.1", "--username", "postgres", check=False
    ).returncode:
        if time.monotonic() > deadline:
            fail(f"{container} does not answer on TCP inside the container; see docker logs {container}")
        time.sleep(1)


GRANTS = """
REVOKE ALL ON DATABASE {database} FROM PUBLIC;
GRANT CONNECT ON DATABASE {database} TO {login};
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO {login};
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {login};
ALTER ROLE {login} SET search_path = public;
"""  # both names are two of the fixed identifiers above, never input
CREATE_ROLE = (
    "CREATE ROLE {login} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS "
    "CONNECTION LIMIT {limit} PASSWORD '{password}'"
)
CREATE_DATABASE = (
    "CREATE DATABASE {database} OWNER postgres ENCODING 'UTF8' TEMPLATE template0 "
    "LC_COLLATE 'C.UTF-8' LC_CTYPE 'C.UTF-8'"
)
PRIVATE_DATABASES = DATABASES[len(LOGINS) :]


def ensure_cluster(container=CONTAINER):
    """The logins and databases of CI's isolation contract. Existing objects are never dropped."""
    if psql(
        "SELECT has_database_privilege('public', 'postgres', 'CONNECT') "
        "OR has_database_privilege('public', 'template1', 'CONNECT')",
        container=container,
    ) == ["t"]:
        psql(
            "REVOKE ALL ON DATABASE postgres FROM PUBLIC;\nREVOKE ALL ON DATABASE template1 FROM PUBLIC;",
            container=container,
        )
        changed(f"CONNECT of PUBLIC withdrawn on postgres and template1 in {container}")
    for login in LOGINS:
        if not psql(f"SELECT 1 FROM pg_roles WHERE rolname = '{login}'", container=container):
            psql(
                CREATE_ROLE.format(login=login, limit=CONNECTION_LIMIT, password=PLACEHOLDER),
                container=container,
            )
            changed(f"login {login} in {container}")
    for database in DATABASES:
        if not psql(f"SELECT 1 FROM pg_database WHERE datname = '{database}'", container=container):
            psql(CREATE_DATABASE.format(database=database), container=container)
            changed(f"database {database} in {container}")
    for database in PRIVATE_DATABASES:  # they exist only to be refused: nothing may connect to them
        psql(f"REVOKE ALL ON DATABASE {database} FROM PUBLIC", container=container)
    for login in LOGINS:  # each runtime login reaches its own database, named like the login
        psql(GRANTS.format(database=login, login=login), database=login, container=container)
    verify_cluster(container)


def verify_cluster(container=CONTAINER):
    """Compare the catalog with the isolation contract of CI; a difference ends the setup."""
    checks = [
        (
            "maintenance databases closed to PUBLIC",
            "postgres",
            "SELECT NOT has_database_privilege('public', 'postgres', 'CONNECT'), "
            "NOT has_database_privilege('public', 'template1', 'CONNECT')",
            "t|t",
        )
    ]
    for login in LOGINS:
        role = f"'{login}'"
        checks.append(
            (
                f"login {login}",
                "postgres",
                f"SELECT NOT rolsuper AND NOT rolcreatedb AND NOT rolcreaterole AND NOT rolreplication "
                f"AND NOT rolbypassrls, rolcanlogin FROM pg_roles WHERE rolname = {role}",
                "t|t",
            )
        )
        checks.append(
            (
                f"database {login}",
                login,
                f"SELECT has_database_privilege({role}, current_database(), 'CONNECT'), "
                f"NOT has_database_privilege({role}, current_database(), 'TEMP'), "
                "NOT has_database_privilege('public', current_database(), 'CONNECT'), "
                f"has_schema_privilege({role}, 'public', 'USAGE'), "
                f"NOT has_schema_privilege({role}, 'public', 'CREATE'), "
                "NOT has_schema_privilege('public', 'public', 'USAGE'), "
                "(SELECT array_agg(DISTINCT e.privilege_type ORDER BY e.privilege_type) "
                "= ARRAY['DELETE', 'INSERT', 'SELECT', 'UPDATE'] "
                "FROM pg_default_acl d CROSS JOIN LATERAL aclexplode(d.defaclacl) e "
                f"WHERE d.defaclnamespace = 'public'::regnamespace AND e.grantee = {role}::regrole)",
                "t|t|t|t|t|t|t",
            )
        )
    for database in PRIVATE_DATABASES:
        checks.append(
            (
                f"database {database} closed to PUBLIC",
                "postgres",
                f"SELECT NOT has_database_privilege('public', '{database}', 'CONNECT')",
                "t",
            )
        )
    for name, database, query, expected in checks:
        actual = psql(query, database, container)
        if actual != [expected]:
            fail(
                f"{name} in {container} differs from the isolation contract: "
                f"got {actual}, expected [{expected}]"
            )
    say(f"the cluster in {container} satisfies the isolation contract of CI")


def cluster_identifier(container=CONTAINER):
    return psql("SELECT system_identifier FROM pg_control_system()", container=container)[0]


def migrate():
    """The product migrations on both databases; repeating them validates the ledger only."""
    for database in LOGINS:
        output = run(
            "uv",
            "--directory",
            ROOT,
            "run",
            "--frozen",
            "python",
            "-m",
            "lore_library.migrate",
            env=product_environment(LORE_LIBRARY_MIGRATION_URL=f"{ADMIN}/{database}"),
        ).stdout.strip()
        say(f"{database}: {output}")
        if not output.endswith("Applied 0 migration(s)"):
            changed(f"schema of {database} ({output})")


# ---- model runtime assets -------------------------------------------------------

# What the runtime writes into the .gitignore of its configuration directory, and the entries the
# product admits beside it: RUNTIME_GITIGNORE and CONFIG_ENTRIES of lore_library.knowledge.opencode.
# Copied because the python3 that runs this script never imports the product; a test holds them equal.
RUNTIME_GITIGNORE = b"node_modules\npackage.json\npackage-lock.json\nbun.lock\n.gitignore"
CONFIG_ENTRIES = frozenset({"opencode.json", "package.json", "package-lock.json", "node_modules"})


def valid_catalog(path):
    """The rule of ``lore_library.knowledge.opencode.verify`` for the preinstalled model catalog."""
    try:
        models = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (
        isinstance(models, dict)
        and bool(models)
        and all(
            isinstance(provider, dict)
            and isinstance(provider.get("models"), dict)
            and bool(provider["models"])
            for provider in models.values()
        )
    )


def ensure_catalog():
    """The public model catalog, fetched directly. ``opencode models`` does not write this file."""
    path = RUNTIME_DIR / "opencode" / "cache" / "opencode" / "models.json"
    if path.is_symlink() or path.exists():
        if not path.is_symlink() and valid_catalog(path):
            say(f"model catalog is installed: {path}")
            return
        fail(
            f"{path} exists but is not a valid model catalog. It is left untouched; remove it and run again."
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".partial")
    say(f"fetching the model catalog from {MODEL_CATALOG_URL}")
    run(*CURL, "--max-time", "300", "--output", partial, MODEL_CATALOG_URL)
    if not valid_catalog(partial):
        partial.unlink()
        fail(f"{MODEL_CATALOG_URL} did not return a valid model catalog")
    partial.replace(path)
    changed(f"model catalog at {path} ({path.stat().st_size} bytes)")


def ensure_plugin_sdk(version):
    """The plugin SDK of the pinned OpenCode version in its configuration directory.

    npm installs it with its own default policy for lifecycle scripts, which this script neither
    changes nor overrides. The result is held to the rules the product applies before every model run.
    """
    config = RUNTIME_DIR / "opencode" / "config" / "opencode"
    config.mkdir(parents=True, exist_ok=True)
    package = config / "package.json"
    manifest = (
        json.dumps(
            {
                "name": "lore-library-runtime",
                "private": True,
                "dependencies": {"@opencode-ai/plugin": version},
            },
            indent=2,
        )
        + "\n"
    )
    if package.is_symlink() or package.exists():
        if package.is_symlink() or package.read_text(encoding="utf-8") != manifest:
            fail(
                f"{package} was changed after it was generated. "
                "It is left untouched; remove it and run again."
            )
    else:
        package.write_text(manifest, encoding="utf-8")
    plugin = config / "node_modules" / "@opencode-ai" / "plugin" / "package.json"
    installed = None
    if plugin.is_file():
        try:
            installed = json.loads(plugin.read_text(encoding="utf-8")).get("version")
        except (OSError, ValueError):
            pass
    if installed != version or not (config / "package-lock.json").is_file():
        say(f"installing the plugin SDK @opencode-ai/plugin {version} into {config}")
        run("npm", "install", "--prefix", config, "--no-audit", "--no-fund", show=True)
        changed(f"plugin SDK @opencode-ai/plugin {version} in {config}")
    else:
        say(f"plugin SDK @opencode-ai/plugin {version} is installed: {config}")
    verify_sdk(config, version)


def product_runtime_version():
    """The OpenCode version that the product pins, read with the locked interpreter.

    The product needs Python 3.12, while the ``python3`` that runs this script may be older, as on a
    new Mac. The product module is imported by the project environment only, never by the
    interpreter of this script.
    """
    version = run(
        "uv",
        "--directory",
        ROOT,
        "run",
        "--frozen",
        "python",
        "-c",
        "from lore_library.knowledge import runtime; print(runtime.RUNTIME_VERSION)",
    ).stdout.strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        fail(f"the product did not report its pinned OpenCode version: {version!r}")
    return version


def verify_sdk(config, version):
    """The SDK rules of ``lore_library.knowledge.opencode.verify``; the service adds the other entries."""
    unexpected = sorted(
        item.name
        for item in config.iterdir()
        if item.name not in CONFIG_ENTRIES and item.name != ".gitignore"
    )
    if unexpected:
        fail(f"npm left unexpected entries in {config}: {unexpected}. Remove them and run again.")
    written = config / ".gitignore"
    if written.is_symlink() or written.exists():
        if written.is_symlink() or not written.is_file():
            fail(f"the runtime-written .gitignore is not a regular file: {written}")
        if written.read_bytes() != RUNTIME_GITIGNORE:
            fail(f"the runtime-written .gitignore holds unexpected content: {written}")
    sdk = config / "node_modules"
    plugin = sdk / "@opencode-ai" / "plugin"
    if sdk.is_symlink() or not sdk.is_dir():
        fail(f"the plugin SDK directory is missing or is a link: {sdk}")
    files = (
        config / "package.json",
        config / "package-lock.json",
        plugin / "package.json",
        plugin / "dist" / "index.js",
    )
    missing = [str(path.relative_to(config)) for path in files if path.is_symlink() or not path.is_file()]
    if missing:
        fail(f"the plugin SDK in {config} is incomplete; not a regular file: {missing}")
    for path in (config / "package.json", config / "package-lock.json"):
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            manifest = None
        if not isinstance(manifest, dict):
            fail(f"the plugin SDK {path.name} in {config} is not a JSON object")
    metadata = json.loads((plugin / "package.json").read_text(encoding="utf-8"))
    if metadata.get("name") != "@opencode-ai/plugin" or metadata.get("version") != version:
        fail(
            f"the plugin SDK must be @opencode-ai/plugin {version}; "
            f"found {metadata.get('name')} {metadata.get('version')}"
        )
    boundary = sdk.resolve()
    for current, directories, names in os.walk(sdk, followlinks=False):
        for name in directories + names:
            item = Path(current) / name
            if item.is_symlink() and not item.resolve().is_relative_to(boundary):
                fail(f"a link of the plugin SDK leaves its directory: {item}")
    say(f"the plugin SDK in {config} satisfies the rules of the product")


# ---- settings ------------------------------------------------------------------


def binary(name):
    return shutil.which(name)


def settings_lines(cluster, qmd, opencode):
    header = [
        "# Generated by scripts/dev-setup.sh. Later runs keep this file as it is.",
        "# No secret is stored here: the database container trusts every loopback connection, so",
        f"# the password in a URL is the placeholder that CI uses ({PLACEHOLDER}).",
    ]
    dev = [
        *header,
        "",
        f"LORE_LIBRARY_MIGRATION_URL={ADMIN}/lore_library_dev",
        f"LORE_LIBRARY_DATABASE_URL=postgresql://lore_library_dev:{PLACEHOLDER}@{DB_HOST}:{DB_PORT}/lore_library_dev",
        "LORE_LIBRARY_HOST=127.0.0.1",
        "LORE_LIBRARY_PORT=8000",
        "LORE_LIBRARY_API_URL=http://127.0.0.1:8000",
        f"LORE_LIBRARY_SOURCE_ROOT={SOURCE_ROOT}",
        f"LORE_LIBRARY_RUNTIME_DIR={RUNTIME_DIR}",
        f"LORE_LIBRARY_QMD_BIN={qmd}",
        f"LORE_LIBRARY_OPENCODE_BIN={opencode}",
        "# Without the three model settings generation and answers answer 503. The service has no",
        "# provider default. The token command reads the key; the key itself belongs nowhere in a file",
        "# of this directory (see ~/.config/stellatopia/secrets/README.md).",
        "#LORE_LIBRARY_MODEL=<provider/model>",
        "#LORE_LIBRARY_LLM_BASE_URL=<https endpoint of the provider>",
        '#LORE_LIBRARY_TOKEN_COMMAND="cat <file that holds the key>"',
        "",
    ]
    test = [
        *header,
        "",
        f"LORELIBRARY_TEST_DATABASE_URL=postgresql://lore_library_test:{PLACEHOLDER}@{DB_HOST}:{DB_PORT}/lore_library_test",
        f"LORELIBRARY_TEST_ADMIN_URL={ADMIN}/postgres",
        "# The cluster runs in a container, so its socket directory cannot be opened from macOS and",
        "# the migration authority is reached over loopback TCP (admin_transport in tests/conftest.py).",
        "LORELIBRARY_TEST_ADMIN_TRANSPORT=tcp",
        f"{CLUSTER_ID}={cluster}",
        f"LORE_LIBRARY_TEST_QMD_BIN={qmd}",
        "",
    ]
    return {"dev": dev, "test": test}


def write_settings(path, lines, cluster):
    """Write a settings file once. An existing one is kept, but it must name the live cluster.

    A link there is refused like in ``unpack_uv``: through a link, even to nothing, the file would
    be written to its target.
    """
    if path.is_symlink():
        fail(f"{path} is a symbolic link and nothing is written through it; remove it and run again")
    if path.exists():
        recorded = [
            line.split("=", 1)[1]
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.startswith(CLUSTER_ID + "=")
        ]
        if recorded and recorded != [cluster]:
            fail(
                f"{path} names cluster {recorded[0]}; the database on {DB_HOST}:{DB_PORT} is cluster "
                f"{cluster}. The file is kept. Remove it and run again once the intended cluster "
                "is the one on this port."
            )
        say(f"{path} exists: kept")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    changed(f"settings in {path}")


CONNECTION_CHECK = """
import os
import psycopg

cluster = int(os.environ["LORELIBRARY_TEST_CLUSTER_ID"])

def identity(url):
    with psycopg.connect(url, connect_timeout=5) as conn:
        return conn.execute(
            "SELECT current_database(), current_user, "
            "(SELECT system_identifier FROM pg_control_system()), "
            "(SELECT rolsuper FROM pg_roles WHERE rolname = current_user)"
        ).fetchone()

logins = (
    ("test runtime login", "LORELIBRARY_TEST_DATABASE_URL", "lore_library_test", False),
    ("development runtime login", "LORE_LIBRARY_DATABASE_URL", "lore_library_dev", False),
    ("migration authority", "LORELIBRARY_TEST_ADMIN_URL", "postgres", True),
)
for name, variable, database, superuser in logins:
    found = identity(os.environ[variable])
    assert found == (database, database, cluster, superuser), (name, found)
    print("verified over TCP:", name, "reaches", database, "as", database)
"""


def verify_connections():
    """Each generated login reaches its own database of the identified cluster from this machine."""
    run(
        "uv",
        "--directory",
        ROOT,
        "run",
        "--frozen",
        "--env-file",
        DEV_ENV,
        "--env-file",
        TEST_ENV,
        "python",
        "-c",
        CONNECTION_CHECK,
        env=product_environment(),
        show=True,
    )


def ensure_source_root():
    """The directory of the originals that the development service stores, below the runtime one.

    It is listed with what the run created; it is left alone when it is there.
    """
    if not SOURCE_ROOT.exists():
        SOURCE_ROOT.mkdir(parents=True, exist_ok=True)
        changed(f"directory {SOURCE_ROOT}")


def setup():
    if platform.system() != "Darwin":
        fail(f"this script sets up macOS; found {platform.system()}. On Linux use the CI environment.")
    if sys.version_info < MINIMUM_PYTHON:
        fail(
            f"this script needs Python {'.'.join(map(str, MINIMUM_PYTHON))} or later; "
            f"{sys.executable} is {platform.python_version()}. Nothing has been changed."
        )
    refuse_inside_repository(RUNTIME_DIR)
    say(f"repository {ROOT}")
    say(f"settings directory {ENV_DIR}")
    say(f"runtime directory {RUNTIME_DIR}")
    ensure_tools()
    ensure_project()
    ensure_container()
    ensure_cluster()
    cluster = cluster_identifier()
    migrate()
    ensure_source_root()
    ensure_catalog()
    pinned = product_runtime_version()
    if pinned != OPENCODE_VERSION:
        fail(f"the product pins OpenCode {pinned}; this script installs {OPENCODE_VERSION}")
    ensure_plugin_sdk(pinned)
    lines = settings_lines(cluster, binary("qmd"), binary("opencode"))
    write_settings(DEV_ENV, lines["dev"], cluster)
    write_settings(TEST_ENV, lines["test"], cluster)
    verify_connections()
    say(
        "the environment is ready. "
        + ("This run created: " + "; ".join(CHANGES) if CHANGES else "This run changed nothing.")
    )
    print(f"Next, from {ROOT}:", flush=True)
    if OFF_PATH:
        directory = OFF_PATH[0]
        print(f"  # {directory} is not on PATH: add it to PATH in this shell before the next commands;")
        print("  # a new terminal picks it up once the shell configuration names it.", flush=True)
    print("  uv run ruff check . && uv run ruff format --check .", flush=True)
    print("  uv run pytest", flush=True)
    print(
        f"  uv run --env-file {DEV_ENV} python -m lore_library    (after the model settings are filled in)",
        flush=True,
    )


if __name__ == "__main__":
    setup()

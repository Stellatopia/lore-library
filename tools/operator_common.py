"""Shared pieces of the local operator scripts: start, check the model configuration, backup/restore.

The scripts work on explicit directories and never reach into a library other than the one named.
Everything a person has to act on is an ``OperatorError``: one plain line, no traceback.
"""

from __future__ import annotations

import fcntl
import json
import os
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lore_library import frontmatter  # noqa: E402
from lore_library.files_api import lock_path  # noqa: E402
from lore_library.library_git import LibraryError  # noqa: E402
from lore_library.library_git import refuse_inside_repository as refuse_inside_git_repository  # noqa: E402

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
DEFAULT_STORAGE = "files"
REGISTRY = "wikis.json"
HUB = "hub"
HUB_PATH = "<HUB>"
ROOT_FILES = ("wikis.json", "_index.md", "log.md")
TOPICS = "topics"
ARCHIVE = ".archive"


class OperatorError(Exception):
    """A refusal or a failure that a person can act on."""


def configured_home(env=None):
    env = os.environ if env is None else env
    return Path(env.get("HOME") or str(Path.home()))


def default_root(env=None):
    return configured_home(env) / ".local/share/stellatopia/libraries"


def default_runtime_dir(env=None):
    return configured_home(env) / ".local/share/stellatopia/runtime"


def configured_path(env, variable, fallback):
    """The absolute path ``variable`` names, or ``fallback`` when the variable is absent."""
    raw = env.get(variable)
    if raw is None:
        return fallback
    if raw == "":
        raise OperatorError(f"{variable} 不能是空值")
    return absolute_path(raw, variable)


def absolute_path(value, variable):
    path = Path(value)
    if not path.is_absolute():
        raise OperatorError(f"{variable} 必须是绝对路径（不要写 ~）：{value!r}")
    return path


def configured_host(env):
    host = env.get("LORE_LIBRARY_HOST", DEFAULT_HOST)
    if host not in ("127.0.0.1", "::1"):
        raise OperatorError(f"LORE_LIBRARY_HOST 只能是 127.0.0.1 或 ::1：{host!r}")
    return host


def configured_port(env):
    raw = env.get("LORE_LIBRARY_PORT", str(DEFAULT_PORT))
    if not raw.isdigit():
        raise OperatorError(f"LORE_LIBRARY_PORT 必须是 1 到 65535 的整数：{raw!r}")
    port = int(raw)
    if not 1 <= port <= 65535:
        raise OperatorError(f"LORE_LIBRARY_PORT 必须是 1 到 65535 的整数：{raw!r}")
    return port


def configured_source_root(env, given=None):
    """The optional separate originals directory: ``given``, else ``LORE_LIBRARY_SOURCE_ROOT``."""
    if given is not None:
        raw = given
    else:
        raw = env.get("LORE_LIBRARY_SOURCE_ROOT")
        if raw is None or raw == "":
            return None
    return absolute_path(raw, "原始资料目录（--source-root / LORE_LIBRARY_SOURCE_ROOT）")


def check_directory_chain(path, label):
    """Every existing level of ``path`` is a directory and none is a symbolic link."""
    absolute = Path(os.path.abspath(str(path)))
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current = current / part
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            break
        if stat.S_ISLNK(info.st_mode):
            raise OperatorError(f"{label} 的路径上有符号链接：{current}")
        if not stat.S_ISDIR(info.st_mode):
            raise OperatorError(f"{label} 不是目录（路径上已有同名文件）：{current}")


def nearest_existing(path):
    current = Path(os.path.abspath(str(path)))
    while not os.path.lexists(current):
        if current == current.parent:
            break
        current = current.parent
    return current


def refuse_inside_repository(path, label):
    """A library root is never inside a Git repository: neither its work tree nor its .git."""
    existing = nearest_existing(path)
    try:
        refuse_inside_git_repository(existing)
    except LibraryError as error:
        raise OperatorError(f"{label} 不能在 Git 仓库里：{error}") from None


def ensure_directory(path, label):
    """Make ``path`` (and its parents) exist as a real directory, then return it."""
    check_directory_chain(path, label)
    try:
        Path(path).mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise OperatorError(f"{label} 无法创建：{path}（{error.strerror}）") from None
    check_directory_chain(path, label)
    if not Path(path).is_dir():
        raise OperatorError(f"{label} 不是目录：{path}")
    return Path(path)


def require_writable(path, label):
    if not os.access(path, os.W_OK | os.X_OK):
        raise OperatorError(f"{label} 不可写：{path}（检查目录权限）")


def prepare_runtime_dir(path):
    runtime = ensure_directory(path, "运行目录")
    require_writable(runtime, "运行目录")
    return runtime


def prepare_library_root(path):
    """Check or create a library root: no links, no repository, writable, empty or a hub."""
    root = Path(path)
    refuse_inside_repository(root, "库根目录")
    root = ensure_directory(root, "库根目录")
    require_writable(root, "库根目录")
    check_root_layout(root)
    return root


def read_registry(root):
    """``wikis.json`` of ``root`` as a mapping of names to entries."""
    path = Path(root) / REGISTRY
    if not path.is_file():
        raise OperatorError(f"这里不是库根目录（没有 {REGISTRY}）：{root}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise OperatorError(f"{REGISTRY} 读不了或不是合法 JSON：{path}（{error}）") from None
    wikis = data.get("wikis") if isinstance(data, dict) else None
    if not isinstance(wikis, dict) or not all(isinstance(entry, dict) for entry in wikis.values()):
        raise OperatorError(f"{REGISTRY} 不是库根的登记表：{path}")
    return wikis


def check_root_layout(root):
    """A non-empty root must be a hub, and every active library's directory must be writable."""
    entries = [name for name in os.listdir(root) if not name.startswith(".")]
    if not entries:
        return
    missing = [name for name in ROOT_FILES if not (root / name).is_file()]
    if not (root / TOPICS).is_dir():
        missing.append(TOPICS)
    if missing:
        raise OperatorError(f"库根目录不是空目录，也不是库根目录：{root}（缺少：{'、'.join(missing)}）")
    wikis = read_registry(root)
    for name, entry in wikis.items():
        if name == HUB or entry.get("path") == HUB_PATH:
            continue
        if entry.get("status") == "archived":
            continue
        library = root / TOPICS / name
        if not os.path.lexists(library):
            continue
        if os.path.islink(library) or not library.is_dir():
            raise OperatorError(f"库 {name} 的目录不是普通目录：{library}")
        require_writable(library, f"库 {name} 的目录")
        git_dir = library / ".git"
        if os.path.islink(git_dir) or not git_dir.is_dir():
            raise OperatorError(f"库 {name} 的 Git 目录不存在：{git_dir}")
        require_writable(git_dir, f"库 {name} 的 Git 目录")


def check_disjoint(root, runtime_dir, label_a="库根目录", label_b="运行目录"):
    root_path = Path(root).absolute()
    runtime_path = Path(runtime_dir).resolve()
    if runtime_path.is_relative_to(root_path):
        raise OperatorError(f"{label_b}不能在{label_a}里面：{runtime_path} 在 {root_path} 里")
    if root_path.is_relative_to(runtime_path):
        raise OperatorError(f"{label_a}不能在{label_b}里面：{root_path} 在 {runtime_path} 里")


def library_root_identity(root):
    """The root path as the service hashes it for its lock: ``Path(root).absolute()``."""
    return Path(root).absolute()


def check_lock_free(runtime_dir, root):
    """Refuse while a service process holds the lock of ``root`` below ``runtime_dir``."""
    path = lock_path(Path(runtime_dir).resolve(), library_root_identity(root))
    if not path.exists():
        return
    try:
        handle = path.open("r")
    except OSError as error:
        raise OperatorError(f"无法检查库根目录的锁 {path}：{error.strerror}") from None
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise OperatorError(f"服务正在使用库根目录（锁 {path} 被占用），请先停服务再重试") from None
    except OSError as error:
        handle.close()
        raise OperatorError(f"无法检查库根目录的锁 {path}：{error.strerror}") from None
    fcntl.flock(handle, fcntl.LOCK_UN)
    handle.close()


@dataclass(frozen=True)
class LibraryEntry:
    name: str
    library_id: str
    directory: Path
    description: str


def config_wiki_id(library_dir, label="library"):
    """The ``wiki_id`` its ``config.md`` names, or an ``OperatorError`` when it cannot be read."""
    path = Path(library_dir) / "config.md"
    try:
        text = path.read_text(encoding="utf-8")
        fields = frontmatter.load(frontmatter.split(text)[0])
    except (OSError, UnicodeDecodeError, frontmatter.FrontmatterError) as error:
        raise OperatorError(f"{label} 的 config.md 读不了：{path}（{error}）") from None
    identity = fields.get("wiki_id")
    if not isinstance(identity, str) or not identity:
        raise OperatorError(f"{label} 的 config.md 没有 wiki_id：{path}")
    return identity


def require_registered_library(root, name):
    """The active library ``name`` of the root at ``root``, from ``wikis.json``."""
    root = Path(root)
    if not root.is_dir() or root.is_symlink():
        raise OperatorError(f"库根目录不存在或不是目录：{root}")
    wikis = read_registry(root)
    entry = wikis.get(name)
    if not isinstance(entry, dict) or entry.get("path") == HUB_PATH:
        available = sorted(
            item for item, value in wikis.items() if isinstance(value, dict) and value.get("path") != HUB_PATH
        )
        names = "、".join(available) if available else "无"
        raise OperatorError(f"库根里没有名为 {name!r} 的库；已登记的库：{names}")
    expected = f"{TOPICS}/{name}"
    archived = f"{TOPICS}/{ARCHIVE}/{name}"
    path = entry.get("path")
    if path == archived or entry.get("status") == "archived":
        raise OperatorError(f"库 {name!r} 已归档，先恢复这个库再操作")
    if path != expected:
        raise OperatorError(f"库 {name!r} 在 {REGISTRY} 里的路径不对：{path!r}（期望 {expected!r}）")
    directory = root / expected
    if os.path.islink(directory) or not directory.is_dir():
        raise OperatorError(f"库 {name!r} 的目录不在了：{directory}")
    git_dir = directory / ".git"
    if os.path.islink(git_dir) or not git_dir.is_dir():
        raise OperatorError(f"库 {name!r} 不是 Git 仓库（没有 .git 目录）：{directory}")
    identity = entry.get("id")
    if not isinstance(identity, str) or not identity:
        raise OperatorError(f"库 {name!r} 在 {REGISTRY} 里没有编号")
    description = entry.get("description")
    return LibraryEntry(
        name=name,
        library_id=identity,
        directory=directory,
        description=description if isinstance(description, str) else "",
    )

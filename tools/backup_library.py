"""Back up one library and its run records, and restore such a backup.

    # 备份一个显式指定的库（服务停止时运行）
    uv run python tools/backup_library.py backup --library <库名> --to <备份文件.tar.gz>

    # 恢复到库根（服务停止时运行）；默认恢复到一个空库根或同一库根
    uv run python tools/backup_library.py restore --from <备份文件.tar.gz>

库根默认读 ``LORE_LIBRARY_ROOT``（缺省 ``~/.local/share/stellatopia/libraries``），运行目录默认读
``LORE_LIBRARY_RUNTIME_DIR``（缺省 ``~/.local/share/stellatopia/runtime``），都可用命令行参数覆盖。
只打包显式指定的一个库：库的 Git 目录（其中 ``raw/`` 和 ``lore/originals/`` 就是文本和 PDF 原件）、
属于这个库的处理记录、以及（如果给了 ``--source-root`` / ``LORE_LIBRARY_SOURCE_ROOT``）这个库在独立
原始资料目录下的原件。备份是 tar.gz，里面有 ``manifest.json``、``library/``、``runs/`` 和可选的
``originals/``。恢复是反向：校验清单和文件、检查目标冲突，然后把库放回 ``topics/<库名>`` 并登记回库根。
"""

from __future__ import annotations

import argparse
import filecmp
import io
import json
import os
import re
import shutil
import stat
import sys
import tarfile
import tempfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lore_library.library_disk import WIKI_ID, valid_name  # noqa: E402
from lore_library.library_git import LibraryError  # noqa: E402
from lore_library.library_hub import LibraryHub  # noqa: E402
from lore_library.runs import KINDS  # noqa: E402
from tools import operator_common as common  # noqa: E402

BACKUP_FORMAT = "lore-library-backup-1"
MANIFEST = "manifest.json"
RUN_NAME = re.compile(r"^(?:" + "|".join(re.escape(kind) for kind in KINDS) + r")-[0-9a-fA-F-]{36}\.json$")
ALLOWED_TOP = (MANIFEST, "library", "runs", "originals")


def utc_now():
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def resolve_paths(env, args, *, root_exists):
    root = common.configured_path(env, "LORE_LIBRARY_ROOT", common.default_root(env))
    if args.root is not None:
        root = common.absolute_path(args.root, "--root")
    runtime_dir = common.configured_path(env, "LORE_LIBRARY_RUNTIME_DIR", common.default_runtime_dir(env))
    if args.runtime_dir is not None:
        runtime_dir = common.absolute_path(args.runtime_dir, "--runtime-dir")
    source_root = common.configured_source_root(env, args.source_root)
    if root_exists and (not root.is_dir() or root.is_symlink()):
        raise common.OperatorError(f"库根目录不存在或不是目录：{root}")
    return root, runtime_dir, source_root


def inspect_tree(path, label):
    """Refuse links and special files in a tree; return the number of regular files."""
    if path.is_symlink() or not path.is_dir():
        raise common.OperatorError(f"{label} 不是普通目录：{path}")
    count = 0
    for current, directories, files in os.walk(path, followlinks=False):
        for name in [*directories, *files]:
            full = Path(current) / name
            info = os.lstat(full)
            if stat.S_ISLNK(info.st_mode):
                raise common.OperatorError(f"{label} 里有符号链接，拒绝打包：{full}")
            if stat.S_ISDIR(info.st_mode):
                continue
            if stat.S_ISREG(info.st_mode):
                count += 1
                continue
            raise common.OperatorError(f"{label} 里有不是普通文件或目录的项目：{full}")
    return count


def add_tree(tar, source, arcname, label):
    count = inspect_tree(source, label)
    tar.add(str(source), arcname=arcname, recursive=True)
    return count


def library_runs(runtime_dir, library_id):
    """The run records of one library below ``<runtime>/runs``, in file-name order."""
    directory = runtime_dir / "runs"
    if not directory.is_dir():
        return []
    held = []
    for path in sorted(directory.glob("*.json")):
        if path.is_symlink() or not path.is_file() or not RUN_NAME.fullmatch(path.name):
            continue
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        if isinstance(record, dict) and record.get("library_id") == library_id:
            held.append(path)
    return held


def write_manifest(tar, entry, originals, run_count):
    manifest = {
        "format": BACKUP_FORMAT,
        "created_at": utc_now(),
        "library": {
            "name": entry.name,
            "id": entry.library_id,
            "description": entry.description,
        },
        "originals": originals,
        "runs": run_count,
    }
    data = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    info = tarfile.TarInfo(MANIFEST)
    info.size = len(data)
    info.mode = 0o600
    info.mtime = int(datetime.now(UTC).timestamp())
    tar.addfile(info, io.BytesIO(data))


def backup(args, env):
    root, runtime_dir, source_root = resolve_paths(env, args, root_exists=True)
    if os.path.lexists(runtime_dir) and (runtime_dir.is_symlink() or not runtime_dir.is_dir()):
        raise common.OperatorError(f"运行目录不是目录：{runtime_dir}")
    common.check_lock_free(runtime_dir, root)
    entry = common.require_registered_library(root, args.library)
    identity = common.config_wiki_id(entry.directory, f"库 {entry.name}")
    if identity != entry.library_id:
        raise common.OperatorError(
            f"库 {entry.name} 的 config.md 编号 {identity} 和库根登记 {entry.library_id} 不一致"
        )
    destination = common.absolute_path(args.to, "--to")
    if os.path.lexists(destination):
        raise common.OperatorError(f"备份目标已存在，不覆盖：{destination}")
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise common.OperatorError(
            f"备份目标目录无法创建：{destination.parent}（{error.strerror}）"
        ) from None
    if not os.access(destination.parent, os.W_OK | os.X_OK):
        raise common.OperatorError(f"备份目标目录不可写：{destination.parent}")
    originals_dir = None
    if source_root is not None:
        if source_root.is_symlink() or not source_root.is_dir():
            raise common.OperatorError(f"原始资料目录不存在或不是目录：{source_root}")
        candidate = source_root / entry.library_id
        if os.path.lexists(candidate):
            originals_dir = candidate
    records = library_runs(runtime_dir, entry.library_id)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".part", dir=destination.parent
    )
    os.close(descriptor)
    try:
        files = 0
        with tarfile.open(temporary, "w:gz") as tar:
            write_manifest(tar, entry, originals_dir is not None, len(records))
            files = add_tree(tar, entry.directory, "library", f"库 {entry.name} 的目录")
            for record in records:
                tar.add(str(record), arcname=f"runs/{record.name}", recursive=False)
            if originals_dir is not None:
                add_tree(tar, originals_dir, f"originals/{entry.library_id}", "原始资料目录")
        os.replace(temporary, destination)
    except common.OperatorError:
        Path(temporary).unlink(missing_ok=True)
        raise
    except OSError as error:
        Path(temporary).unlink(missing_ok=True)
        raise common.OperatorError(f"写备份失败：{destination}（{error}）") from None
    print(f"已备份库 {entry.name}（{entry.library_id}）到 {destination}")
    originals = "有" if originals_dir else "无"
    print(f"  库目录文件：{files} 个；处理记录：{len(records)} 条；独立原始资料目录：{originals}")
    return 0


# ---- restore ----------------------------------------------------------------------------------


def validated_members(tar):
    """Check every archive member path and type; return ``{name: member}``."""
    held = {}
    for member in tar.getmembers():
        name = member.name.rstrip("/") if member.isdir() else member.name
        if (
            not name
            or name.startswith("/")
            or "\\" in name
            or any(part in ("", ".", "..") for part in name.split("/"))
        ):
            raise common.OperatorError(f"备份里有不安全的路径：{member.name!r}")
        if member.issym() or member.islnk():
            raise common.OperatorError(f"备份里有链接，拒绝恢复：{name}")
        if not (member.isfile() or member.isdir()):
            raise common.OperatorError(f"备份里有不是普通文件或目录的项目：{name}")
        if name in held:
            raise common.OperatorError(f"备份里有重复条目：{name}")
        held[name] = member
    for name, member in held.items():
        top = name.split("/", 1)[0]
        if top not in ALLOWED_TOP:
            raise common.OperatorError(f"备份里有不认识的顶层项目：{name}")
        if top == MANIFEST and name != MANIFEST:
            raise common.OperatorError(f"备份里的清单路径不对：{name}")
        if top == "runs" and name != "runs":
            if not member.isfile() or name.count("/") != 1 or not RUN_NAME.fullmatch(name[len("runs/") :]):
                raise common.OperatorError(f"备份里的处理记录路径不对：{name}")
    return held


def read_manifest(tar, members):
    member = members.get(MANIFEST)
    if member is None or not member.isfile():
        raise common.OperatorError(f"备份里没有 {MANIFEST}")
    data = tar.extractfile(member).read()
    try:
        manifest = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise common.OperatorError(f"{MANIFEST} 不是合法 JSON：{error}") from None
    if not isinstance(manifest, dict) or manifest.get("format") != BACKUP_FORMAT:
        raise common.OperatorError(
            f"{MANIFEST} 的格式不认识：{manifest.get('format') if isinstance(manifest, dict) else None}"
        )
    library = manifest.get("library")
    if not isinstance(library, dict):
        raise common.OperatorError(f"{MANIFEST} 缺少 library")
    name, identity = library.get("name"), library.get("id")
    if not valid_name(name):
        raise common.OperatorError(f"{MANIFEST} 的库名不合法：{name!r}")
    if not isinstance(identity, str) or WIKI_ID.fullmatch(identity) is None:
        raise common.OperatorError(f"{MANIFEST} 的库编号不合法：{identity!r}")
    if not isinstance(manifest.get("originals"), bool):
        raise common.OperatorError(f"{MANIFEST} 的 originals 不是布尔值")
    return manifest


def check_extracted_library(library_dir, name, identity):
    if library_dir.is_symlink() or not library_dir.is_dir():
        raise common.OperatorError("备份里没有 library/ 目录")
    if not (library_dir / ".git").is_dir() or (library_dir / ".git").is_symlink():
        raise common.OperatorError("备份里的库没有 .git 目录")
    found = common.config_wiki_id(library_dir, f"备份里的库 {name}")
    if found != identity:
        raise common.OperatorError(f"备份里的库 config.md 编号 {found} 和清单 {identity} 不一致")


def check_target_root(root, name, identity):
    """Return whether ``root`` already registers this library; refuse a conflicting name."""
    if not (root / common.REGISTRY).exists():
        return False
    wikis = common.read_registry(root)
    entry = wikis.get(name)
    if entry is None or entry.get("path") == common.HUB_PATH:
        return False
    if entry.get("status") == "archived" or entry.get("path") == f"topics/.archive/{name}":
        raise common.OperatorError(f"目标库根里已有同名的归档库 {name}，请先处理它")
    if entry.get("id") != identity:
        raise common.OperatorError(
            f"目标库根里已有同名的库 {name}（编号 {entry.get('id')}），不是这个库（{identity}），拒绝覆盖"
        )
    if entry.get("path") != f"topics/{name}":
        raise common.OperatorError(f"目标库根里 {name} 的登记路径不对：{entry.get('path')!r}")
    return True


def check_runtime(runtime_dir, runs_to_write):
    runs_dir = runtime_dir / "runs"
    if runs_to_write and (runtime_dir.is_symlink() or (runtime_dir.exists() and not runtime_dir.is_dir())):
        raise common.OperatorError(f"运行目录不是普通目录：{runtime_dir}")
    if os.path.lexists(runs_dir) and (runs_dir.is_symlink() or not runs_dir.is_dir()):
        raise common.OperatorError(f"运行记录位置不是普通目录：{runs_dir}")
    pending = []
    for name, content in runs_to_write.items():
        target = runs_dir / name
        if os.path.lexists(target):
            if target.is_symlink() or not target.is_file() or target.read_bytes() != content:
                raise common.OperatorError(f"运行记录已存在且内容不同：{target}")
            continue
        pending.append((target, content))
    return pending


def check_originals(source_root, original_files):
    if original_files and source_root is None:
        raise common.OperatorError(
            "备份包含独立的原始资料目录，恢复时请指定 --source-root 或设置 LORE_LIBRARY_SOURCE_ROOT"
        )
    if not original_files:
        return []
    info = source_root.lstat() if os.path.lexists(source_root) else None
    if info is None or stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise common.OperatorError(f"原始资料目录不存在或不是普通目录：{source_root}")
    common.require_writable(source_root, "原始资料目录")
    pending = []
    for relative, source in original_files.items():
        target = source_root / relative
        if os.path.lexists(target):
            if target.is_symlink() or not target.is_file() or not filecmp.cmp(source, target, shallow=False):
                raise common.OperatorError(f"原始资料已存在且内容不同：{target}")
            continue
        pending.append((target, source))
    return pending


def write_file(target, content=None, source=None):
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{os.getpid()}.part")
    try:
        if source is not None:
            shutil.copy2(source, temporary)
        else:
            temporary.write_bytes(content)
        os.replace(temporary, target)
    except OSError as error:
        temporary.unlink(missing_ok=True)
        raise common.OperatorError(f"写文件失败：{target}（{error}）") from None


def restore(args, env):
    archive = common.absolute_path(args.archive, "--from")
    if not archive.is_file():
        raise common.OperatorError(f"备份文件不存在：{archive}")
    target_root, runtime_dir, source_root = resolve_paths(env, args, root_exists=False)
    temporary = tempfile.mkdtemp(prefix="lore-restore-")
    try:
        try:
            with tarfile.open(archive, "r:gz") as tar:
                members = validated_members(tar)
                manifest = read_manifest(tar, members)
                library_manifest = manifest["library"]
                name = library_manifest["name"]
                identity = library_manifest["id"]
                for member_name in members:
                    if member_name == "originals" or member_name.startswith("originals/"):
                        if not manifest["originals"]:
                            raise common.OperatorError("备份没有标记原始资料目录，却包含 originals/")
                for member_name in members:
                    if member_name.startswith("originals/") and member_name != "originals":
                        if (
                            not member_name.startswith(f"originals/{identity}/")
                            and member_name != f"originals/{identity}"
                        ):
                            raise common.OperatorError(f"备份里的原始资料路径不属于这个库：{member_name}")
                tar.extractall(temporary, filter="data")
        except (OSError, tarfile.TarError) as error:
            raise common.OperatorError(f"读备份失败：{archive}（{error}）") from None
        extracted = Path(temporary)
        library_source = extracted / "library"
        check_extracted_library(library_source, name, identity)

        runs = {}
        runs_dir = extracted / "runs"
        if runs_dir.is_dir():
            for path in sorted(runs_dir.iterdir()):
                if not path.is_file() or path.is_symlink():
                    raise common.OperatorError(f"备份里的处理记录不是普通文件：{path.name}")
                try:
                    record = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError, ValueError):
                    raise common.OperatorError(f"备份里的处理记录不是合法 JSON：{path.name}") from None
                if not isinstance(record, dict) or record.get("library_id") != identity:
                    raise common.OperatorError(f"备份里的处理记录不属于库 {name}：{path.name}")
                runs[path.name] = path.read_bytes()

        original_files = {}
        originals_root = extracted / "originals"
        if originals_root.is_dir():
            children = list(originals_root.iterdir())
            if children != [originals_root / identity] or not (originals_root / identity).is_dir():
                raise common.OperatorError("备份里的原始资料目录不是只包含这个库")
            base = originals_root / identity
            for current, directories, files in os.walk(base):
                for item in [*directories, *files]:
                    full = Path(current) / item
                    if full.is_symlink():
                        raise common.OperatorError(f"备份里的原始资料有符号链接：{full.relative_to(base)}")
                for item in files:
                    full = Path(current) / item
                    if not full.is_file():
                        raise common.OperatorError(f"备份里的原始资料不是普通文件：{full.relative_to(base)}")
                    original_files[f"{identity}/{full.relative_to(base).as_posix()}"] = full

        target_root = common.prepare_library_root(target_root)
        common.check_lock_free(runtime_dir, target_root)
        registry_has = check_target_root(target_root, name, identity)
        target_library = target_root / common.TOPICS / name
        if os.path.lexists(target_library):
            raise common.OperatorError(f"目标库目录已存在，拒绝覆盖：{target_library}")
        pending_runs = check_runtime(runtime_dir, runs)
        pending_originals = check_originals(source_root, original_files)

        if pending_runs:
            runtime_dir = common.prepare_runtime_dir(runtime_dir)
            (runtime_dir / "runs").mkdir(exist_ok=True)
            for target, content in pending_runs:
                write_file(target, content=content)
        for target, source in pending_originals:
            write_file(target, source=source)

        topics = target_root / common.TOPICS
        created_topics = not topics.exists()
        try:
            hub = LibraryHub.open(target_root)
        except LibraryError as error:
            raise common.OperatorError(f"打开目标库根失败：{error}") from None
        try:
            if created_topics:
                topics.mkdir()
            shutil.copytree(library_source, target_library)
            try:
                if registry_has:
                    library = hub.open_library(identity)
                else:
                    library = hub.adopt(name=name)
                try:
                    restored_id = library.config().get("wiki_id")
                finally:
                    library.close()
            except LibraryError as error:
                raise common.OperatorError(f"把库登记回库根失败：{error}") from None
            if restored_id != identity:
                raise common.OperatorError(f"恢复后库的编号 {restored_id} 不是 {identity}")
        except common.OperatorError:
            shutil.rmtree(target_library, ignore_errors=True)
            if created_topics and topics.is_dir() and not any(topics.iterdir()):
                topics.rmdir()
            raise
        finally:
            hub.close()
        print(f"已恢复库 {name}（{identity}）到 {target_root}")
        print(f"  库目录：{target_library}（{'已登记' if registry_has else '已登记为这个库'}）")
        kept = len(runs) - len(pending_runs)
        print(f"  处理记录：{len(pending_runs)} 条写入 {runtime_dir / 'runs'}（{kept} 条本来就在）")
        print(
            f"  原始资料：{len(pending_originals)} 个写入 {source_root / identity if source_root else '无'}"
        )
        return 0
    finally:
        shutil.rmtree(temporary, ignore_errors=True)


def build_parser():
    parser = argparse.ArgumentParser(description="打包和恢复一个 LoreLibrary 库（服务停止时运行）")
    commands = parser.add_subparsers(dest="command", required=True)
    save = commands.add_parser("backup", help="把一个库打包到指定文件")
    save.add_argument("--library", required=True, help="库名（必须显式指定一个已登记的库）")
    save.add_argument("--to", required=True, help="备份文件路径（.tar.gz；不能已存在）")
    restore_parser = commands.add_parser("restore", help="从备份文件恢复库")
    restore_parser.add_argument("--from", dest="archive", required=True, help="备份文件路径")
    for item in (save, restore_parser):
        item.add_argument("--root", help="库根目录；默认读 LORE_LIBRARY_ROOT")
        item.add_argument("--runtime-dir", help="运行目录；默认读 LORE_LIBRARY_RUNTIME_DIR")
        item.add_argument("--source-root", help="独立的原始资料目录；默认读 LORE_LIBRARY_SOURCE_ROOT")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    env = os.environ
    try:
        if args.command == "backup":
            return backup(args, env)
        return restore(args, env)
    except common.OperatorError as error:
        print(f"错误：{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

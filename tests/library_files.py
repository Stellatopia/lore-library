"""Helpers of the tests of a library laid out the way llm-wiki lays out a wiki (LL-L2c-1).

They stand beside ``library_tools``, which is shared with the Git tests and is not changed: a file
stored through ``apply``, what HEAD holds, the objects of the repository.
"""

import json
import os
import subprocess
from datetime import date

from library_tools import git

from lore_library import library_disk
from lore_library.library_disk import MANIFEST, STATE, raw_file

DAY = date(2026, 12, 20)  # the day every date of the tests names


def fixed_today():
    """What ``library_disk.today`` is replaced with: always the same day."""
    return DAY


def names(directory):
    return sorted(path.name for path in directory.iterdir())


def held(library, kind="articles"):
    """The names of the raw files a type directory holds already."""
    return [path.name for path in (library.path / "raw" / kind).iterdir()]


def stored(library, filename, data, **options):
    """Store one upload through ``apply``; return the path of its raw file."""
    kind = options.get("kind") or library_disk.UPLOAD_TYPES[filename.rsplit(".", 1)[1].lower()]
    path, content = raw_file(
        filename, data, ingested=library_disk.today(), taken=held(library, kind), **options
    )
    library.apply({path: content}, "ingest", f"{path} ({data.count(chr(10).encode())} lines)")
    return path


def hand(library, path, data):
    """What Kover or another agent does: write a file of the library without the library."""
    (library.path / path).write_bytes(data)


def tracked(library):
    """What HEAD holds: path below the library and its bytes."""
    listing = git("ls-tree", "-r", "--name-only", "HEAD", cwd=library.path).splitlines()
    return {path: git("show", f"HEAD:{path}", cwd=library.path).encode() for path in listing}


def changed_in(library):
    """The paths the newest commit changed."""
    return git("show", "--name-only", "--format=", "HEAD", cwd=library.path).splitlines()


def loose(library):
    """Names of the loose objects of the repository."""
    objects = library.path / ".git" / "objects"
    return sorted(
        shard.name + name for shard in objects.iterdir() if len(shard.name) == 2 for name in os.listdir(shard)
    )


def objects(library):
    """The name of every object of the repository, loose or in a pack."""
    listing = subprocess.run(
        ["git", "-C", str(library.path), "cat-file", "--batch-all-objects", "--batch-check=%(objectname)"],
        capture_output=True,
        check=True,
    ).stdout
    return sorted(listing.split())


def manifest_of(library):
    """The manifest of the write that is under way, or None."""
    path = library.path / STATE / MANIFEST
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

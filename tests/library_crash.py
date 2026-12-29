"""One write of a library, in a process that ends hard at a given point (LL-L2c-1).

    library_crash.py <library> <apply|sync> <point> [<spec>]

The process opens the library and starts a write: ``apply`` with the changes that ``spec`` names
(a JSON object: a path below the library to base64, or to null for a deletion), or ``sync`` over
changes the test made by hand. At ``point`` it exits with status 93, between two steps of the
write, by replacing methods of the library instance. No ``finally`` runs and nothing is cleaned
up: that is what a ``kill -9`` leaves behind.

Points of ``apply``:

    record      everything of the second step is written but the manifest
    manifest    the manifest is written, nothing is staged
    swap        the first change is swapped in, the rest is not
    added       ``git add`` is done, the commit was not asked for
    object      the commit object is written, HEAD is not moved
    committed   the commit is made, .lore/ is not cleaned up
    cleanup     .lore/ is cleaned up but for the manifest

Points of ``sync``:

    refresh     the first raw file is renewed, the rest is not done
    added       ``git add`` is done, the commit was not asked for
    committed   the commit is made, .lore/ is not cleaned up
"""

import base64
import json
import os
import sys
from datetime import UTC, date, datetime

from lore_library import library_disk
from lore_library.library_disk import MANIFEST, DiskLibrary

HARD_EXIT = 93
path, write, point = sys.argv[1:4]
library = DiskLibrary.open(path, clock=lambda: datetime(2026, 12, 19, 9, tzinfo=UTC))
library_disk.today = lambda: date(2026, 12, 20)


def stop(*_):
    """Exit on the spot, whatever method of the library this stands in for."""
    os._exit(HARD_EXIT)


swapped = library._swap


def swap_the_first(changes):
    for index, change in enumerate(changes.items()):
        swapped(dict([change]))
        if index == 0:
            stop()


def clean_but_the_manifest():
    state = library._state()
    library_disk._empty(state, keep=MANIFEST)
    os.close(state)
    stop()


def write_object(arguments):
    """The commit object, and no update of HEAD."""
    message = arguments[arguments.index("--message") + 1]
    tree = library.git.run("write-tree").strip()
    library.git.run("commit-tree", tree, "-p", "HEAD", "-m", message)
    stop()


def on_commit(action):
    """Make the next ``git commit`` of the library run ``action`` first."""
    command = library.git.command

    def crashing(arguments, instant=None, check=True):
        if arguments[0] == "commit":
            action(arguments)
        return command(arguments, instant, check)

    library.git.command = crashing


def renew_the_first(raw):
    renewed(raw)
    stop()


renewed = library._renew_raw

if write == "apply":
    with open(sys.argv[4]) as spec:
        changes = {
            name: None if data is None else base64.b64decode(data) for name, data in json.load(spec).items()
        }
    between = {
        "record": ("_write_manifest", stop),
        "manifest": ("_stage", stop),
        "swap": ("_swap", swap_the_first),
        "committed": ("_clear", stop),
        "cleanup": ("_clear", clean_but_the_manifest),
    }
    if point in ("added", "object"):
        on_commit(stop if point == "added" else write_object)
    if point in between:
        setattr(library, *between[point])
    library.apply(changes, "compile", "the write of the crash test")
else:
    between = {"refresh": ("_renew_raw", renew_the_first), "committed": ("_clear", stop)}
    if point == "added":
        on_commit(stop)
    if point in between:
        setattr(library, *between[point])
    library.sync()
raise SystemExit(f"the {write} ended without reaching {point}")

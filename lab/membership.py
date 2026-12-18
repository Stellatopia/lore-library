"""Library membership scope and immutable source references."""

import json
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from hashlib import sha256
from uuid import NAMESPACE_URL, uuid5

# Fixed namespace + NUL-joined library, file name and content digest: an original is the bytes
# stored under that name in that library. Two originals with one file name are two sources, and
# the same bytes again are the same source. The revision number is not part of the identity: it is
# carried by each reference and checked there, so it can never stand in for validity.
_SOURCE_NS = uuid5(NAMESPACE_URL, "membership.py/Source")

DATE_FIELDS = ("published", "ingested", "valid_from", "valid_until")
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def day(value):
    """A ``YYYY-MM-DD`` day as a date. Anything else, including a day that does not exist, is refused.

    Shared by the dates of an original and by the day of a question put to one, so both are
    checked the same way.
    """
    if not isinstance(value, str) or not _DAY.fullmatch(value):
        raise ValueError("not a YYYY-MM-DD day")
    return date(int(value[0:4]), int(value[5:7]), int(value[8:10]))


_day = day  # the name the rest of this module uses


def _require_positive_int(value: object, name: str) -> None:
    """bool is a subclass of int, so it is rejected explicitly."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int, not {type(value).__name__}")
    if value < 1:
        raise ValueError(f"{name} must be >= 1, got {value}")


def _persist_list(path, names):
    """Replace the saved list atomically. A failure raises and leaves the file as it was."""
    temp = path.with_suffix(".partial")
    try:
        temp.write_text(json.dumps(sorted(names)))
        temp.replace(path)
    except BaseException:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass  # report the original failure; a leftover partial file is never read back
        raise


def _append_line(path, name):
    """Append one name on a line of its own and flush it.

    The removal is on disk before the list is rewritten. An older record may end without a line
    break; a line break is written first then, so the new name is never glued to what is there.
    """
    unfinished = path.exists() and path.stat().st_size and not path.read_bytes().endswith(b"\n")
    with path.open("a", encoding="utf-8") as record:
        if unfinished:
            record.write("\n")
        record.write(name + "\n")
        record.flush()
        os.fsync(record.fileno())


def _write_record(path, names):
    """Rewrite the record atomically in its one format, one name per line (none makes it empty)."""
    temp = path.with_name(path.name + ".partial")
    try:
        # Bytes, so that a line break is written as LF and never as the platform's own.
        temp.write_bytes("".join(name + "\n" for name in sorted(names)).encode("utf-8"))
        temp.replace(path)
    except BaseException:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass  # report the original failure; a leftover partial file is never read back
        raise


def _valid_name(name):
    return isinstance(name, str) and bool(name) and "\n" not in name


def _recorded_names(text):
    """The names a record revokes. What this writer produces is one plain name per line.

    An older writer cleared the record by writing a JSON list without a line break, and a name
    appended after that was glued to it (``[]B``, ``["A"]B``). Such a line is read in every way it
    can mean, and all of them are refused: the names of the list, the name glued after it, and the
    whole line as a plain name. The last one matters because a library may itself be named like a
    list (``["x"]``); reading that line as "only x is revoked" would let the library back in. A
    line that is not a list followed by something is only the plain name it is.
    """
    names = set()
    for line in text.split("\n"):
        if not line:
            continue
        names.add(line)  # the line as it was written: a plain name
        if not line.startswith("["):
            continue
        try:
            history, end = json.JSONDecoder().raw_decode(line, 0)  # where the list ends exactly
        except ValueError:
            continue  # not a list: only the plain name above
        if isinstance(history, list):
            names.update(item for item in history if _valid_name(item))
        if _valid_name(line[end:]):
            names.add(line[end:])  # a name glued right after the list
    return names


class Scope:
    """Library membership for one local writer.

    Approvals restrict visibility and mutations, never the full list persisted to disk.
    Membership starts empty and is saved in
    ``state`` when one is given. Two files are used:

    - ``state``: the saved list of names, replaced atomically.
    - a sibling ``.revoked`` record: one name per line, in every write.

    A removal is refused at once in this process. Its intent is appended and flushed first, and
    only then is the list replaced, so a failed or interrupted replacement of the list cannot bring
    the library back after a restart: opening the scope applies the record, then rewrites the list
    when storage answers. A removal is never dropped from the record before the list without it is
    on disk. A re-add is the other way round: the new list is saved first and the record is cleared
    afterwards, so a re-add that cannot be saved, or is interrupted before the record is cleared,
    leaves the library out after a restart. Only a list of names is read from the saved list; any
    other saved content admits no one. Content that cannot be parsed refuses to open.
    """

    def __init__(self, approved: Iterable[str], state=None) -> None:
        self._approved = frozenset(approved)
        self.state = state
        self._record = state.with_suffix(".revoked") if state else None
        if any(not isinstance(name, str) or not name or "\n" in name for name in self._approved):
            raise ValueError("invalid library name")
        saved = self._load()
        revoked = self._recorded()
        # A removal that is recorded but not yet written into the list.
        self._pending = frozenset(revoked & saved)
        self._members = saved - revoked
        # Removals of this process that could not be written anywhere. They are refused here and
        # asking for them again tries to persist them; after a restart without that they are lost.
        self._unsaved = set()
        if self._pending:
            self._rewrite()

    @property
    def pending_revocations(self) -> tuple[str, ...]:
        """Removals that are recorded and in force, whose list on disk is not rewritten yet."""
        return tuple(sorted(self._pending & self._approved))

    def _load(self) -> set[str]:
        if not (self.state and self.state.exists()):
            return set()
        saved = json.loads(self.state.read_text())
        if not isinstance(saved, list) or not all(isinstance(s, str) and s and "\n" not in s for s in saved):
            return set()  # not a list of names: nothing in it can be relied on, so no one is admitted
        return set(saved)

    def _recorded(self) -> set[str]:
        if not (self._record and self._record.exists()):
            return set()
        # The raw bytes as strict UTF-8, cut on LF only. A library may be named with a CR in
        # its name (the saved list is JSON and keeps it as \\r). Reading the record as text would
        # translate that CR into a line break, and a revoked "A<CR>2" would come back as "A" and
        # "2": the first denied instead, and the second admitted again after a restart.
        return _recorded_names(self._record.read_bytes().decode("utf-8"))

    def _rewrite(self):
        """Write the list without the recorded removals, then drop the record. Best effort."""
        try:
            _persist_list(self.state, self._members)
        except OSError:
            return  # the record stays in force; the next opening tries again
        try:
            _write_record(self._record, ())
        except OSError:
            pass  # the list already excludes the names; the record only repeats them
        self._pending = frozenset()

    def _refresh(self):
        """Under the single-writer contract, never persist or query a stale member list."""
        if self.state is None:
            return
        saved = self._load()
        revoked = self._recorded()
        self._pending = frozenset(revoked & saved)
        self._members = saved - revoked - self._unsaved

    def add(self, name: str) -> None:
        self._refresh()
        if name not in self._approved:
            raise PermissionError(f"library not approved: {name}")
        # The new state goes on disk first. A new member becomes queryable only afterwards, and
        # an earlier removal of this library is withdrawn from the record only once the list that
        # has it is saved: until then the removal stays in force.
        updated = self._members | {name}
        if self.state:
            _persist_list(self.state, updated)
        recorded = self._recorded()
        if self.state and name in recorded:
            try:
                _write_record(self._record, recorded - {name})
            except OSError as failure:
                self._pending = self._pending | {name}
                raise OSError(
                    f"membership list updated, but the recorded removal of {name} could not be "
                    "withdrawn; the library stays out after a restart until it is added again"
                ) from failure
        self._members = updated
        self._unsaved.discard(name)  # a removal that was never written has nothing to withdraw

    def remove(self, name: str) -> None:
        self._refresh()
        if name not in self._approved or name not in self._members:
            if name in self._unsaved:
                self._persist_removal(name)  # asked for again: try once more to put it on disk
            return  # already out: nothing to write and nothing to report
        self._members.discard(name)  # refused from now on, whatever the storage does
        if self.state is None:
            return  # nothing is persisted, so there is nothing to record
        self._persist_removal(name)

    def _persist_removal(self, name: str) -> None:
        """Put a removal that this process already refuses on disk: the intent first, the list after."""
        try:
            if self._record is None:
                raise OSError("no persisted state")
            _append_line(self._record, name)
            written = True
        except OSError:
            written = False
        if written:
            self._pending = self._pending | {name}  # on disk as an intent, waiting for the list
        try:
            _persist_list(self.state, self._members)
        except OSError as failure:
            if written:
                raise OSError(
                    f"membership list not updated; the removal of {name} is recorded and "
                    "applies after a restart"
                ) from failure
            self._unsaved.add(name)
            raise OSError(
                f"the removal of {name} could not be persisted; it holds only in this process. "
                "Ask for it again to retry once storage is back; after a restart without that "
                "the library is admitted again"
            ) from failure
        try:
            _write_record(self._record, self._recorded() - self._members - {name})
        except OSError:
            pass
        self._unsaved.discard(name)
        self._pending = frozenset()

    def allows(self, name: str) -> bool:
        self._refresh()
        return name in self._approved and name in self._members

    def snapshot(self) -> tuple[str, ...]:
        self._refresh()
        return tuple(sorted(self._members & self._approved))


@dataclass(frozen=True)
class Source:
    """One immutable original, with the dates that are known about it.

    The four dates are optional keywords and are ``None`` when unknown: ``published``, when it
    was published; ``ingested``, when it was taken in; ``valid_from`` and ``valid_until``, a
    validity stated for it, from its first day up to and not including its last. Each must be a
    real ``YYYY-MM-DD`` day, and both bounds together must be in order. They are facts beside the
    original: the identity of the original (``source_id``, ``content_sha256``) is its library, its
    file name and its bytes, and does not change with a date or with the technical version.
    The dates are read with ``dates()``; ``ref`` stays the reference it always was.
    """

    library: str
    filename: str
    version: int
    text: str
    published: str | None = field(default=None, kw_only=True)
    ingested: str | None = field(default=None, kw_only=True)
    valid_from: str | None = field(default=None, kw_only=True)
    valid_until: str | None = field(default=None, kw_only=True)

    def __post_init__(self) -> None:
        _require_positive_int(self.version, "version")
        if not all(isinstance(s, str) and s and "\0" not in s for s in (self.library, self.filename)):
            raise ValueError("invalid identity")
        for name in DATE_FIELDS:
            if getattr(self, name) is not None:  # unknown stays unknown and is not checked
                _day(getattr(self, name))
        if (
            self.valid_from is not None
            and self.valid_until is not None
            and _day(self.valid_from) >= _day(self.valid_until)
        ):
            raise ValueError("valid_from must be before valid_until")

    def applies_on(self, day: str) -> bool:
        """Whether the original's stated validity covers a day: from ``valid_from`` up to, not
        including, ``valid_until``. A bound that is unknown constrains nothing. Publication and
        ingestion are not a validity. ``day`` must be a real ``YYYY-MM-DD`` day.
        """
        asked = _day(day)
        if self.valid_from is not None and asked < _day(self.valid_from):
            return False
        return not (self.valid_until is not None and asked >= _day(self.valid_until))

    def dates(self) -> dict:
        """The four dates of this original as a view of their own, unknown ones as ``None``.

        A reference (``ref``) is what the citation paths build and compare, field for field; it
        names where an original is and carries no date. The dates are kept apart from it, so a
        dated original and the same one without dates give the same reference.
        """
        return {name: getattr(self, name) for name in DATE_FIELDS}

    @property
    def source_id(self) -> str:
        return str(
            uuid5(
                _SOURCE_NS,
                f"{self.library}\0{self.filename}\0{sha256(self.text.encode('utf-8')).hexdigest()}",
            )
        )

    def dated_ref(self, line: int) -> dict:
        """An explicit metadata view. Bare citation identities remain date-independent."""
        return self.ref(line) | self.dates()

    def ref(self, line: int) -> dict:
        _require_positive_int(line, "line")
        if line > len(self.text.splitlines()):
            raise ValueError("line out of bounds")
        return {
            "library_id": self.library,
            "filename": self.filename,
            "version": self.version,
            "content_sha256": sha256(self.text.encode("utf-8")).hexdigest(),
            "start_line": line,
            "end_line": line,
            "source_id": self.source_id,
        }  # a reference names where the original is; the dates are a separate view, see dates()

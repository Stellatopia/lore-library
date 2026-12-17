"""Library membership scope and immutable source references."""

import json
from collections.abc import Iterable
from dataclasses import dataclass
from hashlib import sha256
from uuid import NAMESPACE_URL, uuid5

# Fixed namespace + NUL-joined name keeps source_id stable and unambiguous.
_SOURCE_NS = uuid5(NAMESPACE_URL, "membership.py/Source")


def _require_positive_int(value: object, name: str) -> None:
    """bool is a subclass of int, so it is rejected explicitly."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int, not {type(value).__name__}")
    if value < 1:
        raise ValueError(f"{name} must be >= 1, got {value}")


class Scope:
    """Approved library names are fixed at creation; membership starts empty."""

    def __init__(self, approved: Iterable[str], state=None) -> None:
        self._approved = frozenset(approved)
        self.state = state
        saved = json.loads(state.read_text()) if state and state.exists() else []
        self._active = set(saved).intersection(self._approved)

    def _persist(self, names):
        """Replace the saved list atomically. A failure raises and leaves the file as it was."""
        if self.state:
            temp = self.state.with_suffix(".partial")
            try:
                temp.write_text(json.dumps(sorted(names)))
                temp.replace(self.state)
            except BaseException:
                # The partial file is not a saved list; never leave it to be mistaken for one.
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass  # report the original failure; a leftover partial file is never read back
                raise

    def add(self, name: str) -> None:
        if name not in self._approved:
            raise PermissionError(f"library not approved: {name}")
        # A new member becomes queryable only after the saved list contains it, so a
        # failed write cannot widen this process or a reopened one.
        updated = self._active | {name}
        self._persist(updated)
        self._active = updated

    def remove(self, name: str) -> None:
        # Removal takes effect in this process first; a failed save raises but never re-adds.
        self._active.discard(name)
        self._persist(self._active)

    def allows(self, name: str) -> bool:
        return name in self._active

    def snapshot(self) -> tuple[str, ...]:
        return tuple(sorted(self._active))


@dataclass(frozen=True)
class Source:
    library: str
    filename: str
    version: int
    text: str

    def __post_init__(self) -> None:
        _require_positive_int(self.version, "version")
        if not all(isinstance(s, str) and s and "\0" not in s for s in (self.library, self.filename)):
            raise ValueError("invalid identity")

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
            "source_id": str(uuid5(_SOURCE_NS, f"{self.library}\0{self.filename}")),
        }

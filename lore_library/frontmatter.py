"""Front matter of the files of a library (LL-L4c): the block between two lines that hold ``---``.

Pure computation on text: no files are read or written here. Raw files, article files and
``config.md`` all use it.

The front matter starts with ``---`` on the first line and ends with the next line that holds
``---`` alone. The empty line that follows that line, when there is one, separates the front matter
from the body: it is not part of the body, whose first line is the first line that has content.

``load`` reads with PyYAML's ``BaseLoader``, so every scalar comes back as a string: a date, an
integer, ``true``. A value is a string or a list of strings, nothing else, with one exception:
below ``lore_relations`` a list may hold relations, each a dict whose values are strings.

``dump`` does not let PyYAML write. It writes one line per field itself, every string in double
quotes and every list on one line, because llm-wiki reads the front matter line by line without
undoing escapes: it does not restore the ``\\uXXXX`` PyYAML writes for Chinese, it reads a list
written over several lines as empty, and of a long sentence folded over several lines it reads the
first line only. It strips a pair of surrounding quotes, so a value written in quotes reads the
same as one written without. Only ``lore_relations`` is written over several lines, one line per
field of each relation.
"""

from collections.abc import Mapping

import yaml

MAX_FRONTMATTER_BYTES = 64 * 1024
DELIMITER = "---"
RELATIONS = "lore_relations"

Relation = dict[str, str]  # only below lore_relations

Value = str | list[str] | int | list[Relation]  # the value of one field


class FrontmatterError(ValueError):
    """The front matter cannot be read, or a value to write is not a string, a list of strings or
    an integer. Only below ``lore_relations`` may a list hold dicts, and only of strings."""


def split(text: str) -> tuple[str, str]:
    """The front matter and the body of a file.

    The front matter starts with ``---`` on the first line and ends with the next line that holds
    ``---`` alone. The empty line that follows that line, when there is one, is left out: it
    separates the two. A file without that has no front matter: the first item is empty and the
    whole file is the body.
    """
    lines = text.split("\n")
    end = _closing(lines)
    if end < 0:
        return "", text
    rest = lines[end + 1 :]
    if rest[:1] == [""]:
        rest = rest[1:]
    return "\n".join(lines[1:end]), "\n".join(rest)


def load(frontmatter: str) -> dict[str, Value]:
    """The fields of a front matter, in the order they are written. No front matter gives an empty
    dict.

    Raises ``FrontmatterError`` when the front matter is larger than ``MAX_FRONTMATTER_BYTES``,
    cannot be read as YAML, is not a mapping, or holds a value that is not a string or a list of
    strings: a dict is allowed only as an item of ``lore_relations``, and its values must be
    strings. A key written twice keeps its last value, as with PyYAML.
    """
    if frontmatter == "":
        return {}
    if len(frontmatter.encode("utf-8")) > MAX_FRONTMATTER_BYTES:
        raise FrontmatterError(f"the front matter is larger than {MAX_FRONTMATTER_BYTES} bytes")
    try:
        fields = yaml.load(frontmatter, Loader=yaml.BaseLoader)
    except yaml.YAMLError as exc:
        raise FrontmatterError("the front matter cannot be read as YAML") from exc
    if not isinstance(fields, dict):
        raise FrontmatterError("the front matter is not a mapping")
    for key, value in fields.items():
        if not isinstance(key, str):
            raise FrontmatterError("a key of the front matter is not a string")
        if not _is_allowed(key, value):
            raise FrontmatterError(f"{key}: the value is not a string or a list of strings")
    return fields


def dump(fields: Mapping[str, Value]) -> str:
    """The front matter of ``fields``, one line per field in the order given.

    A string is written in double quotes, after a line break became a space, a double quote became
    ``”`` and a backslash became ``/``. A list of strings is written on one line. An integer is
    written without quotes. Any other value raises ``FrontmatterError``.

    ``lore_relations`` is the one field written over several lines: a line that names it, then one
    line per field of each relation, the first of a relation starting with ``- ``.

    The result has no ``---`` lines and no line break at the end.
    """
    lines = []
    for key, value in fields.items():
        lines += _lines(key, value)
    return "\n".join(lines)


def replace(text: str, fields: Mapping[str, Value | None]) -> str:
    """``text`` with ``fields`` merged into its front matter.

    A field of ``fields`` that the front matter already has is written the way ``dump`` writes it,
    where its last entry stands; the lines of the other fields are not touched, so one written by
    hand keeps the way it is written. A field the front matter does not have is added at the end.
    The value ``None`` takes the field away, every entry of it; a field to take away that is not
    there changes nothing. A file without front matter gets one, followed by an empty line.

    The body is given back as it was, and the empty line after the front matter stays or stays
    away as it was.
    """
    changes = {key: None if value is None else _lines(key, value) for key, value in fields.items()}
    lines = text.split("\n")
    end = _closing(lines)
    added = [line for written in changes.values() if written for line in written]
    if end < 0:
        return text if not added else "\n".join([DELIMITER, *added, DELIMITER, "", *lines])
    head, rest = lines[1:end], lines[end + 1 :]
    separator = "\n" if rest[:1] == [""] else ""
    if separator:
        rest = rest[1:]
    load("\n".join(head))  # a front matter that cannot be read is not changed
    spans = _spans(head)
    edits = []
    for key, written in changes.items():
        places = spans.get(key, [])
        if written is None:
            edits += [(first, last, []) for first, last in places]
        elif places:
            edits.append((*places[-1], written))
        else:
            head += written
    for first, last, written in sorted(edits, reverse=True):
        head[first:last] = written
    return "\n".join([DELIMITER, *head, DELIMITER]) + "\n" + separator + "\n".join(rest)


def _closing(lines: list[str]) -> int:
    """Where ``lines`` is the list of lines of a file: the index of the line that closes the front
    matter, or -1 when the file has none."""
    if not lines or lines[0] != DELIMITER:
        return -1
    for number, line in enumerate(lines[1:], start=1):
        if line == DELIMITER:
            return number
    return -1


def _spans(head: list[str]) -> dict[str, list[tuple[int, int]]]:
    """For each field of the front matter ``head``, given as lines: where its entries are written,
    each as the first line and the line after the last. The lines between entries, empty or
    comments, belong to none."""
    if not head or head == [""]:
        return {}
    entries = yaml.compose("\n".join(head), Loader=yaml.BaseLoader).value
    spans: dict[str, list[tuple[int, int]]] = {}
    for index, (key, value) in enumerate(entries):
        first = key.start_mark.line
        if isinstance(value, yaml.ScalarNode) or value.flow_style:
            # A scalar, or a list or dict written inside brackets, ends where its last line ends.
            last = value.end_mark.line + 1
        elif index + 1 < len(entries):
            last = entries[index + 1][0].start_mark.line  # where the next field begins
        else:
            last = len(head)
        # The empty lines and comments that follow are no value of the field.
        while last > first + 1 and _is_left_over(head[last - 1]):
            last -= 1
        spans.setdefault(key.value, []).append((first, last))
    return spans


def _is_left_over(line: str) -> bool:
    """Whether ``line`` holds no field and no value: it is empty or a comment."""
    return not line.strip() or line.lstrip().startswith("#")


def _is_allowed(key: str, value) -> bool:
    """Whether ``load`` gives ``value`` back under ``key``: a string, a list of strings, or below
    ``lore_relations`` a list of relations."""
    if isinstance(value, str):
        return True
    if not isinstance(value, list):
        return False
    if all(isinstance(item, str) for item in value):
        return True
    # A list of relations is one thing: it is not mixed with strings.
    return key == RELATIONS and all(_is_relation(item) for item in value)


def _is_relation(value) -> bool:
    return isinstance(value, dict) and all(
        isinstance(name, str) and isinstance(text, str) for name, text in value.items()
    )


def _lines(key: str, value) -> list[str]:
    """The lines that write one field."""
    if key == RELATIONS and isinstance(value, list) and any(_is_relation(item) for item in value):
        return _relations(key, value)
    return [f"{key}: {_written(key, value)}"]


def _relations(key: str, relations: list) -> list[str]:
    """The lines that write ``lore_relations``: the field alone on its line, then the fields of
    each relation, in the order given, every value written as a string."""
    if not all(_is_relation(relation) and relation for relation in relations):
        raise FrontmatterError(f"{key}: an item of the list is not a relation of strings")
    lines = [f"{key}:"]
    for relation in relations:
        fields = [f"{name}: {_quoted(text)}" for name, text in relation.items()]
        lines += [f"  - {fields[0]}", *(f"    {field}" for field in fields[1:])]
    return lines


def _written(key: str, value) -> str:
    if isinstance(value, str):
        return _quoted(value)
    if type(value) is int:  # bool is an int too, and is not written
        return str(value)
    if isinstance(value, list):
        if not all(isinstance(item, str) for item in value):
            raise FrontmatterError(f"{key}: an item of the list is not a string")
        return f"[{', '.join(_quoted(item) for item in value)}]"
    raise FrontmatterError(f"{key}: the value is not a string, a list of strings or an integer")


def _quoted(text: str) -> str:
    for old, new in (("\n", " "), ('"', "”"), ("\\", "/")):
        text = text.replace(old, new)
    return f'"{text}"'

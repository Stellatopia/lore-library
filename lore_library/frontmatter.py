"""Front matter of the files of a library (LL-L4c): the block between two lines that hold ``---``.

Pure computation on text: no files are read or written here. Raw files, article files and
``config.md`` all use it.

``load`` reads with PyYAML's ``BaseLoader``, so every scalar comes back as a string: a date, an
integer, ``true``. A value is a string or a list of strings, nothing else.

``dump`` does not let PyYAML write. It writes one line per field itself, every string in double
quotes and every list on one line, because llm-wiki reads the front matter line by line without
undoing escapes: it does not restore the ``\\uXXXX`` PyYAML writes for Chinese, it reads a list
written over several lines as empty, and of a long sentence folded over several lines it reads the
first line only. It strips a pair of surrounding quotes, so a value written in quotes reads the
same as one written without.
"""

from collections.abc import Mapping

import yaml

MAX_FRONTMATTER_BYTES = 64 * 1024
DELIMITER = "---"


class FrontmatterError(ValueError):
    """The front matter cannot be read, or a value to write is not a string, a list of strings or
    an integer."""


def split(text: str) -> tuple[str, str]:
    """The front matter and the body of a file.

    The front matter starts with ``---`` on the first line and ends with the next line that holds
    ``---`` alone. A file without that has no front matter: the first item is empty and the whole
    file is the body.
    """
    lines = text.split("\n")
    if lines[0] != DELIMITER:
        return "", text
    for number, line in enumerate(lines[1:], start=1):
        if line == DELIMITER:
            return "\n".join(lines[1:number]), "\n".join(lines[number + 1 :])
    return "", text


def load(frontmatter: str) -> dict[str, str | list[str]]:
    """The fields of a front matter, in the order they are written.

    Raises ``FrontmatterError`` when the front matter is larger than ``MAX_FRONTMATTER_BYTES``,
    cannot be read as YAML, is not a mapping, or holds a value that is not a string or a list of
    strings. A key written twice keeps its last value, as with PyYAML.
    """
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
        if not _is_string_or_strings(value):
            raise FrontmatterError(f"{key}: the value is not a string or a list of strings")
    return fields


def dump(fields: Mapping[str, str | list[str] | int]) -> str:
    """The front matter of ``fields``, one line per field in the order given.

    A string is written in double quotes, after a line break became a space, a double quote became
    ``”`` and a backslash became ``/``. A list of strings is written on one line. An integer is
    written without quotes. Any other value raises ``FrontmatterError``.

    The result has no ``---`` lines and no line break at the end.
    """
    lines = []
    for key, value in fields.items():
        lines.append(f"{key}: {_written(key, value)}")
    return "\n".join(lines)


def replace(text: str, fields: Mapping[str, str | list[str] | int]) -> str:
    """``text`` with ``fields`` merged into its front matter.

    A field of ``fields`` that the front matter already has replaces it where it stands; the others
    are added at the end. The other fields keep their values and their order. A file without front
    matter gets one. Everything after the front matter is given back as it was.
    """
    head, body = split(text)
    kept = load(head) if head else {}
    return f"{DELIMITER}\n{dump({**kept, **fields})}\n{DELIMITER}\n{body}"


def _is_string_or_strings(value) -> bool:
    return isinstance(value, str) or (
        isinstance(value, list) and all(isinstance(item, str) for item in value)
    )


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

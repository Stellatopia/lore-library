"""The front matter of the Markdown files of a library: raw sources, articles and ``config.md``.

A file is ``---``, its front matter as YAML, ``---``, one empty line and its body::

    ---
    title: "考勤制度"
    ---

    # 考勤制度

The body is what follows the empty line, so its first line is line 1 of the file's own numbering.
A front matter larger than ``MAX_BYTES`` is refused when it is read and when it is written. A
mapping is read back as it was written, with its keys in the order they were written.
"""

import math

import yaml

MAX_BYTES = 64 * 1024
DELIMITER = "---"


class FrontmatterError(ValueError):
    """The file has no front matter this module can read or write."""


class _Dumper(yaml.SafeDumper):
    """Lists between brackets and long values on one line, as llm-wiki writes a front matter."""


_Dumper.add_representer(
    list, lambda dumper, value: dumper.represent_sequence("tag:yaml.org,2002:seq", value, flow_style=True)
)


def _refuse_large(header):
    if len(header.encode("utf-8")) > MAX_BYTES:
        raise FrontmatterError(f"the front matter is over {MAX_BYTES} bytes")


def parse(text):
    """The front matter of ``text`` and its body: a mapping and what follows the empty line.

    Refused: no front matter, one that is not closed, one that is not valid YAML and one that is
    not a mapping.
    """
    if not text.startswith(f"{DELIMITER}\n"):
        raise FrontmatterError("the file does not start with a front matter")
    lines = text.split("\n")
    try:
        end = lines.index(DELIMITER, 1)
    except ValueError:
        raise FrontmatterError("the front matter is not closed") from None
    _refuse_large("\n".join(lines[: end + 1]) + "\n")
    try:
        data = yaml.safe_load("\n".join(lines[1:end]))
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark is not None else ""
        raise FrontmatterError(f"the front matter is not valid YAML{where}") from None
    if not isinstance(data, dict):
        raise FrontmatterError("the front matter is not a mapping")
    body = "\n".join(lines[end + 1 :])
    return data, body[1:] if body.startswith("\n") else body


def render(data, body=""):
    """The file whose front matter is the mapping ``data`` and whose body is ``body``.

    ``body`` is appended as it is: the bytes of an uploaded source are never changed here.
    """
    if not isinstance(data, dict):
        raise FrontmatterError("the front matter is not a mapping")
    yaml_text = yaml.dump(data, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=math.inf)
    header = f"{DELIMITER}\n{yaml_text}{DELIMITER}\n"
    _refuse_large(header)
    return f"{header}\n{body}"

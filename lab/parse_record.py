"""Local parser provenance record for one trusted small synthetic input.

Pure transformation of decoded JSON data: no imports, no I/O, no mutation.
Any malformed input yields None instead of raising.
"""

_KEYS = frozenset(("kind", "tool", "version", "digest", "size", "warnings"))
_TOOLS = {"xlsx": "openpyxl", "docx": "python-docx", "pdf": "pypdf"}
_CODES = frozenset(("formula_literal", "blank_page", "unsupported_cell", "partial_document"))
_HEX = frozenset("0123456789abcdef")
_MAX_SIZE = 1048576


def _is_version(value):
    """True for 2..4 dot-separated groups of 1..6 ASCII digits."""
    if not isinstance(value, str):
        return False
    groups = value.split(".")
    return 2 <= len(groups) <= 4 and all(
        1 <= len(group) <= 6 and all("0" <= char <= "9" for char in group) for group in groups
    )


def _is_digest(value):
    """True for a 64 character lower-case ASCII hex digest."""
    return isinstance(value, str) and len(value) == 64 and all(char in _HEX for char in value)


def solve(x):
    """Build the provenance record, or None when x is malformed.

    x has exactly the keys kind, tool, version, digest, size and warnings:
      - kind and tool form one approved pair: xlsx/openpyxl,
        docx/python-docx or pdf/pypdf;
      - version is 2..4 dot-separated groups of 1..6 ASCII digits;
      - digest is 64 characters of lower-case ASCII hex;
      - size is a strict int in 1..1048576 (bool is invalid);
      - warnings is a list holding only the codes formula_literal,
        blank_page, unsupported_cell and partial_document.

    The result holds format (kind), parser (tool@version), sha256 (digest),
    byte_size (size), warnings (sorted unique codes) and external false.
    Unapproved warning text never reaches the record: any other warning,
    key, type or value makes the whole input malformed.
    """
    if not isinstance(x, dict) or x.keys() != _KEYS:
        return None
    kind, tool, version = x["kind"], x["tool"], x["version"]
    digest, size, warnings = x["digest"], x["size"], x["warnings"]
    if not isinstance(kind, str) or _TOOLS.get(kind) != tool:
        return None
    if not _is_version(version) or not _is_digest(digest):
        return None
    if type(size) is not int or not 1 <= size <= _MAX_SIZE:
        return None
    if not isinstance(warnings, list):
        return None
    if not all(isinstance(code, str) and code in _CODES for code in warnings):
        return None
    return {
        "format": kind,
        "parser": tool + "@" + version,
        "sha256": digest,
        "byte_size": size,
        "warnings": sorted(set(warnings)),
        "external": False,
    }

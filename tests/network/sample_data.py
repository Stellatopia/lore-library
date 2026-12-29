"""Synthetic two-library samples for issue #357 (LightRAG small-sample preparation).

No real material is used. Two independent libraries hold the same file names and distinct unique
words, and one byte-identical glossary so the same raw path and source id appear in both libraries.
The checked-in files below live under ``tests/network/samples/``; ``write_samples`` reproduces them
byte for byte in another directory, for an isolated real run once that run is authorized.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

LIBRARY_ORDER = ("a", "b")

LIBRARIES = {
    "a": {
        "directory": "library-a",
        "name": "synthetic-a",
        "title": "合成库甲",
        "description": "issue 357 合成样例：同名文件与唯一词",
        "unique_words": ("velunara7", "quenlow3"),
    },
    "b": {
        "directory": "library-b",
        "name": "synthetic-b",
        "title": "合成库乙",
        "description": "issue 357 合成样例：同名文件与唯一词",
        "unique_words": ("brimselk4", "orvath9"),
    },
}

GLOSSARY = "# 通用词表\n\n这份词表在两座合成库中逐字节相同，用来确认来源身份按库区分。\n"

SAMPLE_FILES = {
    "a": {
        "shared-notes.md": (
            "# 同名记录\n\nvelunara7 的合成盘点结果是 12 箱。\nquenlow3 的合成负责人是甲组。\n"
        ),
        "common-glossary.md": GLOSSARY,
    },
    "b": {
        "shared-notes.md": (
            "# 同名记录\n\nbrimselk4 的合成盘点结果是 19 桶。\norvath9 的合成负责人是乙组。\n"
        ),
        "common-glossary.md": GLOSSARY,
    },
}

SAMPLE_DIR = Path(__file__).resolve().with_name("samples")


def sample_path(library_key: str, filename: str) -> Path:
    """Where the checked-in sample ``filename`` of one library lives."""
    return SAMPLE_DIR / LIBRARIES[library_key]["directory"] / filename


def write_samples(destination: Path) -> dict[str, dict[str, Path]]:
    """Write all sample upload bodies below ``destination``; return what was written."""
    written: dict[str, dict[str, Path]] = {}
    for key in LIBRARY_ORDER:
        directory = destination / LIBRARIES[key]["directory"]
        directory.mkdir(parents=True, exist_ok=True)
        written[key] = {}
        for filename, text in SAMPLE_FILES[key].items():
            path = directory / filename
            path.write_text(text, encoding="utf-8")
            written[key][filename] = path
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the issue 357 synthetic sample files.")
    parser.add_argument("--out", required=True, type=Path, help="directory to write the sample files to")
    arguments = parser.parse_args(argv)
    written = write_samples(arguments.out)
    summary = {
        library_key: {name: str(path) for name, path in files.items()}
        for library_key, files in written.items()
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

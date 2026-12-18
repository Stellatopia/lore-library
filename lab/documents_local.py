"""Trusted synthetic documents only. The parser is not a hostile-file sandbox."""

import hashlib
import json
from pathlib import Path

from file_evidence import import_batch, verify_fragment


def extract(file):
    if file.is_symlink() or not file.is_file() or not 0 < file.stat().st_size <= 1048576:
        raise ValueError("expected a small regular file")
    raw = file.read_bytes()
    kind = file.suffix[1:].lower()
    if kind not in ("pdf", "xlsx", "docx", "txt", "md", "csv", "jsonl", "json", "html"):
        raise ValueError("unsupported format")
    digest = hashlib.sha256(raw).hexdigest()
    originals = {}
    receipt = import_batch([(kind, raw, digest)], originals)[0]
    if receipt.get("status") != "verified" or not receipt.get("fragments"):
        raise ValueError("unsupported or incomplete document")
    return raw, digest, receipt


def save(lib, lid, file):
    raw, digest, receipt = extract(file)
    dest = lib.opts.home / "documents" / lid
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = dest / digest
    directory.mkdir(mode=0o700, exist_ok=True)
    original = directory / "original"
    if not original.exists():
        with original.open("xb") as stream:
            stream.write(raw)
    if hashlib.sha256(original.read_bytes()).hexdigest() != digest:
        raise ValueError("local original changed")
    # Make a new derivative. Include original hash in the body to distinguish equal text.
    body = ["# Local document " + digest]
    for _locator, value in receipt["fragments"]:
        if not value.strip() or "\n" in value or "\r" in value or value.startswith("#"):
            raise ValueError("expected short single-line fragments without headings")
        body.append(value)
    generated = directory / ("doc-" + digest + ".md")
    generated.write_text("\n".join(body) + "\n")
    metadata = {k: v for k, v in receipt.items() if k != "fragments"}
    locations = [locator for locator, _ in receipt["fragments"]]
    record = dict(
        extraction=metadata,
        locations=locations,
        filename=file.name,
        derivative=hashlib.sha256(generated.read_bytes()).hexdigest(),
    )
    (directory / "locations.json").write_text(json.dumps(record))
    return lib.add(lid, generated, document=True) | {"original": file.name, "extraction": metadata}


def checked(lib, lid, hit):
    ref = hit.get("reference")
    if not ref or not ref.get("filename", "").startswith("doc-"):
        return hit
    digest = Path(ref["filename"]).stem[4:]
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValueError("invalid document reference")
    root = lib.opts.home / "documents" / lid / digest
    record = json.loads((root / "locations.json").read_text())
    meta = record["extraction"]
    index = ref["start_line"] - 2
    if (
        ref["library_id"] != lid
        or ref["content_sha256"] != record["derivative"]
        or ref["end_line"] != ref["start_line"]
        or not 0 <= index < len(record["locations"])
    ):
        raise ValueError("invalid document locator")
    loc = record["locations"][index]
    original = (root / "original").read_bytes()
    if (
        not verify_fragment({digest: original}, meta, loc, hit["text"])
        or lib.resolve(lid, ref) != hit["text"]
    ):
        raise ValueError("original verification failed")
    return hit | {"original": {"filename": record["filename"], "sha256": digest, "locator": loc}}

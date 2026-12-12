"""Candidate CP2 for LL-F44: validate a local dataset before any product operation."""

import hashlib
import json
from importlib import import_module
from pathlib import Path

import jsonschema
import pytest

DATASET_ID = "40000000-0000-4000-8000-000000000001"
MANIFEST_ID = "40000000-0000-4000-8000-000000000002"
ORACLE_ID = "40000000-0000-4000-8000-000000000003"
SCHEMA = Path(__file__).resolve().parents[1] / "specs/contracts/knowledge-evaluation.schema.json"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def save(path, value):
    data = json.dumps(value).encode("utf-8")
    path.write_bytes(data)
    return digest(data)


def write_bundle(root):
    documents = root / "input"
    documents.mkdir()
    first = b"# Instrument rule\r\nLimit: 12\r\nOwner: QA\r\n"
    other = b"# Separate rule\nLimit: 25\n"
    (documents / "a.md").write_bytes(first)
    (documents / "b.md").write_bytes(other)
    oracle = {
        "schema_version": 1,
        "artifact_type": "oracle",
        "artifact_id": ORACLE_ID,
        "dataset_id": DATASET_ID,
        "as_of": None,
        "rubric": "PRIVATE-ORACLE-SENTINEL: assess exact facts, not word overlap",
        "required_topics": [],
        "required_claims": [],
        "cases": [
            {
                "case_id": "limit",
                "expected_outcome": "answer",
                "required_claims": [
                    {
                        "unit_id": "limit-is-12",
                        "description": "Limit is 12, not 25",
                        "evidence": [{"document_key": "a", "start_line": 2, "end_line": 2}],
                    }
                ],
                "expected_lines": [{"document_key": "a", "start_line": 2, "end_line": 2}],
                "relevance": None,
            },
            {
                "case_id": "unknown",
                "expected_outcome": "abstain",
                "required_claims": [],
                "expected_lines": [],
                "relevance": None,
            },
        ],
    }
    oracle_sha = save(root / "oracle.json", oracle)
    manifest = {
        "schema_version": 1,
        "artifact_type": "dataset",
        "artifact_id": MANIFEST_ID,
        "dataset_id": DATASET_ID,
        "documents": [
            {"key": "a", "filename": "rule.md", "path": "input/a.md", "sha256": digest(first)},
            {"key": "b", "filename": "rule.md", "path": "input/b.md", "sha256": digest(other)},
        ],
        "cases": [
            {"case_id": "limit", "question": "What is the instrument limit?"},
            {"case_id": "unknown", "question": "What is the factory location?", "top_k": 3},
        ],
        "oracle": {"artifact_id": ORACLE_ID, "path": "oracle.json", "sha256": oracle_sha},
    }
    save(root / "dataset.json", manifest)
    return manifest, oracle


def load(root):
    return import_module("lore_library.evaluation.dataset").load_dataset(root)


def test_independent_dataset_and_oracle_conform_to_schema(tmp_path):
    manifest, oracle = write_bundle(tmp_path)
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    validator = jsonschema.Draft202012Validator(schema)
    validator.validate(manifest)
    validator.validate(oracle)
    assert "PRIVATE-ORACLE-SENTINEL" not in json.dumps(manifest)


def test_valid_dataset_reads_both_same_name_sources_without_mutating_bundle(tmp_path):
    expected = write_bundle(tmp_path)
    before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    assert load(tmp_path) == expected
    assert {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()} == before


@pytest.mark.parametrize("kind", ["duplicate-document", "duplicate-case", "wrong-digest", "blank-question"])
def test_reject_invalid_input_manifest_before_execution(tmp_path, kind):
    manifest, _ = write_bundle(tmp_path)
    if kind == "duplicate-document":
        manifest["documents"][1]["key"] = "a"
    elif kind == "duplicate-case":
        manifest["cases"][1]["case_id"] = "limit"
    elif kind == "wrong-digest":
        manifest["documents"][0]["sha256"] = "0" * 64
    else:
        manifest["cases"][0]["question"] = "   "
    save(tmp_path / "dataset.json", manifest)
    with pytest.raises((ValueError, OSError)):
        load(tmp_path)


@pytest.mark.parametrize("kind", ["foreign-dataset", "unknown-document", "bad-line", "missing-case"])
def test_reject_semantically_wrong_oracle_even_with_matching_digest(tmp_path, kind):
    manifest, oracle = write_bundle(tmp_path)
    if kind == "foreign-dataset":
        oracle["dataset_id"] = MANIFEST_ID
    elif kind == "unknown-document":
        oracle["cases"][0]["expected_lines"][0]["document_key"] = "missing"
    elif kind == "bad-line":
        oracle["cases"][0]["expected_lines"][0]["end_line"] = 4
    else:
        oracle["cases"].pop()
    manifest["oracle"]["sha256"] = save(tmp_path / "oracle.json", oracle)
    save(tmp_path / "dataset.json", manifest)
    with pytest.raises((ValueError, OSError)):
        load(tmp_path)


def test_reject_changed_oracle_and_escaped_source(tmp_path):
    manifest, oracle = write_bundle(tmp_path)
    oracle["rubric"] = "changed"
    save(tmp_path / "oracle.json", oracle)
    with pytest.raises((ValueError, OSError)):
        load(tmp_path)

    manifest["oracle"]["sha256"] = digest((tmp_path / "oracle.json").read_bytes())
    external = tmp_path / "outside.md"
    external.write_bytes(b"not an input")
    path = tmp_path / "input" / "link.md"
    path.symlink_to(external)
    manifest["documents"][0].update(path="input/link.md", sha256=digest(external.read_bytes()))
    save(tmp_path / "dataset.json", manifest)
    with pytest.raises((ValueError, OSError)):
        load(tmp_path)
    assert external.read_bytes() == b"not an input"
    assert path.is_symlink()


def test_direct_knowledge_dataset_need_not_have_questions(tmp_path):
    manifest, oracle = write_bundle(tmp_path)
    manifest["cases"] = []
    oracle["cases"] = []
    oracle["required_topics"] = [
        {"unit_id": "instrument", "description": "Instrument limits", "evidence": []}
    ]
    manifest["oracle"]["sha256"] = save(tmp_path / "oracle.json", oracle)
    save(tmp_path / "dataset.json", manifest)
    assert load(tmp_path) == (manifest, oracle)

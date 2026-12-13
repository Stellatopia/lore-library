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
    """Static manifest/oracle separation only; execution-time oracle isolation is a separate baseline."""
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


@pytest.mark.parametrize("artifact", ["dataset", "oracle"])
@pytest.mark.parametrize("invalid", ["duplicate-key", "nonfinite", "unsupported-version"])
def test_strict_artifact_json_decoding(tmp_path, artifact, invalid):
    manifest, oracle = write_bundle(tmp_path)
    value = manifest if artifact == "dataset" else oracle
    if invalid == "duplicate-key":
        raw = json.dumps(value).replace('"schema_version": 1', '"schema_version": 1, "schema_version": 1', 1)
    elif invalid == "nonfinite":
        raw = json.dumps(value).replace('"schema_version": 1', '"schema_version": NaN', 1)
    else:
        value["schema_version"] = 2
        raw = json.dumps(value)
    data = raw.encode("utf-8")
    (tmp_path / f"{artifact}.json").write_bytes(data)
    if artifact == "oracle":
        manifest["oracle"]["sha256"] = digest(data)
        save(tmp_path / "dataset.json", manifest)
    with pytest.raises((ValueError, OSError)):
        load(tmp_path)


def test_oracle_artifact_identity_must_match_even_with_valid_digest(tmp_path):
    manifest, oracle = write_bundle(tmp_path)
    oracle["artifact_id"] = "40000000-0000-4000-8000-000000000099"
    manifest["oracle"]["sha256"] = save(tmp_path / "oracle.json", oracle)
    save(tmp_path / "dataset.json", manifest)
    with pytest.raises((ValueError, OSError)):
        load(tmp_path)


@pytest.mark.parametrize("top_k", [True, 0, 21, "3", 2.5])
def test_invalid_typed_query_limit_rejected(tmp_path, top_k):
    manifest, _ = write_bundle(tmp_path)
    manifest["cases"][0]["top_k"] = top_k
    save(tmp_path / "dataset.json", manifest)
    with pytest.raises((ValueError, OSError)):
        load(tmp_path)


@pytest.mark.parametrize("kind", ["external-symlink", "parent", "absolute", "duplicate-path"])
def test_actual_bundle_root_confinement_and_aliases(tmp_path, kind):
    root = tmp_path / "bundle"
    root.mkdir()
    manifest, _ = write_bundle(root)
    external = tmp_path / "outside.md"
    external.write_bytes(b"PRIVATE-OUTSIDE\n")
    if kind == "external-symlink":
        (root / "input" / "link.md").symlink_to(external)
        path = "input/link.md"
    elif kind == "parent":
        path = "../outside.md"
    elif kind == "absolute":
        path = str(external)
    else:
        path = manifest["documents"][1]["path"]
    expected_sha = (
        manifest["documents"][1]["sha256"] if kind == "duplicate-path" else digest(external.read_bytes())
    )
    manifest["documents"][0].update(path=path, sha256=expected_sha)
    save(root / "dataset.json", manifest)
    with pytest.raises((ValueError, OSError)):
        load(root)
    assert external.read_bytes() == b"PRIVATE-OUTSIDE\n"


@pytest.mark.parametrize("kind", ["external-symlink", "parent", "absolute"])
def test_oracle_locator_must_remain_confined_to_bundle_root(tmp_path, kind):
    root = tmp_path / "bundle"
    root.mkdir()
    manifest, oracle = write_bundle(root)
    external = tmp_path / "outside-oracle.json"
    external_sha = save(external, oracle)
    if kind == "external-symlink":
        (root / "oracle-link.json").symlink_to(external)
        oracle_path = "oracle-link.json"
    elif kind == "parent":
        oracle_path = "../outside-oracle.json"
    else:
        oracle_path = str(external)
    manifest["oracle"].update(path=oracle_path, sha256=external_sha)
    save(root / "dataset.json", manifest)
    with pytest.raises((ValueError, OSError)):
        load(root)
    assert external.read_bytes()


@pytest.mark.parametrize("kind", ["inverted-range", "duplicate-claim-unit", "duplicate-relevance-unit"])
def test_reject_duplicate_oracle_units_and_inverted_range(tmp_path, kind):
    manifest, oracle = write_bundle(tmp_path)
    if kind == "inverted-range":
        oracle["cases"][0]["expected_lines"] = [{"document_key": "a", "start_line": 3, "end_line": 2}]
    elif kind == "duplicate-claim-unit":
        claim = oracle["cases"][0]["required_claims"][0]
        oracle["cases"][0]["required_claims"].append(dict(claim))
    else:
        oracle["cases"][0]["relevance"] = {
            "snapshot_sha256": "b" * 64,
            "complete_relevant_population": True,
            "judgments": [
                {"unit_id": "01-rules.md#L1-L2", "relevant": True},
                {"unit_id": "01-rules.md#L1-L2", "relevant": False},
            ],
        }
    manifest["oracle"]["sha256"] = save(tmp_path / "oracle.json", oracle)
    save(tmp_path / "dataset.json", manifest)
    with pytest.raises((ValueError, OSError)):
        load(tmp_path)


@pytest.mark.parametrize(
    ("target", "mutate"),
    [
        ("manifest", lambda m: m["documents"][0].pop("filename")),
        ("manifest", lambda m: m["documents"][0].update(extra="PRIVATE-EXTRA")),
        ("manifest", lambda m: m["documents"][0].update(filename="no-extension")),
        ("manifest", lambda m: m["documents"][0].update(filename="x" * 256)),
        ("manifest", lambda m: m["cases"][0].update(question="q" * 2001)),
        ("manifest", lambda m: m["cases"][0].update(question="   ")),
        ("manifest", lambda m: m["documents"][0].update(key="../escape")),
        ("manifest", lambda m: m.update(expected_outcome="answer")),
        ("oracle", lambda o: o.pop("rubric")),
        ("oracle", lambda o: o.update(rubric="   ")),
        ("oracle", lambda o: o.update(as_of={"private": "nested"})),
        ("oracle", lambda o: o["cases"][0].update(expected_outcome="maybe")),
        ("oracle", lambda o: o["cases"][0].pop("expected_outcome")),
        ("oracle", lambda o: o["cases"][0].update(extra_claim="PRIVATE-EXTRA")),
        ("oracle", lambda o: o["cases"][0]["required_claims"][0].pop("description")),
        ("oracle", lambda o: o["cases"][0].update(expected_lines="all")),
        ("oracle", lambda o: o.update(required_topics=None)),
        ("oracle", lambda o: o.pop("required_topics")),
        ("oracle", lambda o: o.update(extra_rubric="PRIVATE-EXTRA")),
        (
            "oracle",
            lambda o: o["cases"][0].update(
                relevance={
                    "snapshot_sha256": "b" * 64,
                    "complete_relevant_population": False,
                    "judgments": [{"unit_id": "01-rules.md#L1-L2", "relevant": "yes"}],
                }
            ),
        ),
        ("oracle", lambda o: o["cases"].append(dict(o["cases"][0]))),
        ("manifest", lambda m: m["cases"].append({"case_id": "extra", "question": "?"})),
    ],
)
def test_closed_schema_and_required_fields_are_enforced_locally(tmp_path, target, mutate):
    """EVAL-R02: the local validator enforces the approved closed schema, required fields and limits."""
    manifest, oracle = write_bundle(tmp_path)
    assert load(tmp_path) == (manifest, oracle)
    mutate(manifest if target == "manifest" else oracle)
    oracle_sha = save(tmp_path / "oracle.json", oracle)
    if target == "oracle":
        # A valid digest must not mask structural/semantic oracle rejection.
        manifest["oracle"]["sha256"] = oracle_sha
        assert digest((tmp_path / "oracle.json").read_bytes()) == manifest["oracle"]["sha256"]
        validator = jsonschema.Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8")))
        validator.validate(manifest)
    save(tmp_path / "dataset.json", manifest)
    with pytest.raises((ValueError, OSError)):
        load(tmp_path)


def test_null_expected_lines_and_optional_fields_remain_valid(tmp_path):
    """EVAL-R02: legitimate nulls are preserved, not iterated or rejected."""
    manifest, oracle = write_bundle(tmp_path)
    oracle["cases"][0]["expected_lines"] = None
    oracle["cases"][0]["relevance"] = {
        "snapshot_sha256": "b" * 64,
        "complete_relevant_population": False,
        "judgments": [{"unit_id": "01-rules.md#L1-L2", "relevant": True}],
    }
    manifest["cases"][1].pop("top_k")
    manifest["oracle"]["sha256"] = save(tmp_path / "oracle.json", oracle)
    save(tmp_path / "dataset.json", manifest)
    loaded_manifest, loaded_oracle = load(tmp_path)
    assert loaded_manifest == manifest and loaded_oracle == oracle
    assert loaded_oracle["cases"][0]["expected_lines"] is None


def test_crlf_and_bare_lf_documents_count_lines_like_the_product(tmp_path):
    """EVAL-R02: evidence ranges are validated against the product's LF-delimited line count."""
    manifest, oracle = write_bundle(tmp_path)
    # Document "a" has three CRLF-terminated lines: a range on line 3 is valid, line 4 is not.
    oracle["cases"][0]["expected_lines"] = [{"document_key": "a", "start_line": 3, "end_line": 3}]
    manifest["oracle"]["sha256"] = save(tmp_path / "oracle.json", oracle)
    save(tmp_path / "dataset.json", manifest)
    assert load(tmp_path)[1]["cases"][0]["expected_lines"][0]["end_line"] == 3

    oracle["cases"][0]["expected_lines"] = [{"document_key": "a", "start_line": 4, "end_line": 4}]
    manifest["oracle"]["sha256"] = save(tmp_path / "oracle.json", oracle)
    save(tmp_path / "dataset.json", manifest)
    with pytest.raises((ValueError, OSError)):
        load(tmp_path)


def test_bundle_artifacts_may_not_alias_each_other(tmp_path):
    """EVAL-R02: an oracle, document or manifest locator may not resolve to the same file."""
    manifest, _ = write_bundle(tmp_path)
    manifest["oracle"].update(path="input/a.md", sha256=manifest["documents"][0]["sha256"])
    save(tmp_path / "dataset.json", manifest)
    with pytest.raises(ValueError, match="alias"):
        load(tmp_path)

    second = tmp_path / "second"
    second.mkdir()
    manifest, _ = write_bundle(second)
    manifest["documents"][0].update(path="dataset.json")
    save(second / "dataset.json", manifest)
    with pytest.raises(ValueError, match="alias"):
        load(second)

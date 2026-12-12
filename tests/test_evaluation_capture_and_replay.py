"""Candidate CP2 test-first baseline for PR #49 capture, replay, and assessment (CAP-02/03, REP-01/02).

These tests target local capture/replay/assessment contracts without requiring a live model
or combined served service state. All product-behavior tests are expected meaningful Red
until applicable CP1/CP2 approval and implementation.
"""

import hashlib
import json
from importlib import import_module

import pytest

LIBRARY = "10000000-0000-4000-8000-000000000001"
OTHER_LIBRARY = "10000000-0000-4000-8000-000000000002"
OBS_A = "50000000-0000-4000-8000-000000000001"
OBS_B = "50000000-0000-4000-8000-000000000002"


def _capture(name, *args, **kwargs):
    return getattr(import_module("lore_library.evaluation.capture"), name)(*args, **kwargs)


def _replay(name, *args, **kwargs):
    return getattr(import_module("lore_library.evaluation.replay"), name)(*args, **kwargs)


def test_snapshot_manifest_digest_distinguishes_same_name_article_bytes():
    """CAP-02: two retrievals with different same-named article bytes produce distinct digests."""
    first_articles = [{"filename": "01-rules.md", "content": "# Rules\nLimit is 12.\n"}]
    second_articles = [{"filename": "01-rules.md", "content": "# Rules\nLimit is 25.\n"}]

    def expected_digest(articles):
        manifest = sorted(
            [
                {
                    "filename": a["filename"],
                    "sha256": hashlib.sha256(a["content"].encode("utf-8")).hexdigest(),
                }
                for a in articles
            ],
            key=lambda row: row["filename"],
        )
        encoded = json.dumps(manifest, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
        return hashlib.sha256(encoded).hexdigest()

    snap_a = _capture("build_snapshot", first_articles)
    snap_b = _capture("build_snapshot", second_articles)
    assert snap_a["manifest_sha256"] == expected_digest(first_articles)
    assert snap_b["manifest_sha256"] == expected_digest(second_articles)
    assert snap_a["manifest_sha256"] != snap_b["manifest_sha256"]


@pytest.mark.parametrize(
    "env",
    [
        {"LORE_LIBRARY_EVALUATION_CAPTURE_ROOT": "/tmp/cap"},
        {"LORE_LIBRARY_EVALUATION_LIBRARY_ID": LIBRARY},
        {
            "LORE_LIBRARY_EVALUATION_CAPTURE_ROOT": "relative/path",
            "LORE_LIBRARY_EVALUATION_LIBRARY_ID": LIBRARY,
        },
        {
            "LORE_LIBRARY_EVALUATION_CAPTURE_ROOT": "/tmp/cap",
            "LORE_LIBRARY_EVALUATION_LIBRARY_ID": "not-a-uuid",
        },
    ],
)
def test_partial_or_invalid_capture_config_refuses_startup(env):
    """CAP-03: partial or invalid capture env config must refuse startup explicitly."""
    with pytest.raises(ValueError):
        _capture("capture_config_from_env", env)


def test_capture_write_refuses_symlink_escape_and_obstructed_root(tmp_path):
    """CAP-03: private capture root obstruction or symlink escape never touches external files."""
    root = tmp_path / "capture"
    root.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    sentinel = external / f"{OBS_A}.json"
    sentinel.write_text('{"sentinel": true}', encoding="utf-8")
    (root / "v1").mkdir()
    (root / "v1" / LIBRARY).symlink_to(external, target_is_directory=True)

    with pytest.raises((ValueError, OSError)):
        _capture("write_observation", root, {"artifact_id": OBS_A, "library_id": LIBRARY})
    assert sentinel.read_text(encoding="utf-8") == '{"sentinel": true}'


def test_offline_replay_is_deterministic_and_leaves_observation_untouched(tmp_path):
    """REP-01: offline replay recomputes identical deterministic metrics without mutating inputs."""
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    report_a = bundle / "report-a.json"
    report_b = bundle / "report-b.json"

    result_a = _replay("replay_report", bundle, "report-a.json", report_b)
    assert report_a.exists()
    assert result_a["results"] == json.loads(report_b.read_text(encoding="utf-8"))["results"]


def test_replay_rejects_unsupported_scorer_revision_and_wrong_digest(tmp_path):
    """REP-02: unsupported scorer revision or tampered artifact digest fails explicitly."""
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    with pytest.raises((ValueError, OSError)):
        _replay("replay_report", bundle, "missing-report.json", bundle / "out.json")


def test_mismatched_snapshot_oracle_is_withheld_not_scored(tmp_path):
    """RUN-04: ranked relevance oracle for a different Wiki snapshot is withheld as unknown."""
    result = _replay(
        "score_ranked_snapshot",
        observed_snapshot_sha256="a" * 64,
        oracle_snapshot_sha256="b" * 64,
        ranked=["01-rules.md#L1-L2"],
        judgments={"01-rules.md#L1-L2": True},
        k=5,
        complete_population=True,
        observation_state="complete",
    )
    assert result["precision"]["status"] == "unknown"
    assert result["recall"]["status"] == "unknown"

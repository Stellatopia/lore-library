"""LL-F19/F20/F22 end-to-end with the real OpenCode runtime, the authorized LLM and QMD.

Opt-in: LORE_LIBRARY_TEST_LLM=1 and the explicit settings of ``REAL_SETTINGS`` in ``conftest``.
Nothing is launched unless ``prepare_real_runtime`` proves the offline preconditions. The run is
serial: the authorized provider serves one request at a time.
"""

import hashlib
import re
from uuid import UUID

import httpx
import pytest

from conftest import (
    REAL_SERVICE_ENV,
    Service,
    prepare_real_runtime,
    real_model_environment,
    real_model_runtime,
)

pytestmark = pytest.mark.llm
MEDIA = {"Content-Type": "application/octet-stream"}
CITE = re.compile(r"\[\[src:([0-9a-f-]{36})#L(\d+)(?:-L(\d+))?\]\]")
POLICY = (
    b"# POL-900 Travel Expenses\n\n- Owner: Ada Lovelace\n"
    b"- Limit: 500 EUR per trip\n- Claims within 10 days\n"
)
ROSTER = b"# ORG-900 Finance Roster\n\n- Finance Controller: Ada Lovelace\n- Expenses Clerk: Bob Stone\n"


@pytest.fixture(scope="module")
def pipeline(run_dsn, tmp_path_factory, content_cleanup, db, qmd_bin):
    real = real_model_runtime()
    root = tmp_path_factory.mktemp("llm-source-root")
    runtime = tmp_path_factory.mktemp("llm-runtime")
    service = Service(run_dsn, env_allowlist=REAL_SERVICE_ENV)
    service.env_overrides = real_model_environment(
        real,
        runtime=runtime,
        source_root=root,
        qmd=qmd_bin,
        api_url=service.base_url,
        opencode_bin=tmp_path_factory.mktemp("llm-opencode") / "opencode",
    )
    prepare_real_runtime(service.env_overrides, real, runtime)
    service.start()
    try:
        with httpx.Client(base_url=service.base_url, timeout=1800.0) as client:
            created = []
            yield client, created
            content_cleanup(created)
            db.execute("DELETE FROM library WHERE id = ANY(%s)", (created,))
    finally:
        service.stop()


def test_generate_index_search_resolve_ask_with_real_model(pipeline):
    client, created = pipeline
    library_id = client.post("/v1/libraries", json={"name": "llm-pipeline"}).json()["id"]
    created.append(UUID(library_id))
    url = f"/v1/libraries/{library_id}"
    sources = {}
    for name, content in (("POL-900.md", POLICY), ("ORG-900.md", ROSTER)):
        response = client.post(f"{url}/sources", params={"filename": name}, content=content, headers=MEDIA)
        assert response.status_code == 201, response.text
        sources[name.split(".")[0]] = response.json()
    report = client.post(f"{url}/wiki/generate")
    assert report.status_code == 200, report.text
    body = report.json()
    assert body["model"] and body["runs"] and body["runs"][0]["steps"] >= 1
    assert body["status"] == "complete" and body["published"] is True, body
    assert body["planned_count"] == body["completed_count"] == len(body["articles"]) >= 1
    assert all(a["unverified"] == 0 and a["degraded"] is False for a in body["articles"]), body["articles"]
    assert body["index"]["current"] is True and body["index"]["files_indexed"] == len(body["articles"])
    # Every citation of every stored article is UUID-based and resolves to original lines.
    for item in body["articles"]:
        text = client.get(f"{url}/wiki/{item['filename']}").text
        citations = CITE.findall(text)
        assert citations and "[[src:" not in CITE.sub("", text) and "UNVERIFIED" not in text, text
        for source_id, start, end in citations:
            resolved = client.post(
                f"{url}/sources/resolve",
                json={
                    "source_ref": {
                        "source_id": source_id,
                        "start_line": int(start),
                        "end_line": int(end or start),
                    }
                },
            ).json()
            assert resolved["status"] == "resolved" and resolved["content_hash_verified"] is True
    # The knowledge is retrieved, mapped to raw sources and resolves to original lines.
    found = client.post(f"{url}/search", json={"query": "travel expense limit", "top_k": 5})
    assert found.status_code == 200 and found.json()["hits"], found.text
    assert all(hit["mapping_status"] == "mapped" for hit in found.json()["hits"])
    for reference in [r for hit in found.json()["hits"] for r in hit["source_refs"]]:
        assert reference["library_id"] == library_id and reference["version"] == 1
        assert (
            reference["content_sha256"]
            == hashlib.sha256(POLICY if reference["filename"] == "POL-900.md" else ROSTER).hexdigest()
        )
        resolved = client.post(f"{url}/sources/resolve", json={"source_ref": reference}).json()
        assert resolved["status"] == "resolved" and resolved["text"]
    # A question is answered from retrieved wiki and lines the session actually read.
    answer = client.post(f"{url}/ask", json={"question": "What is the travel expense limit per trip?"})
    assert answer.status_code == 200, answer.text
    result = answer.json()
    assert result["grounding_status"] == "grounded" and result["run_ok"] is True, result
    assert "500" in result["answer"] and result["references"], result
    assert any(
        r["filename"] == "POL-900.md" and r["start_line"] <= 4 <= r["end_line"] for r in result["references"]
    ), result["references"]
    for reference in result["references"]:
        resolved = client.post(f"{url}/sources/resolve", json={"source_ref": reference}).json()
        assert resolved["status"] == "resolved" and resolved["start_line"] == reference["start_line"]

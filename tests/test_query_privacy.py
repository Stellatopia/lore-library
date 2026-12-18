import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from lore_library.knowledge.service import KnowledgeService


@pytest.mark.parametrize("ok,refs", [(True, True), (True, False), (False, False)])
def test_transient_query_never_in_report(tmp_path, ok, refs):
    marker = "TEMP_123_PRIVATE"
    service = KnowledgeService(None, SimpleNamespace(runtime_dir=tmp_path))
    for name in (
        "require_library",
        "require_model",
        "_answer_revision",
        "_query_context",
        "_query_prompt",
        "_prepare_model",
        "_release",
    ):
        setattr(service, name, Mock(return_value=None))
    service._admit = Mock(return_value=SimpleNamespace(library_id="demo"))
    service._run = Mock(
        return_value=dict(
            text=marker,
            ok=ok,
            finish_reason="stop",
            name="local",
            steps=1,
            tool_calls=0,
            usage=dict(input=1, output=1, reasoning=0),
            cache=dict(read=0, write=0),
            duration_s=1,
        )
    )
    service._split_refs = Mock(return_value=(marker, []))
    service._query_evidence = Mock(return_value=([{"id": marker}] if refs else [], []))
    result = service.personal_query("demo", marker)
    assert result["question"] == marker
    assert result["grounding_status"] == (
        "source_grounded" if refs else "insufficient_evidence" if ok else "failed"
    )
    files = list(tmp_path.rglob("*.json"))
    assert len(files) == 1
    assert marker not in files[0].read_text()
    assert json.loads(files[0].read_text())["grounding_status"] == result["grounding_status"]

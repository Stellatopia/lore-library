"""Model runtime boundary and capability availability (CP2 T06; RUN-01/02).

The scripted driver records a sanitized view of the environment and directory the product gives the
model process, and probes the runtime API with live, forged and expired tokens. A real OpenCode
run is opt-in and refused unless every offline precondition holds.
"""

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from pipeline import (
    KIND,
    POLICY,
    answer_step,
    article,
    article_step,
    ask,
    cite,
    generate,
    plan_step,
    prepared,
    read_step,
    ref,
    search,
    search_step,
    topic,
)

from conftest import ROOT, TEST_CREDENTIAL, UNRELATED_SECRET, assert_problem, real_model_runtime

pytestmark = pytest.mark.usefixtures("fresh")

SENSITIVE = ("TOKEN", "SECRET", "PASSWORD", "KEY", "DSN", "DATABASE_URL", "GH_", "AUTH")
MODEL_ONLY = {"LORE_RUNTIME_TOKEN", "LORE_LIBRARY_LLM_API_KEY"}
XDG = ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME")
NATIVE_FLAGS = {"OPENCODE_DISABLE_PROJECT_CONFIG": "1", "OPENCODE_DISABLE_MODELS_FETCH": "1"}
RUNTIME_ENDPOINTS = {
    "GET /inputs": ("GET", "/runtime/inputs", None),
    "POST /inputs/read": ("POST", "/runtime/inputs/read", {"start_line": 1, "end_line": 1}),
    "POST /plan": ("POST", "/runtime/plan", {"plan": {"topics": []}}),
    "POST /wiki": ("POST", "/runtime/wiki", {"filename": "01-x.md", "content": "x"}),
    "GET /wiki": ("GET", "/runtime/wiki/01-x.md", None),
    "POST /search": ("POST", "/runtime/search", {"query": "limit"}),
    "POST /resolve": (
        "POST",
        "/runtime/resolve",
        {"source_ref": {"source_id": "x", "start_line": 1, "end_line": 1}},
    ),
}
PLUGIN_TOOLS = {"list_inputs", "read_input", "write_wiki", "read_wiki", "write_plan", "search", "read_source"}


def assert_explicit_child_environment(observed, runtime, base_url, *, expected_model_key=None):
    """Only what the model run needs reaches the child: its own runtime directories and run token.

    ``observed`` is the sanitized record of the child (``child_env.observe``): key names, an
    allowlist of non-secret values and sentinels. ``expected_model_key`` is given for the scripted
    driver only; the real child's provider key is never compared with a recorded value.
    """
    keys, env, sentinels = observed["env_keys"], observed["env"], observed["sentinels"]
    assert UNRELATED_SECRET not in keys, keys
    for name, value in os.environ.items():  # no credential of the test or operator environment leaks
        if value and any(part in name.upper() for part in SENSITIVE) and name not in MODEL_ONLY:
            assert name not in keys, (name, keys)
    assert "PATH" in keys
    for name in XDG:
        assert env.get(name, "").startswith(str(runtime) + os.sep), (name, env.get(name))
    assert env.get("LORE_RUNTIME_API_URL") == base_url + "/runtime"
    assert env.get("LORE_RUNTIME_MODE") in ("generate", "ask")
    assert sentinels["has_run_token"] and sentinels["run_token_long_enough"]
    assert sentinels["has_model_key"]  # the key goes to the child only
    if expected_model_key is not None:
        assert sentinels["model_key_is_expected"]
    cwd = observed["cwd"]
    assert cwd.startswith(str(runtime) + os.sep) and not cwd.startswith(str(ROOT)), cwd
    assert not os.path.exists(os.path.join(cwd, "AGENTS.md"))
    assert {
        name: env.get(name) for name in NATIVE_FLAGS
    } == NATIVE_FLAGS  # fixed by the product, not inherited


def tokens(fake):
    """The live run tokens of the scripted driver, from its in-memory sink."""
    return set(fake.tokens())


def test_model_child_gets_an_explicit_environment_and_a_private_directory(rig, fake):
    library, (policy, _) = prepared(rig)
    fake.script("wiki-plan", plan_step(topic("rules", [policy])))
    fake.script("wiki-01-rules", article_step("01-rules.md", article("Rules", cite(policy, 4))))
    generate(rig, library["id"])
    fake.script(
        "ask",
        search_step("limit")
        + read_step(ref(policy, 4))
        + answer_step("The limit is 2,500 USD.", ref(policy, 4)),
    )
    answered = rig.c.post(rig.url(library["id"]) + "/ask", json={"question": "What is the limit?"})
    assert answered.status_code == 200, answered.text
    assert {record["env"].get("LORE_RUNTIME_MODE") for record in fake.observations()} == {"generate", "ask"}
    for record in fake.observations():
        assert_explicit_child_environment(record, rig.runtime, rig.base_url, expected_model_key=True)
    assert answered.json()["grounding_status"] == "grounded"


def call(rig, name, token=None):
    method, path, body = RUNTIME_ENDPOINTS[name]
    headers = {"authorization": "Bearer " + token} if token else {}
    return rig.c.request(method, path, json=body, headers=headers).status_code


def test_runtime_prefix_does_not_expose_public_api(rig):
    library, _ = prepared(rig)
    path = rig.url(library["id"])
    assert rig.c.get(path).status_code == 200
    assert rig.c.get("/runtime" + path).status_code == 404
    assert rig.c.post("/runtime" + path + "/archive", headers={"If-Match": '"1"'}).status_code == 404
    assert rig.c.get(path).json()["status"] == "active"


def test_runtime_api_admits_only_its_live_session_in_its_mode(rig, fake):
    library, (policy, _) = prepared(rig)
    for name in RUNTIME_ENDPOINTS:  # no active run: nothing is admitted
        assert call(rig, name) == 401 and call(rig, name, "forged") == 401
    generate_only = ["GET /inputs", "POST /inputs/read", "POST /plan", "POST /wiki", "GET /wiki"]
    ask_only = ["POST /search", "POST /resolve"]

    def probe(method, path, body):
        return {"probe": [method, path.removeprefix("/runtime"), body]}

    wrong_token = [
        {"forged": ["GET", "/inputs"]},
        {"untokenized": ["GET", "/inputs"]},
        {"raw": ["POST", "/wiki", "not json"]},
    ]
    fake.script(
        "wiki-plan",
        wrong_token + [probe(*RUNTIME_ENDPOINTS[n]) for n in ask_only] + plan_step(topic("rules", [policy])),
    )
    fake.script("wiki-01-rules", article_step("01-rules.md", article("Rules", cite(policy, 4))))
    fake.script(
        "ask",
        search_step("limit")
        + [probe(*RUNTIME_ENDPOINTS[n]) for n in generate_only]
        + read_step(ref(policy, 4))
        + answer_step("The limit is 2,500 USD.", ref(policy, 4)),
    )
    generate(rig, library["id"])
    ask(rig, library["id"], "What is the limit?")
    entries = fake.calls()
    probes = [entry for entry in entries if entry.get("probe")]
    assert len(probes) == 10, entries
    # In order: forged token, missing token, malformed body, then seven wrong-mode probes.
    assert [entry["status"] for entry in probes] == [401, 401, 422] + [403] * 7, probes
    legitimate = [(entry["path"], entry["status"]) for entry in entries if not entry.get("probe")]
    assert len(legitimate) >= 4 and all(status == 200 for _, status in legitimate), legitimate
    assert "traceback" not in json.dumps([entry["response"] for entry in fake.calls()])
    for name in RUNTIME_ENDPOINTS:  # every run is over: its expired token admits nothing
        for token in tokens(fake):
            assert call(rig, name, token) == 401


MATRIX = {
    # (model, qmd): what each operation answers before and after generation
    (False, False): {"index": 503, "search": 503, "generate": 503, "search_after": 503, "ask": 503},
    (False, True): {"index": 200, "search": 409, "generate": 503, "search_after": 409, "ask": 503},
    (True, False): {"index": 503, "search": 503, "generate": 200, "search_after": 503, "ask": 503},
    (True, True): {"index": 200, "search": 409, "generate": 200, "search_after": 200, "ask": 409},
}


@pytest.mark.parametrize("model, qmd", sorted(MATRIX))
def test_capability_availability_follows_independent_dependencies(rigs, qmd_bin, fake, model, qmd):
    rig = rigs(f"matrix-{int(model)}{int(qmd)}", model=model, qmd=qmd_bin if qmd else "")
    expected = MATRIX[(model, qmd)]
    library, sources = prepared(rig)
    policy = sources[0]
    url = rig.url(library["id"])
    # Storage-backed operations need the source root only; metadata and library management need nothing.
    assert [i["id"] for i in rig.c.get(url + "/sources").json()["items"]] == [s["id"] for s in sources]
    assert rig.c.get(url + f"/sources/{policy['id']}/content").content == POLICY
    assert rig.resolve(library["id"], source_id=policy["id"], start_line=4, end_line=4).json()["status"] == (
        "resolved"
    )
    assert rig.c.get(url + "/wiki").json() == {"items": []}
    assert_problem(rig.c.get(url + "/wiki/notes.md"), 422, KIND + "invalid-input")
    assert_problem(rig.c.get(url + "/wiki/01-missing.md"), 404, KIND + "wiki-not-found")
    for response, code, kind in (
        (rig.c.get(url + "/index"), expected["index"], "runtime-unavailable"),
        (rig.c.post(url + "/index"), expected["index"], "runtime-unavailable"),
        (search(rig, library["id"], "limit"), expected["search"], None),
        (rig.c.post(url + "/ask", json={"question": "limit?"}), expected["ask"], None),
    ):
        assert response.status_code == code, response.text
        if code == 503 and kind:
            assert response.json()["type"] == KIND + kind
        if code == 409:
            assert response.json()["type"] == KIND + "index-missing"
    if model:
        fake.script("wiki-plan", plan_step(topic("rules", [policy])))
        fake.script("wiki-01-rules", article_step("01-rules.md", article("Rules", cite(policy, 4))))
    response = rig.c.post(url + "/wiki/generate")
    assert response.status_code == expected["generate"], response.text
    if model:
        report = response.json()
        assert report["status"] == "complete" and report["published"] is True
        assert report.get("index_error") == (None if qmd else "runtime-unavailable")
        assert ("index" in report) is qmd
    else:
        assert response.json()["type"] == KIND + "runtime-unavailable"
    after = search(rig, library["id"], "limit")
    assert after.status_code == expected["search_after"], after.text
    if expected["search_after"] == 503:  # an absent dependency is never reported as a stale index
        assert after.json()["type"] == KIND + "runtime-unavailable"
    asked = rig.c.post(url + "/ask", json={"question": "What is the limit?"})
    if model and qmd:
        assert asked.status_code == 200
    else:
        assert asked.status_code == 503 and asked.json()["type"] == KIND + "runtime-unavailable"
    if not model:
        assert not rig.marker.exists()  # no model credentials were requested


def test_model_execution_is_serialized(rig, fake):
    first, (policy,) = prepared(rig, sources=(("POL-001.md", POLICY),))
    second = rig.library()
    rig.upload(second["id"], "POL-001.md", POLICY)
    fake.script("wiki-plan", [{"sleep": 3}] + plan_step(topic("rules", [policy])))
    fake.script("wiki-01-rules", article_step("01-rules.md", article("Rules", cite(policy, 4))))
    with ThreadPoolExecutor(max_workers=2) as pool:
        running = pool.submit(rig.c.post, rig.url(first["id"]) + "/wiki/generate")
        time.sleep(0.8)  # the first run holds the single model slot
        busy = pool.submit(rig.c.post, rig.url(second["id"]) + "/wiki/generate")
        assert_problem(busy.result(), 503, KIND + "runtime-busy")
        assert running.result().status_code == 200
    assert len(tokens(fake)) == 1  # one session covers the plan and the article run
    later = rig.c.post(rig.url(second["id"]) + "/wiki/generate")
    assert later.status_code == 200 and later.json()["status"] == "incomplete"  # no queued step left
    assert len(tokens(fake)) == 2  # the refused request opened no session; this one did


def test_secrets_and_tokens_stay_out_of_artifacts_and_sessions_close(rigs, fake, qmd_bin):
    rig = rigs("artifacts", qmd=qmd_bin)
    library, (policy, _) = prepared(rig)
    fake.script("wiki-plan", plan_step(topic("rules", [policy])))
    fake.script("wiki-01-rules", article_step("01-rules.md", article("Rules", cite(policy, 4))))
    assert generate(rig, library["id"])["published"] is True
    assert rig.c.get(rig.url(library["id"]) + "/index").json()["current"] is True
    fake.script("ask", [{"crash": 3}])  # actual ask execution fails; its session must still close
    answered = rig.c.post(rig.url(library["id"]) + "/ask", json={"question": "limit?"})
    assert answered.status_code == 200 and answered.json()["grounding_status"] == "failed"
    assert "ask" in fake.titles(), "The model failure path must actually execute"
    live = tokens(fake)
    assert live
    for name in RUNTIME_ENDPOINTS:
        for token in live:
            assert call(rig, name, token) == 401  # closed after success and failure alike
    rig.stop()
    artifacts = [path for path in rig.runtime.rglob("*") if path.is_file()]
    assert artifacts
    for path in artifacts:
        text = path.read_text(encoding="utf-8", errors="replace")
        assert TEST_CREDENTIAL not in text and not any(token in text for token in live), path
    observed = [path.read_text() for path in fake.obs.iterdir()]  # the driver's own records
    assert observed and not any(token in text for token in live for text in observed)
    assert not any(token in rig.service.log for token in live)  # never printed: no token in a failure
    assert TEST_CREDENTIAL not in rig.service.log


@pytest.mark.llm
def test_real_opencode_runs_isolated_with_only_the_plugin_tools(rigs, qmd_bin):
    """Opt-in: the pinned real OpenCode and the explicitly authorized model (LORE_LIBRARY_TEST_LLM=1).

    Nothing is launched unless ``prepare_real_runtime`` proves the offline preconditions.
    """
    rig = rigs("real-opencode", qmd=qmd_bin, real=real_model_runtime())
    library, (policy, roster) = prepared(rig)
    report = generate(rig, library["id"])
    assert report["status"] == "complete" and report["published"] is True, report
    tools = set()
    for path in (rig.runtime / "opencode" / "runs").glob("*.jsonl"):
        for line in path.read_text(encoding="utf-8").splitlines():
            event = json.loads(line)
            if event.get("type") == "tool_use":
                tools.add(event["part"]["tool"])
    assert tools and tools <= PLUGIN_TOOLS, tools  # no file, shell or other built-in tool is used
    records = [json.loads(path.read_text()) for path in rig.directory.glob("child.*.json")]
    assert records, "The wrapper observed no OpenCode process"
    for record in records:
        assert_explicit_child_environment(record, rig.runtime, rig.base_url)

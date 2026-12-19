#!/usr/bin/env python3
"""Evaluate retrieval and answering of one running LoreLibrary instance against fixed cases.

    python bench/run.py --selfcheck                  # corpus and cases only, no network
    python bench/run.py                              # LORE_BENCH_BASE_URL names the instance
    python bench/run.py --scripted DIR               # same, with the scripted model: no model call
    python bench/run.py --summarize results/X.json   # recompute the summary from the stored cases

The runner creates its own libraries, uploads ``corpus/``, runs ``cases.jsonl`` and writes
``results/<UTC timestamp>.json`` with ``results/<UTC timestamp>.summary.md``. It speaks HTTP only and
never imports the product package; the Python standard library is enough to run it.
"""

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

BENCH = Path(__file__).resolve().parent
CORPUS = BENCH / "corpus"
CASES = BENCH / "cases.jsonl"
RESULTS = BENCH / "results"
BASE_URL_VARIABLE = "LORE_BENCH_BASE_URL"
FORMATS = {".md": "md", ".csv": "csv", ".jsonl": "jsonl"}
MAX_UPLOAD_BYTES = 1_048_576  # SRC-03: the service rejects a larger body
QUERY_LIMIT = {"search": 500, "ask": 2000}  # request limits of the knowledge contract
LIBRARY_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
CASE_ID = re.compile(r"^[a-z0-9][a-z0-9-]*$")
CATEGORIES = ("direct", "version_trap", "refuse", "same_name", "after_revoke")
MINIMUM_CASES = {"direct": 10, "version_trap": 5, "refuse": 5, "same_name": 5, "after_revoke": 5}
MINIMUM_DOCUMENTS = 12
PHASES = ("before_revoke", "after_revoke")
CASE_FIELDS = {
    "id",
    "type",
    "category",
    "library",
    "query",
    "top_k",
    "expect",
    "other_version",
    "answer_contains",
    "phase",
    "revoke",
    "expect_before",
    "note",
}
HIT_FIELDS = {"file", "lines", "anchor"}
REF_FIELDS = ("rank", "file", "start_line", "end_line", "expected", "other_version")
OUTCOMES = (
    "hit",
    "wrong_source",
    "miss",
    "correct_refusal",
    "wrong_refusal",
    "error",
    "unsupported",
    "skipped",
)
EXPECTED_HIT = ("hit", "wrong_source", "miss")
EXPECTED_REFUSAL = ("correct_refusal", "wrong_refusal")
PROBLEM = "urn:lorelibrary:problem:"
MODEL_TIMEOUT = 3600  # the service bounds one model turn to 900 s; a generation has several
WITHDRAWAL_MISSING = (
    "the contract of this instance has no operation that withdraws or removes a source from a "
    "library: originals are immutable, a library is only archived as a whole and an archived "
    "library keeps its search"
)
RATE_NOTE = (
    "`Hit`, `Wrong source` and `Miss` are shares of the decided cases that expect a hit; `Refused` "
    "and `Refused wrongly` are shares of the decided cases that expect a refusal. Decided excludes "
    "`error`, `unsupported` and `skipped`. `Samples` counts the HTTP 200 answers whose latency "
    "gives the percentiles."
)


class BenchError(Exception):
    """The run cannot continue; the results written so far explain why."""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def shown(body):
    """A response body shortened for an error message."""
    return str(body)[:300]


# -- corpus and cases -------------------------------------------------------


def load_corpus():
    """{library: {corpus path: file}} of bench/corpus, and the problems met while reading it."""
    libraries, problems = {}, []
    if not CORPUS.is_dir():
        return libraries, [f"{CORPUS} is missing"]
    for directory in sorted(CORPUS.iterdir()):
        if not directory.is_dir():
            continue  # notes such as corpus/README.md are not material
        files = {}
        for path in sorted(directory.iterdir()):
            if path.suffix.lower() not in FORMATS or not path.is_file():
                continue
            record = {
                "path": path.relative_to(CORPUS).as_posix(),
                "name": path.name,
                "library": directory.name,
                "format": FORMATS[path.suffix.lower()],
                "data": path.read_bytes(),
            }
            try:
                text = record["data"].decode("utf-8")
            except UnicodeDecodeError:
                problems.append(f"corpus/{record['path']}: is not UTF-8 text")
                continue
            lines = text.split("\n")
            if record["data"].endswith(b"\n"):
                lines.pop()  # a trailing LF does not start another line
            record.update(text=text, lines=lines, line_count=len(lines), sha256=digest(record["data"]))
            files[record["path"]] = record
        libraries[directory.name] = files
    return libraries, problems


def load_cases():
    """The cases of bench/cases.jsonl in file order, and the lines that are not JSON."""
    cases, problems = [], []
    if not CASES.is_file():
        return cases, [f"{CASES} is missing"]
    for number, line in enumerate(CASES.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            cases.append(json.loads(line))
        except ValueError as error:
            problems.append(f"cases.jsonl:{number}: is not JSON ({error})")
    return cases, problems


def check_corpus(libraries):
    """Problems of the corpus itself: valid uploads, distinct stems, size and variety."""
    problems = []
    documents = [record for files in libraries.values() for record in files.values()]
    for library, files in libraries.items():
        if not LIBRARY_NAME.fullmatch(library):
            problems.append(f"corpus/{library}: library directory names match {LIBRARY_NAME.pattern}")
        if not files:
            problems.append(f"corpus/{library}: holds no .md, .csv or .jsonl file")
        stems = {}
        for record in files.values():
            where = f"corpus/{record['path']}"
            if len(record["name"]) > 255 or any(char in "/\\" for char in record["name"]):
                problems.append(f"{where}: is not a valid upload file name")
            if record["data"].startswith(b"\xef\xbb\xbf"):
                problems.append(f"{where}: starts with a byte order mark")
            if "\0" in record["text"]:
                problems.append(f"{where}: contains a NUL character")
            if not record["text"].strip():
                problems.append(f"{where}: is blank")
            if len(record["data"]) > MAX_UPLOAD_BYTES:
                problems.append(f"{where}: is larger than {MAX_UPLOAD_BYTES} bytes")
            stem = record["name"].rsplit(".", 1)[0]
            if stem in stems:
                problems.append(
                    f"{where}: shares its file stem with corpus/{stems[stem]}; the scripted Wiki "
                    "needs one article identity per file"
                )
            stems[stem] = record["path"]
    if len(documents) < MINIMUM_DOCUMENTS:
        problems.append(f"the corpus has {len(documents)} documents, fewer than {MINIMUM_DOCUMENTS}")
    if len(libraries) < 2:
        problems.append("the corpus needs at least two libraries")
    missing = [fmt for fmt in FORMATS.values() if not any(d["format"] == fmt for d in documents)]
    if missing:
        problems.append(f"the corpus has no {', '.join(missing)} document")
    return problems


def check_hit(spec, corpus, library, where):
    """An expected hit names a file of the queried library and a line interval that holds its anchor."""
    if not isinstance(spec, dict) or set(spec) - HIT_FIELDS or not {"file", "lines"} <= set(spec):
        return [f"{where}: must be an object with file and lines, and an optional anchor"]
    record = corpus[library].get(spec["file"])
    if record is None:
        return [f"{where}: {spec['file']!r} is not a file of library {library!r}"]
    lines = spec["lines"]
    valid = (
        isinstance(lines, list)
        and len(lines) == 2
        and all(type(number) is int for number in lines)
        and 1 <= lines[0] <= lines[1] <= record["line_count"]
    )
    if not valid:
        return [
            f"{where}: lines must be [start, end] with 1 <= start <= end <= {record['line_count']} "
            "(the file has that many lines)"
        ]
    anchor = spec.get("anchor")
    if anchor is not None and (not isinstance(anchor, str) or not anchor):
        return [f"{where}: anchor must be a non-empty string"]
    if anchor and anchor not in "\n".join(record["lines"][lines[0] - 1 : lines[1]]):
        found = [number for number, text in enumerate(record["lines"], 1) if anchor in text]
        return [f"{where}: anchor {anchor!r} is not inside lines {lines}; it is on lines {found}"]
    return []


def check_trap(case, corpus, library, category, where):
    """Each category needs the trap or the result it is named after."""
    expect = case["expect"]
    hit = expect.get("hit")
    if category in ("direct", "version_trap", "same_name") and not isinstance(hit, dict):
        return [f"{where}: {category} cases expect a hit"]
    if category in ("refuse", "after_revoke") and "refuse" not in expect:
        return [f"{where}: {category} cases expect a refusal"]
    if category != "version_trap":
        return [f"{where}: other_version belongs to version_trap cases"] if "other_version" in case else []
    other = case.get("other_version")
    if other is None:
        return [f"{where}: version_trap cases name the other version in other_version"]
    if other not in corpus[library]:
        return [f"{where}: other_version {other!r} is not a file of library {library!r}"]
    if other == hit["file"]:
        return [f"{where}: other_version is the expected version itself"]
    return []


def check_cases(corpus, cases):
    """Problems of the cases: shape, references into the corpus, real traps and the minimum set."""
    problems, seen = [], set()
    counts = dict.fromkeys(CATEGORIES, 0)
    for index, case in enumerate(cases, start=1):
        if not isinstance(case, dict):
            problems.append(f"cases.jsonl case {index}: is not a JSON object")
            continue
        where = f"case {case.get('id', index)}"
        unknown = set(case) - CASE_FIELDS
        missing = {"id", "type", "category", "library", "query", "expect"} - set(case)
        if unknown:
            problems.append(f"{where}: unknown fields {sorted(unknown)}")
        if missing:
            problems.append(f"{where}: missing fields {sorted(missing)}")
            continue
        if not isinstance(case["id"], str) or not CASE_ID.fullmatch(case["id"]):
            problems.append(f"{where}: ids match {CASE_ID.pattern}")
        if case["id"] in seen:
            problems.append(f"{where}: duplicate id")
        seen.add(case["id"])
        kind, category, library = case["type"], case["category"], case["library"]
        if kind not in QUERY_LIMIT or category not in CATEGORIES:
            problems.append(f"{where}: type is one of {sorted(QUERY_LIMIT)} and category one of {CATEGORIES}")
            continue
        counts[category] += 1
        if library not in corpus:
            problems.append(f"{where}: library {library!r} has no corpus directory")
            continue
        query = case["query"]
        if not isinstance(query, str) or not query.strip() or len(query) > QUERY_LIMIT[kind]:
            problems.append(f"{where}: query is text of 1 to {QUERY_LIMIT[kind]} characters")
        top_k = case.get("top_k", 5)
        if type(top_k) is not int or not 1 <= top_k <= 20:
            problems.append(f"{where}: top_k is an integer from 1 to 20")
        phase = case.get("phase", "before_revoke")
        if phase not in PHASES:
            problems.append(f"{where}: phase is one of {PHASES}")
        expect = case["expect"]
        if not isinstance(expect, dict) or ("hit" in expect) == ("refuse" in expect):
            problems.append(f"{where}: expect is either {{'hit': ...}} or {{'refuse': true}}")
            continue
        if "hit" in expect:
            problems += check_hit(expect["hit"], corpus, library, f"{where}: expect.hit")
        elif expect["refuse"] is not True:
            problems.append(f"{where}: expect.refuse must be true")
        problems += check_trap(case, corpus, library, category, where)
        hit = expect.get("hit")
        if (
            category == "same_name"
            and isinstance(hit, dict)
            and isinstance(hit.get("file"), str)
            and hit["file"] in corpus[library]
        ):
            name = corpus[library][hit["file"]]["name"]
            copies = {r["sha256"] for files in corpus.values() for r in files.values() if r["name"] == name}
            if len(copies) < 2:
                problems.append(f"{where}: {name!r} must exist with different content in two libraries")
        terms = case.get("answer_contains", [])
        if (
            not isinstance(terms, list)
            or (terms and kind != "ask")
            or not all(isinstance(term, str) and term for term in terms)
        ):
            problems.append(f"{where}: answer_contains is a list of non-empty strings, for ask only")
        if phase == "after_revoke":
            if case.get("revoke") not in corpus[library]:
                problems.append(f"{where}: revoke must name a file that exists in library {library!r}")
            if not isinstance(case.get("expect_before"), dict):
                problems.append(
                    f"{where}: after_revoke needs expect_before, the hit expected until the removal"
                )
            else:
                problems += check_hit(case["expect_before"], corpus, library, f"{where}: expect_before")
        elif "revoke" in case or "expect_before" in case:
            problems.append(f"{where}: revoke and expect_before belong to after_revoke cases")
    if len(cases) < sum(MINIMUM_CASES.values()):
        problems.append(f"there are {len(cases)} cases, fewer than {sum(MINIMUM_CASES.values())}")
    for category, minimum in MINIMUM_CASES.items():
        if counts[category] < minimum:
            problems.append(f"category {category} has {counts[category]} cases, fewer than {minimum}")
    return problems


def distribution(cases):
    """Cases per category and type, and the libraries they ask: what selfcheck reports."""
    table = {category: {"cases": 0, "search": 0, "ask": 0, "libraries": set()} for category in CATEGORIES}
    for case in cases:
        if isinstance(case, dict) and case.get("category") in table and case.get("type") in QUERY_LIMIT:
            row = table[case["category"]]
            row["cases"] += 1
            row[case["type"]] += 1
            row["libraries"].add(case.get("library"))
    return table


def selfcheck():
    corpus, problems = load_corpus()
    cases, case_problems = load_cases()
    problems += case_problems + check_corpus(corpus) + check_cases(corpus, cases)
    documents = [record for files in corpus.values() for record in files.values()]
    formats = {fmt: sum(r["format"] == fmt for r in documents) for fmt in FORMATS.values()}
    print(f"corpus: {len(corpus)} libraries, {len(documents)} documents")
    print("  formats: " + ", ".join(f"{count} {fmt}" for fmt, count in formats.items()))
    for library, files in sorted(corpus.items()):
        lines = sum(len(record["lines"]) for record in files.values())
        print(f"  {library}/: {len(files)} files, {lines} lines")
    print(f"cases: {len(cases)}")
    for category, row in distribution(cases).items():
        libraries = ", ".join(sorted(str(name) for name in row["libraries"]))
        print(f"  {category}: {row['cases']} cases ({row['search']} search, {row['ask']} ask) in {libraries}")
    if problems:
        print("\n".join(f"error: {problem}" for problem in problems), file=sys.stderr)
        print(f"selfcheck failed with {len(problems)} problem(s)", file=sys.stderr)
        return 1
    print("selfcheck passed")
    return 0


# -- the instance ------------------------------------------------------------


def problem_kind(body):
    """The kind behind ``urn:lorelibrary:problem:<kind>``, or None for any other body."""
    if isinstance(body, dict) and isinstance(body.get("type"), str) and body["type"].startswith(PROBLEM):
        return body["type"][len(PROBLEM) :]
    return None


class Instance:
    """One running LoreLibrary reached over HTTP; each call answers (status, body, milliseconds)."""

    def __init__(self, base_url):
        self.base_url = base_url.rstrip("/")

    def call(self, method, path, *, json_body=None, data=None, headers=None, timeout=60):
        request = urllib.request.Request(self.base_url + path, method=method, data=data)
        for name, value in (headers or {}).items():
            request.add_header(name, value)
        if json_body is not None:
            request.data = json.dumps(json_body).encode("utf-8")
            request.add_header("content-type", "application/json")
        started = time.perf_counter()
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                status, raw = response.status, response.read()
        except urllib.error.HTTPError as error:  # before URLError: an answer, not a failure
            status, raw = error.code, error.read()
        except (urllib.error.URLError, OSError) as error:
            return None, f"{type(error).__name__}: {error}", elapsed(started)
        try:
            return status, json.loads(raw.decode("utf-8")), elapsed(started)
        except ValueError:
            return status, raw.decode("utf-8", "replace"), elapsed(started)


def elapsed(started):
    return round((time.perf_counter() - started) * 1000, 1)


def revision():
    """The revision of the checkout the bench runs from, for the record.

    ``dirty`` tells whether the package, the contracts or the bench itself differ from HEAD;
    result files are not part of that comparison.
    """
    try:
        options = {"capture_output": True, "text": True, "cwd": BENCH.parent, "check": True}
        head = subprocess.run(["git", "rev-parse", "HEAD"], **options).stdout.strip()
        status = subprocess.run(
            [
                "git",
                "status",
                "--porcelain",
                "--",
                "lore_library",
                "specs",
                "bench",
                ":(exclude)bench/results",
            ],
            **options,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return {}
    return {"head": head, "dirty": bool(status)}


def describe(instance):
    """What the instance says it is, before anything is created."""
    status, body, _ = instance.call("GET", "/openapi.json")
    if status != 200 or not isinstance(body, dict):
        raise BenchError(f"GET /openapi.json answered HTTP {status}: {shown(body)}")
    operations = sorted(
        f"{method.upper()} {path}"
        for path, item in body.get("paths", {}).items()
        for method in item
        if method in ("get", "post", "patch", "put", "delete")
    )
    info = body.get("info", {})
    return {
        "base_url": instance.base_url,
        "title": info.get("title"),
        "contract_version": info.get("version"),
        "operations": operations,
    }


def provision(instance, corpus, selected, run_id):
    """Create one library per selected corpus directory and upload its files."""
    libraries = {}
    for name in selected:
        library = {"id": None, "sources": {}, "wiki": None, "index": None}
        libraries[name] = library
        status, body, ms = instance.call(
            "POST",
            "/v1/libraries",
            json_body={
                "name": f"bench-{run_id}-{name}",
                "description": f"Synthetic bench corpus `{name}/` of run {run_id} (lore-library#117).",
            },
        )
        if status != 201 or not isinstance(body, dict) or "id" not in body:
            raise BenchError(f"creating library {name!r} answered HTTP {status}: {shown(body)}")
        library.update(id=body["id"], create_ms=ms)
        for record in corpus[name].values():
            status, body, ms = instance.call(
                "POST",
                f"/v1/libraries/{library['id']}/sources?filename={urllib.parse.quote(record['name'])}",
                data=record["data"],
                headers={"content-type": "application/octet-stream"},
            )
            if status != 201 or not isinstance(body, dict) or "id" not in body:
                raise BenchError(f"uploading {record['path']!r} answered HTTP {status}: {shown(body)}")
            if body["sha256"] != record["sha256"] or body["byte_size"] != len(record["data"]):
                raise BenchError(f"the stored bytes of {record['path']!r} differ from the local file")
            library["sources"][record["path"]] = {
                "id": body["id"],
                "sha256": body["sha256"],
                "byte_size": body["byte_size"],
                # Source metadata has no line count; the service counts LF-delimited lines as here.
                "line_count": record["line_count"],
                "upload_ms": ms,
            }
    return libraries


def generate(instance, corpus, cases, libraries, scripted, run):
    """Generate the Wiki of every selected library that has cases; return the model mode.

    `scripted` is (module, root) of the scripted model or None for the instance's own model.
    """
    modes = set()
    for name, library in libraries.items():
        if not any(isinstance(case, dict) and case.get("library") == name for case in cases):
            library["wiki"] = {"skipped": "no case uses this library"}
            continue
        if scripted:
            module, root = scripted
            sources = [
                dict(record, id=library["sources"][record["path"]]["id"]) for record in corpus[name].values()
            ]
            run["scripted_articles"][name] = module.queue(root, sources)
        status, body, ms = instance.call(
            "POST", f"/v1/libraries/{library['id']}/wiki/generate", timeout=MODEL_TIMEOUT
        )
        library["wiki"] = {"http_status": status, "latency_ms": ms}
        if status == 200 and isinstance(body, dict):
            library["wiki"]["report"] = body
            modes.add("real")
        else:
            library["wiki"]["problem"] = problem_kind(body) or shown(body)
            unavailable = status == 503 and problem_kind(body) == "runtime-unavailable"
            modes.add("none" if unavailable else "failed")
    if scripted:
        # The scripted Wiki is fully determined by the bench: anything but a complete publication
        # is a fault of the bench or of the instance, never a result to count.
        broken = []
        for name, library in libraries.items():
            report = library["wiki"].get("report")
            if "http_status" in library["wiki"] and (report is None or report.get("status") != "complete"):
                broken.append(
                    f"{name} answered HTTP {library['wiki']['http_status']} "
                    + (f"{library['wiki']['problem']}" if report is None else report.get("failure_reason"))
                )
        if broken:
            raise BenchError(
                f"the scripted model published no complete Wiki ({'; '.join(broken)}); "
                "check the service settings of the scripted model"
            )
        return "scripted"
    if modes and modes <= {"none"}:
        return "none"
    return "real" if "real" in modes else "failed"


def ensure_index(instance, library):
    """Make the index of one library current, also while its Wiki is still empty."""
    status, body, ms = instance.call("POST", f"/v1/libraries/{library['id']}/index")
    library["index"] = {"http_status": status, "latency_ms": ms}
    if status == 200:
        library["index"]["status"] = body
    else:
        library["index"]["problem"] = problem_kind(body) or shown(body)


def revoke(instance, library, source_id):
    """Remove one source from its library. Not available on the contract this bench was written against.

    The knowledge and raw-source contracts of `main` (91c461e) have no operation that withdraws,
    deletes or replaces a source. A case that needs the removal is reported as `unsupported` with
    this reason; its query is still run once, before any removal would happen. When a contract adds
    the operation, call it here.
    """
    return False, WITHDRAWAL_MISSING


# -- execution and judgment --------------------------------------------------


def target(case, spec, libraries):
    """The expected original of one case: its source UUID in the library that is asked."""
    if spec is None:
        return None
    return {
        "file": spec["file"],
        "lines": spec["lines"],
        "source_id": libraries[case["library"]]["sources"][spec["file"]]["id"],
    }


def evaluate(case, kind, body, library, expected):
    """Judge one HTTP 200 answer: ``expected`` is the hit to find, or None when it must refuse."""
    if kind == "search":
        refs = [dict(ref, rank=hit["original_rank"]) for hit in body["hits"] for ref in hit["source_refs"]]
        first = [ref["source_id"] for ref in body["hits"][0]["source_refs"]] if body["hits"] else []
    else:
        refs = [dict(ref, rank=None) for ref in body["references"]]
        first = []
    names = {source["id"]: path for path, source in library["sources"].items()}
    other = library["sources"].get(case.get("other_version") or "", {}).get("id")
    for ref in refs:
        ref["expected"] = bool(
            expected
            and ref["library_id"] == library["id"]
            and ref["source_id"] == expected["source_id"]
            and ref["start_line"] <= expected["lines"][1]
            and ref["end_line"] >= expected["lines"][0]
        )
        ref["other_version"] = bool(other and ref["source_id"] == other)
        ref["file"] = names.get(ref["source_id"], "not a file of this run")
    found = [ref for ref in refs if ref["expected"]]
    # A version trap is passed only by a response that also names no other version of the notice.
    stale = any(ref["other_version"] for ref in refs)
    if expected:
        outcome = "hit" if found and not stale else ("wrong_source" if refs else "miss")
    else:
        outcome = "correct_refusal" if not refs else "wrong_refusal"
    judgment = {
        "outcome": outcome,
        "refs": [{key: ref[key] for key in REF_FIELDS} for ref in refs],
        "expected_refs": len(found),
        "other_version_refs": sum(ref["other_version"] for ref in refs),
    }
    if expected and kind == "search":
        judgment["top_hit_expected"] = bool(first) and expected["source_id"] in first
    if kind == "ask":
        judgment["grounding_status"] = body["grounding_status"]
        if body["grounding_status"] == "failed":
            judgment.update(outcome="error", reason="the model run failed; no claim was returned")
        terms = case.get("answer_contains") or []
        if terms:
            judgment["answer_contains"] = {term: term in body["answer"] for term in terms}
    return judgment


def execute(instance, cases, libraries, model_mode, scripted):
    """Every case in order; a removal case runs its query once before and once after the removal."""
    entries = []

    def identity(case, phase):
        return {
            "id": case.get("id"),
            "category": case.get("category"),
            "type": case.get("type"),
            "library": case.get("library"),
            "query": case.get("query"),
            "phase": phase,
        }

    def run_case(case, expected, phase):
        library, kind = libraries[case["library"]], case["type"]
        entry = identity(case, phase)
        if scripted and kind == "ask":
            entry.update(
                outcome="skipped",
                reason="the scripted model has no answering behaviour; ask is not evaluated with it",
            )
            return entry
        payload = (
            {"query": case["query"], "top_k": case.get("top_k", 5)}
            if kind == "search"
            else {"question": case["query"]}
        )
        status, body, ms = instance.call(
            "POST",
            f"/v1/libraries/{library['id']}/{kind}",
            json_body=payload,
            timeout=MODEL_TIMEOUT if kind == "ask" else 60,
        )
        entry.update(http_status=status, latency_ms=ms)
        if status == 503 and kind == "ask" and problem_kind(body) == "runtime-unavailable":
            entry.update(
                outcome="skipped", reason="the instance has no usable model (HTTP 503 runtime-unavailable)"
            )
        elif status != 200:
            entry.update(outcome="error", reason=f"HTTP {status} {problem_kind(body) or shown(body)}")
        else:
            entry.update(evaluate(case, kind, body, library, expected))
            entry["response"] = body
        return entry

    for case in cases:
        if case["library"] not in libraries:
            entry = identity(case, case.get("phase", "before_revoke"))
            entry.update(outcome="skipped", reason="the library was not selected for this run")
            entries.append(entry)
        elif case.get("phase", "before_revoke") == "before_revoke":
            expected = target(case, case["expect"].get("hit"), libraries)
            entries.append(run_case(case, expected, "before_revoke"))
    removals = {}
    for case in cases:
        if case.get("phase") != "after_revoke" or case["library"] not in libraries:
            continue
        library = libraries[case["library"]]
        # The same query before anything is removed: is the material retrievable at all now?
        before = run_case(case, target(case, case["expect_before"], libraries), "before_revoke")
        key = (case["library"], case["revoke"])
        if key not in removals:
            removals[key] = revoke(instance, library, library["sources"][case["revoke"]]["id"])
        removed, detail = removals[key]
        if removed:
            entry = run_case(case, None, "after_revoke")
        else:
            entry = identity(case, "after_revoke")
            entry.update(outcome="unsupported", reason=detail)
        entry["before_removal"] = {
            name: before[name] for name in ("outcome", "http_status", "latency_ms", "refs") if name in before
        }
        entries.append(entry)
    return entries


# -- summary -----------------------------------------------------------------


def percentile(values, share):
    """Linear interpolation between the ordered samples; None without samples."""
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * share
    lower, upper = math.floor(position), math.ceil(position)
    return round(ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower), 1)


def block(entries):
    """Counts, rates and latency of one group of case results."""
    outcomes = dict.fromkeys(OUTCOMES, 0)
    for entry in entries:
        outcomes[entry["outcome"]] += 1

    def rate(numerator, denominator):
        return round(100 * numerator / denominator, 1) if denominator else None

    hit_decided = sum(outcomes[name] for name in EXPECTED_HIT)
    refusal_decided = sum(outcomes[name] for name in EXPECTED_REFUSAL)
    latencies = [entry["latency_ms"] for entry in entries if entry.get("http_status") == 200]
    return {
        "cases": len(entries),
        "outcomes": outcomes,
        "expected_hit_decided": hit_decided,
        "expected_refusal_decided": refusal_decided,
        "hit_rate": rate(outcomes["hit"], hit_decided),
        "wrong_source_rate": rate(outcomes["wrong_source"], hit_decided),
        "miss_rate": rate(outcomes["miss"], hit_decided),
        "refusal_rate": rate(outcomes["correct_refusal"], refusal_decided),
        "wrong_refusal_rate": rate(outcomes["wrong_refusal"], refusal_decided),
        "latency_samples": len(latencies),
        "p50_ms": percentile(latencies, 0.5),
        "p95_ms": percentile(latencies, 0.95),
    }


def summarize(entries):
    """The summary of one run: every number follows from the case results alone."""
    return {
        "all": block(entries),
        "by_type": {kind: block([e for e in entries if e["type"] == kind]) for kind in QUERY_LIMIT},
        "by_category": {
            category: block([e for e in entries if e["category"] == category]) for category in CATEGORIES
        },
    }


def share(count, rate, decided):
    return f"{count}/{decided} ({rate} %)" if decided else "0/0"


def render(result):
    """The summary tables of one run as Markdown."""
    summary = result["summary"]
    revision_info = result["revision"]
    lines = [
        f"# Bench run {result['run_id']}",
        "",
        f"- Instance: {result['instance']['title']}, contract `{result['instance']['contract_version']}`, "
        f"`{result['instance']['base_url']}`",
        f"- Revision: `{revision_info.get('head', 'unknown')}`"
        + (" (uncommitted changes)" if revision_info.get("dirty") else ""),
        f"- Model: `{result['model_mode']}`",
        "",
        "## Outcomes per category",
        "",
        "| Category | " + " | ".join(f"`{name}`" for name in OUTCOMES) + " | Cases |",
        "| --- | " + " | ".join("---" for _ in OUTCOMES) + " --- |",
    ]
    for category in CATEGORIES:
        row = summary["by_category"][category]
        cells = " | ".join(str(row["outcomes"][name]) for name in OUTCOMES)
        lines.append(f"| {category} | {cells} | {row['cases']} |")
    row = summary["all"]
    cells = " | ".join(f"**{row['outcomes'][name]}**" for name in OUTCOMES)
    lines.append(f"| **all** | {cells} | **{row['cases']}** |")
    lines += [
        "",
        "## Rates and latency",
        "",
        "| Group | Hit | Wrong source | Miss | Refused | Refused wrongly | p50 ms | p95 ms | Samples |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    groups = [("all", summary["all"])]
    groups += [(f"type {kind}", row) for kind, row in summary["by_type"].items()]
    groups += list(summary["by_category"].items())
    for label, row in groups:
        if not row["cases"]:
            continue
        hits, refusals = row["expected_hit_decided"], row["expected_refusal_decided"]
        cells = [
            share(row["outcomes"]["hit"], row["hit_rate"], hits),
            share(row["outcomes"]["wrong_source"], row["wrong_source_rate"], hits),
            share(row["outcomes"]["miss"], row["miss_rate"], hits),
            share(row["outcomes"]["correct_refusal"], row["refusal_rate"], refusals),
            share(row["outcomes"]["wrong_refusal"], row["wrong_refusal_rate"], refusals),
            str(row["p50_ms"]),
            str(row["p95_ms"]),
            str(row["latency_samples"]),
        ]
        lines.append(f"| {label} | " + " | ".join(cells) + " |")
    lines += ["", RATE_NOTE, ""]
    return "\n".join(lines)


def verify_summary(path):
    """Recompute the summary of a results file and compare it with the stored one."""
    result = json.loads(Path(path).read_text(encoding="utf-8"))
    recomputed = summarize(result["cases"])
    if recomputed != result["summary"]:
        print("the stored summary differs from the one recomputed from the cases:", file=sys.stderr)
        for group, row in recomputed.items():
            if row != result["summary"].get(group):
                print(f"  {group}", file=sys.stderr)
                print(f"    recomputed: {json.dumps(row)}", file=sys.stderr)
                print(f"    stored:     {json.dumps(result['summary'].get(group))}", file=sys.stderr)
        return 1
    print(f"OK: the summary of {path} follows exactly from its {len(result['cases'])} cases")
    return 0


# -- entry point -------------------------------------------------------------


def run(args):
    corpus, problems = load_corpus()
    cases, case_problems = load_cases()
    problems += case_problems + check_corpus(corpus) + check_cases(corpus, cases)
    if problems:
        print("\n".join(f"error: {problem}" for problem in problems), file=sys.stderr)
        return 2
    base_url = os.environ.get(BASE_URL_VARIABLE, "").strip()
    if not base_url:
        print(
            f"error: {BASE_URL_VARIABLE} must name the running instance, for example http://127.0.0.1:8000",
            file=sys.stderr,
        )
        return 2
    selected = args.library or sorted(corpus)
    unknown = [name for name in selected if name not in corpus]
    if unknown:
        print(f"error: no corpus directory for {', '.join(map(repr, unknown))}", file=sys.stderr)
        return 2
    scripted = None
    if args.scripted:
        sys.path.insert(0, str(BENCH))
        import scripted_model  # bench-only: the scripted stand-in of the product tests

        scripted = (scripted_model, Path(args.scripted))
    started = datetime.now(UTC)
    result = {
        "schema": 1,
        "run_id": started.strftime("%Y%m%dT%H%M%SZ"),
        "started_at": started.isoformat(timespec="seconds"),
        "base_url": base_url,
        "revision": revision(),
        "corpus_sha256": digest(
            b"".join(record["data"] for name in selected for record in corpus[name].values())
        ),
        "cases_sha256": digest(CASES.read_bytes()),
        "scripted": bool(scripted),
        "scripted_articles": {},
        "instance": {},
        "libraries": {},
        "cases": [],
    }
    print(f"bench {result['run_id']} against {base_url} ({', '.join(selected)})", file=sys.stderr)
    try:
        instance = Instance(base_url)
        result["instance"] = describe(instance)
        result["libraries"] = provision(instance, corpus, selected, result["run_id"])
        if args.no_generate:
            result["model_mode"] = "not requested (--no-generate)"
        else:
            result["model_mode"] = generate(instance, corpus, cases, result["libraries"], scripted, result)
        for library in result["libraries"].values():
            ensure_index(instance, library)
        result["cases"] = execute(instance, cases, result["libraries"], result["model_mode"], bool(scripted))
    except BenchError as error:
        result["fatal"] = str(error)
        print(f"error: {error}", file=sys.stderr)
    result["finished_at"] = datetime.now(UTC).isoformat(timespec="seconds")
    result["summary"] = summarize(result["cases"])
    results = Path(args.out) if args.out else RESULTS
    results.mkdir(parents=True, exist_ok=True)
    stem = results / result["run_id"]
    stem.with_suffix(".json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    table = render(result)
    stem.with_suffix(".summary.md").write_text(table, encoding="utf-8")
    print(f"results: {stem.with_suffix('.json')}", file=sys.stderr)
    print(table)
    return 1 if "fatal" in result else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--selfcheck", action="store_true", help="check corpus and cases and exit")
    parser.add_argument("--summarize", metavar="FILE", help="recompute the summary of a results file")
    parser.add_argument("--library", action="append", help="run only this corpus library (repeatable)")
    parser.add_argument("--scripted", metavar="DIR", help="root prepared by bench/scripted_model.py")
    parser.add_argument("--no-generate", action="store_true", help="do not generate a Wiki")
    parser.add_argument("--out", metavar="DIR", help=f"where to write results (default {RESULTS})")
    args = parser.parse_args()
    if args.selfcheck:
        return selfcheck()
    if args.summarize:
        return verify_summary(args.summarize)
    return run(args)


if __name__ == "__main__":
    sys.exit(main())

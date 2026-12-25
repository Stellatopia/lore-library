"""The relations of a library (LL-L4d #142): what the model hands back at the write of one
article, what the front matter holds, and ``lore/relations.jsonl``.

The model hands every relation back on the evidence that carries it; ``check_relations`` holds it
against the rules of the design, and one that does not pass refuses the whole article, the same
round of repair as a citation that does not verify. What passed is written into the ``lore_relations``
of the article's front matter, which is where relations live. ``relations_bytes`` rebuilds
``lore/relations.jsonl`` out of every article and raw file — the copy the search, the ask and the
knowledge network of the second phase read — and ``GET /v1/libraries/{id}/relations`` serves it.

TODO(主路径外): a relation whose evidence names no citation of the article any more after a hand
edit, and raw files whose front matter cannot be read, are left out here without a word; the
rebuild on moving a source out of the library is [L8a-2] #148's call to make.
"""

import json
import posixpath
import re
import unicodedata
from collections.abc import Mapping

from fastapi import APIRouter, Depends, Request

from lore_library import frontmatter
from lore_library.citations import parse_article
from lore_library.files_api import opened_library
from lore_library.library_disk import DiskLibrary, LibraryError
from lore_library.problems import Problem

ITEM = "/v1/libraries/{library_id}"
RELATIONS = ITEM + "/relations"
KINDS = ("article-cites-source", "article-see-also", "concept-relation", "source-supersedes")
RELATIONS_FILE = "lore/relations.jsonl"
TOKEN = re.compile(r"[a-z][a-z0-9-]{0,39}")
SECTION = "## LoreLibrary Relations"
TEXT_FIELDS = ("subject", "subject_type", "verb", "object", "object_type", "value", "unit", "note")


def canonical_name(text: str) -> str:
    """Two names are one entity when, brought here, they are the same string: the compatibility
    normalization of Unicode, lower case, and the white space at the ends gone."""
    return unicodedata.normalize("NFKC", text).lower().strip()


def vocabulary_of(schema: str) -> set[str]:
    """The names between backticks of ``## LoreLibrary Relations`` in ``schema.md``, whatever the
    little headings under it say. The list is advice: a name outside it is no fault."""
    names, inside = set(), False
    for line in schema.split("\n"):
        heading = re.fullmatch(r"## (.+?)\s*", line.strip())
        if heading:
            inside = heading[1] == SECTION[3:]
            continue
        if inside:
            names |= set(re.findall(r"`([^`]+)`", line))
    return names


# -- what the model hands back ------------------------------------------------------------------


def check_relations(given, citation_keys, vocabulary):
    """``(relations, errors, deviations)`` of the list of relations the model handed back for one
    article. ``citation_keys`` are the keys of the citations of the same reply; a key of ``evidence``
    that is none of them is one that did not verify. ``relations`` are what passed, the way the
    front matter writes them; ``errors`` say why the others refused the whole article, one entry
    per fault, its ``key`` the first key of the evidence, or ``None`` when there is none. A verb or
    a type outside the vocabulary is no fault: it is a ``deviation``, and the report says it."""
    relations, errors, deviations = [], [], []
    if given is None:
        return relations, errors, deviations
    if not isinstance(given, list):
        return (
            relations,
            [{"key": None, "code": "invalid_output", "detail": "relations must be a list"}],
            deviations,
        )
    for item in given:
        if not isinstance(item, dict):
            errors.append({"key": None, "code": "invalid_output", "detail": "a relation is an object"})
            continue
        relation, fault = _one_relation(item, citation_keys)
        if fault is not None:
            errors.append({"key": fault[0], "code": "relation-invalid", "detail": fault[1]})
            continue
        relations.append(relation)
        for field in ("subject_type", "object_type", "verb"):
            if item[field] not in vocabulary:
                deviations.append({"field": field, "value": item[field]})
    return relations, errors, deviations


def _one_relation(item, citation_keys):
    """``(relation, fault)`` of one relation the model handed back: the relation the front matter
    writes, or ``(None, (key, why))`` of the first rule it breaks. ``key`` is the first key of the
    evidence, or ``None`` when there is none."""
    evidence = item.get("evidence")
    key = evidence[0] if isinstance(evidence, list) and evidence and isinstance(evidence[0], str) else None
    for field in ("subject", "object"):
        value = item.get(field)
        if not isinstance(value, str) or not value or len(value) > 200:
            return None, (key, f"{field} is empty, or longer than 200 characters")
    for field in ("subject_type", "object_type", "verb"):
        value = item.get(field)
        if not isinstance(value, str) or TOKEN.fullmatch(value) is None:
            return None, (
                key,
                f"{field} is not lowercase letters, digits and hyphens, starting with a letter",
            )
    if not isinstance(evidence, list) or not evidence:
        return None, (None, "evidence is empty")
    for one in evidence:
        if not isinstance(one, str) or one not in citation_keys:
            return None, (key, f"{one} is not a citation that verified in this article")
    for field in ("value", "unit", "note"):
        value = item.get(field)
        if value is not None and (not isinstance(value, str) or len(value) > 500):
            return None, (key, f"{field} is not text, or longer than 500 characters")
    qualifiers = item.get("qualifiers")
    if qualifiers is not None:
        if not isinstance(qualifiers, dict) or any(
            not isinstance(name, str) or not isinstance(text, str) for name, text in qualifiers.items()
        ):
            return None, (key, "qualifiers is not a mapping of names to text")
    written = {}
    for field in TEXT_FIELDS:
        value = item.get(field)
        if value:  # what the model gave as null, or left out, is not written
            written[field] = value
    for name, text in (qualifiers or {}).items():
        written[f"qualifier.{name}"] = text
    written["evidence"] = ",".join(evidence)
    return written, None


def relations_of(fields):
    """The relations the front matter ``fields`` of an article holds, each back the way the model
    handed it: ``evidence`` a list of keys, every ``qualifier.<名字>`` a name of ``qualifiers``.
    A relation whose ``evidence`` is not text (a hand edit turned it into a list, say) is left
    out, LL-187 #187."""
    relations = []
    for item in fields.get("lore_relations", []) or []:
        if not isinstance(item, dict):
            continue
        relation = {}
        broken = False
        for name, value in item.items():
            if name.startswith("qualifier."):
                relation.setdefault("qualifiers", {})[name[len("qualifier.") :]] = value
            elif name == "evidence":
                if not isinstance(value, str):
                    broken = True
                    break
                relation["evidence"] = [key for key in value.split(",") if key]
            else:
                relation[name] = value
        if broken:
            continue
        relations.append(relation)
    return relations


# -- the rebuild of lore/relations.jsonl --------------------------------------------------------


def relations_bytes(
    library, changes: Mapping[str, bytes | None], skipped: list[str] | None = None
) -> bytes | None:
    """The new ``lore/relations.jsonl``, or ``None`` when no article and no raw file is among
    ``changes``. A path of ``changes`` that names one of the two is taken as it is given — the
    bytes, or ``None`` for a file that is going away — and everything else is read off the disk.

    An article, or a raw file of ``changes``, that cannot be read or parsed is left out, LL-187
    #187: its path goes into ``skipped`` when the caller passed a list, and the rest is rebuilt
    all the same."""
    touched = {path for path in changes if path.startswith("wiki/") or path.startswith("raw/")}
    if not touched:
        return None
    texts = {record["path"]: None for record in library.articles()}
    for path in texts:
        if path in touched:
            continue
        try:
            texts[path] = library.read_bytes(path).decode("utf-8")
        except Exception:
            texts.pop(path)
            if skipped is not None:
                skipped.append(path)
    for path, data in changes.items():
        if path.startswith("wiki/"):
            texts[path] = None if data is None else data.decode("utf-8")
    raws = {record["path"]: record for record in library.sources()}
    for path, data in changes.items():
        if not path.startswith("raw/"):
            continue
        if data is None:
            raws.pop(path, None)
            continue
        try:
            head, _ = frontmatter.split(data.decode("utf-8"))
            fields = frontmatter.load(head)
        except Exception:
            if skipped is not None:
                skipped.append(path)
            continue
        raws[path] = {
            "path": path,
            "source_id": fields.get("lore_sha256"),
            "status": fields.get("lore_status", "current"),
            "frontmatter": fields,
        }

    def record_of(path):
        record = raws.get(path)
        if record is None:
            return None, "current"
        return record.get("source_id"), record["status"]

    targets = {path.rsplit("/", 1)[-1].removesuffix(".md"): path for path in texts}  # by slug
    rows = []
    for path in sorted(texts):
        text = texts[path]
        if text is None:
            continue  # the article is going away in this same apply
        try:
            article = parse_article(text, posixpath.dirname(path))
        except Exception:  # a hand-broken article is left out, LL-187 #187
            if skipped is not None:
                skipped.append(path)
            continue
        fields = article.frontmatter
        sources = fields.get("sources")
        for n, source in enumerate(sources if isinstance(sources, list) else []):
            source_id, status = record_of(source)
            rows.append(
                {
                    "kind": "article-cites-source",
                    "article": path,
                    "n": n,
                    "path": source,
                    "source_id": source_id,
                    "source_status": status,
                }
            )
        for n, slug in enumerate(article.see_also):
            target = targets.get(slug)
            if target is None:
                continue
            rows.append({"kind": "article-see-also", "article": path, "n": n, "target": target})
        for n, relation in enumerate(relations_of(fields)):
            evidence = []
            for key in relation.get("evidence", []):
                citation = next((one for one in article.citations if one.key == key), None)
                if citation is None:
                    continue
                source_id, status = record_of(citation.path)
                evidence.append(
                    {
                        "key": key,
                        "path": citation.path,
                        "start_line": citation.start_line,
                        "end_line": citation.end_line,
                        "quote": citation.quote,
                        "source_id": source_id,
                        "source_status": status,
                    }
                )
            row = {
                "kind": "concept-relation",
                "article": path,
                "n": n,
                **{field: relation[field] for field in TEXT_FIELDS if field in relation},
            }
            if "qualifiers" in relation:
                row["qualifiers"] = relation["qualifiers"]
            row["evidence"] = evidence
            rows.append(row)
    for path in sorted(raws):
        supersedes = raws[path]["frontmatter"].get("lore_supersedes")
        if supersedes:
            rows.append(
                {
                    "kind": "source-supersedes",
                    "path": path,
                    "supersedes": supersedes,
                    "source_status": raws[path]["status"],
                }
            )
    rows.sort(key=lambda row: (row["kind"], row.get("article") or row.get("path", ""), row.get("n", 0)))
    return ("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n").encode("utf-8")


# -- the hooks the compile calls ----------------------------------------------------------------


class CompileHooks:
    """What the compile calls back once the relations are served: the rebuild is real, the search
    index still waits for [L6a-1] #143."""

    def relations_bytes(self, library, changes, skipped=None):
        return relations_bytes(library, changes, skipped)

    def refresh_search_index(self, library):
        return "not-run"


# -- the route ----------------------------------------------------------------------------------

relations_router = APIRouter()


@relations_router.get(RELATIONS, operation_id="listRelations")
async def list_relations(
    request: Request,
    library_id: str,
    library: DiskLibrary = Depends(opened_library),  # noqa: B008 - as the design writes it
):
    """The lines of ``lore/relations.jsonl``, in the order the file holds them. A ``kind`` that is
    not one of the four is 422; the file that is not there yet is an empty list."""
    kind = request.query_params.get("kind")
    if kind is not None and kind not in KINDS:
        raise Problem("invalid-input")
    try:
        data = library.read_bytes(RELATIONS_FILE).decode("utf-8")
    except LibraryError:
        return {"relations": []}
    rows = [json.loads(line) for line in data.split("\n") if line]
    if kind is not None:
        rows = [row for row in rows if row.get("kind") == kind]
    return {"relations": rows}

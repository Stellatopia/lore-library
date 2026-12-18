"""A private local workbench over the regular Lore Library API."""

import argparse
import base64
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from uuid import UUID

import httpx
from current_evidence import dated
from query import QueryError, fetch, query

BASE = "/v1/libraries"
REF = ("source_id", "version", "content_sha256", "start_line", "end_line")


def uid(s):
    return str(UUID(s))


def path(lid):
    return BASE + "/" + uid(lid)


class Library:
    def __init__(self, options, db, http):
        self.opts = options
        self.db = db
        self.http = http
        self.read = fetch(options.port)
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS libraries(name TEXT PRIMARY KEY,id TEXT NOT NULL UNIQUE);
        CREATE TABLE IF NOT EXISTS edits(lid TEXT, article TEXT, before_hash TEXT,
            after_hash TEXT, state TEXT, changed TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS uploads(lid TEXT, source TEXT, article TEXT, PRIMARY KEY(lid,source));
        """)

    def call(self, endpoint, method="GET", **kwargs):
        reply = self.http.request(method, endpoint, **kwargs)
        if not reply.is_success:
            try:
                code = reply.json().get("type", "invalid").split(":")[-1]
            except (ValueError, AttributeError):
                code = "request_failed"
            raise ValueError(f"{method} HTTP {reply.status_code} {code}")
        return reply

    def library(self, name):
        row = self.db.execute("SELECT id FROM libraries WHERE name=?", (name,)).fetchone()
        return row[0] if row else uid(name)

    def create(self, name):
        if not name.strip() or self.db.execute("SELECT 1 FROM libraries WHERE name=?", (name,)).fetchone():
            raise ValueError("duplicate or invalid name")
        record = self.call(BASE, "POST", json={"name": name}).json()
        with self.db:
            self.db.execute("INSERT INTO libraries VALUES (?,?)", (name, record["id"]))
        return record

    def wiki(self, lid, article, content):
        suffix = path(lid) + "/wiki/"
        tag = self.call(suffix + "lifecycle").headers["etag"]
        return self.call(
            suffix + article,
            "PUT",
            content=content,
            headers={"content-type": "text/markdown", "if-match": tag},
        ).json()

    def correct(self, lid, article, file, *, note=False):
        if not file.is_file() or file.stat().st_size > 262144:
            raise ValueError("invalid article")
        content = file.read_bytes()
        root = path(lid) + "/wiki/"
        tag = self.call(root + "lifecycle").headers["etag"]
        before = self.call(root + article).content
        if note:
            from personal import annotate

            content = annotate(before, content)
            if content == before:
                return {"article": article, "unchanged": True}
        hashes = [hashlib.sha256(raw).hexdigest() for raw in (before, content)]
        with self.db:
            seq = self.db.execute(
                "INSERT INTO edits(lid,article,before_hash,after_hash,state) VALUES (?,?,?,?,'pending')",
                (lid, article, *hashes),
            ).lastrowid
        result = self.call(
            root + article, "PUT", content=content, headers={"content-type": "text/markdown", "if-match": tag}
        ).json()
        with self.db:
            self.db.execute("UPDATE edits SET state='saved' WHERE rowid=?", (seq,))
        return result

    def add(self, lid, file, document=False, *, personal=False):
        if file.name.startswith("doc-") and not document:
            raise ValueError("doc- prefix reserved")
        if not file.is_file() or file.stat().st_size > 1048576:
            raise ValueError("expected a regular file up to 1 MiB")
        raw = file.read_bytes()
        ext = file.suffix.lower()
        if ext not in (".md", ".csv", ".txt", ".jsonl"):
            raise ValueError("expected md, txt, csv or jsonl")
        filename = file.name if ext != ".txt" else file.stem + ".md"
        lines = raw.decode("utf-8").split("\n")
        evidence = [
            (i, t.rstrip("\r")) for i, t in enumerate(lines, 1) if t.strip() and not t.startswith("#")
        ]
        if not evidence or any("[[src:" in t or len(t) > 2000 for _, t in evidence):
            raise ValueError(
                "need plain non-heading facts, up to 2000 characters per line, without source markup"
            )
        digest = hashlib.sha256(raw).hexdigest()

        def render(sid):
            return (
                "# Verified lines\n\n" + "\n\n".join(f"{t} [[src:{sid}#L{i}]]" for i, t in evidence) + "\n"
            ).encode()

        if len(render("0" * 36)) > 262144:
            raise ValueError("split file to fit Wiki page")
        if len(evidence) > 100:
            raise ValueError("split into at most 100 facts per document")
        payload = {
            "original": base64.b64encode(raw).decode(),
            "sha256": digest,
            "save": True,
            "statements": [
                {"locator": {"kind": "lines", "start_line": i, "end_line": i}, "claimed_text": t}
                for i, t in evidence
            ],
        }
        for field in ("valid_from", "valid_until", "basis", "publisher", "published_at", "origin", "scope"):
            value = getattr(self.opts, field)
            if value is not None:
                payload[field] = value
        if personal:
            payload["scope"] = "user-supplied"
        reply = self.call(
            path(lid) + "/sources",
            "POST",
            params={"filename": filename},
            json=payload,
            headers={"submission": "agent-verified", "content-type": "application/vnd.lore.agent+json"},
        )
        meta = reply.json()
        sid = meta["id"]
        article = "01-" + sid.replace("-", "") + ".md"
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO uploads VALUES (?,?,?)", (lid, sid, article))
        # Retrying an upload must not erase a later personal correction.
        if self.db.execute("SELECT 1 FROM edits WHERE lid=? AND article=?", (lid, article)).fetchone():
            raise ValueError(f"source {sid} already has a local edit; preserved existing article")
        try:
            result = self.wiki(lid, article, render(sid))
        except (httpx.HTTPError, ValueError) as error:
            raise ValueError(f"source {sid} saved, wiki incomplete; retry the same upload: {error}") from None
        if not result["index_current"]:
            raise ValueError(f"source {sid} saved; rebuild index")
        return {"source": meta, "article": article, "lines": len(evidence), "index_current": True}

    def withdraw(self, lid, sid):
        root = path(lid)
        endpoint = root + "/sources/" + uid(sid)
        reply = self.call(endpoint + "/lifecycle")
        if reply.json().get("status") != "removed":
            self.call(endpoint, "DELETE", headers={"if-match": reply.headers["etag"]})
        row = self.db.execute("SELECT article FROM uploads WHERE lid=? AND source=?", (lid, sid)).fetchone()
        if row:
            tag = self.call(root + "/wiki/lifecycle").headers["etag"]
            r = self.http.delete(root + "/wiki/" + row[0], headers={"if-match": tag})
            if r.status_code not in (200, 404):
                raise ValueError("source revoked, wiki cleanup pending")
        return {"withdrawn": sid}

    def resolve(self, lid, ref):
        if ref["library_id"] != lid:
            return None
        row = self.read(path(lid) + "/sources/resolve", {"source_ref": {k: ref[k] for k in REF}})
        if (
            row.get("status") != "resolved"
            or row.get("content_hash_verified") is not True
            or any(row.get(k) != ref[k] for k in REF)
        ):
            return None
        return row["text"]

    def checked(self, lid, result):
        if (result.get("reference") or {}).get("filename", "").startswith("doc-"):
            from documents_local import checked

            return checked(self, lid, result)
        return result

    def run(self, args):
        match args:
            case ["consult", file, question]:
                from personal import consult

                return consult(self, Path(file), question)
            case ["remember", name, file]:
                if self.opts.publisher or self.opts.scope:
                    raise ValueError(
                        "personal material cannot override publisher or scope; use --origin for a claim"
                    )
                return self.add(self.library(name), Path(file), personal=True)
            case ["article", name, filename]:
                if not re.fullmatch(r"[0-9]{2}-[a-z0-9-]+\.md", filename):
                    raise ValueError("invalid wiki filename")
                return {
                    "article": filename,
                    "content": self.call(path(self.library(name)) + "/wiki/" + filename).content.decode(),
                }
            case ["new", name]:
                return self.create(name)
            case ["list"]:
                return self.call(BASE).json()
            case ["sources", name]:
                return self.call(path(self.library(name)) + "/sources").json()
            case ["fetch", url]:
                from public_file import fetch

                return fetch(self, url)
            case ["inspect", file]:
                from documents_local import extract

                return extract(Path(file))[2]
            case ["document", name, file]:
                from documents_local import save

                return save(self, self.library(name), Path(file))
            case ["provenance", name, sid]:
                return self.call(path(self.library(name)) + "/sources/" + uid(sid) + "/provenance").json()
            case ["add", name, file]:
                return self.add(self.library(name), Path(file))
            case ["withdraw", name, sid]:
                return self.withdraw(self.library(name), uid(sid))
            case ["index", name]:
                return self.call(path(self.library(name)) + "/index", "POST").json()
            case ["edit" | "annotate" as action, name, filename, file]:
                if not re.fullmatch(r"[0-9]{2}-[a-z0-9-]+\.md", filename):
                    raise ValueError("invalid wiki filename")
                return self.correct(self.library(name), filename, Path(file), note=action == "annotate")
            case ["edits", name]:
                return [
                    dict(zip(("article", "before", "after", "state", "utc"), row, strict=True))
                    for row in self.db.execute(
                        "SELECT article,before_hash,after_hash,state,changed "
                        "FROM edits WHERE lid=? ORDER BY rowid DESC",
                        (self.library(name),),
                    )
                ]
            case ["find", name, term]:
                needle = (self.opts.contains or term).strip().casefold()
                if not needle:
                    raise ValueError("empty query")
                lid = self.library(name)
                return self.checked(
                    lid,
                    query(
                        dated(self.read, self.opts.as_of), lid, term, lambda text: needle in text.casefold()
                    ),
                )
            case ["ask", name, term, question]:
                from lore_answer import answer

                lid = self.library(name)
                return self.checked(lid, answer(self, lid, term, question))
            case ["rule", name, term, general, exception, day, fact]:
                from lore_answer import rule

                return rule(self, self.library(name), term, uid(general), uid(exception), day, fact)
            case ["network", *params]:
                from lore_network import network

                return network(self, params)
            case _:
                raise ValueError("unknown command; use --help")


def main():
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--home", required=True, type=Path)
    p.add_argument("--model", type=Path)
    p.add_argument("--port", type=int, default=17892)
    for flag in (
        "contains",
        "valid-from",
        "valid-until",
        "basis",
        "publisher",
        "published-at",
        "origin",
        "scope",
    ):
        p.add_argument("--" + flag)
    p.add_argument(
        "command",
        nargs="+",
        help="new, list, consult, remember, annotate, article, add, fetch, inspect, document, provenance, "
        "sources, find, ask, rule, network, edit, edits, index, withdraw",
    )
    p.add_argument("--as-of", help="explicit day for find only (YYYY-MM-DD)")
    a = p.parse_args()
    if a.as_of is not None and a.command[0] != "find":
        raise ValueError("--as-of applies only to find")
    a.home.mkdir(mode=0o700, parents=True, exist_ok=True)
    if a.home.is_symlink() or a.home.stat().st_mode & 0o077:
        raise ValueError("private home required")
    with (
        (a.home / "owner.lock").open("a") as lock,
        sqlite3.connect(a.home / "shelf.sqlite") as db,
        httpx.Client(base_url=f"http://127.0.0.1:{a.port}", trust_env=False, timeout=90) as http,
    ):
        fcntl.flock(lock, fcntl.LOCK_EX)
        return Library(a, db, http).run(a.command)


if __name__ == "__main__":
    try:
        print(json.dumps(main(), ensure_ascii=False))
    except Exception as err:
        detail = (
            err.kind
            if isinstance(err, QueryError)
            else (str(err) if isinstance(err, ValueError) else type(err).__name__)
        )
        print(json.dumps({"error": detail}, ensure_ascii=False), file=sys.stderr)
        sys.exit(1)

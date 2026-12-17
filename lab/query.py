"""Read-only companion to the served LoreLibrary v1 API."""

import argparse
import json
from urllib.request import Request, urlopen
from uuid import UUID

from page import answer
from reliability import supports_fact


def query(request, library, terms, supports):
    library = str(UUID(library))
    root = f"/v1/libraries/{library}"
    hits = request(root + "/search", {"query": terms})["hits"]

    def read(scope, name):
        if scope != library:
            raise ValueError("wrong library")
        if not meta:
            offset = 0
            while offset is not None:
                page = request(root + f"/sources?limit=100&offset={offset}")
                meta.update({r["id"]: r for r in page["items"]})
                offset = page["next_offset"]
        return request(root + "/wiki/" + name, text=True)

    verified = {}

    def resolve(ref):
        fields = ("source_id", "version", "start_line", "end_line", "content_sha256")
        resolved = request(root + "/sources/resolve", {"source_ref": {k: ref[k] for k in fields}})

        verified[id(ref)] = resolved
        return resolved

    meta = {}
    for hit in hits:
        result = answer(library, hit, read, meta, resolve, supports)
        if result["reference"]:
            return dict(result, text=verified[id(result["reference"])]["text"])
    return {"path": "insufficient", "reference": None}


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("port", type=int)
    cli.add_argument("library", type=UUID)
    cli.add_argument("terms")
    cli.add_argument("subject", choices=["beacon", "lantern"])
    args = cli.parse_args()

    def request(path, data=None, text=False):
        req = Request(
            f"http://127.0.0.1:{args.port}" + path,
            json.dumps(data).encode() if data else None,
            {"Content-Type": "application/json"},
        )
        with urlopen(req, timeout=60) as response:
            return response.read().decode() if text else json.load(response)

    print(
        json.dumps(
            query(request, str(args.library), args.terms, lambda text: supports_fact(args.subject, text))
        )
    )

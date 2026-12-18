"""Scripted model for a no-cost bench run: the scripted stand-in of the product tests, fed by bench.

On `main` lexical search covers the AI Wiki, not the uploaded originals, and only a model run writes
Wiki articles. To measure retrieval without calling a model, this module drives the scripted OpenCode
stand-in of the product tests (``tests/fake_opencode.py``): one article per uploaded file restates
that file line by line and cites each line it restates. Retrieval and citation mapping are then the
real service code and the real QMD over a Wiki whose text is fully known.

It is not a model. The scripted driver has no answering behaviour, so the bench never runs `ask`
with it and marks those cases as skipped.

    python bench/scripted_model.py --root DIR --runtime DIR [--source-root DIR]

The command writes the stand-in executable and its fake credential under DIR, seeds the structural
runtime assets the service checks before a model launch, and prints the service settings. The
stand-in is built by ``tests/fake_opencode.py`` of the same revision; nothing here is imported by
the product package.
"""

import argparse
import json
import re
import sys
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[1]
TESTS = REPOSITORY / "tests"
# A synthetic provider, model and endpoint. The scripted driver never contacts the endpoint.
MODEL = "scripted/scripted-model"
BASE_URL = "http://127.0.0.1:1/v1"
CREDENTIAL = "scripted-bench-key"
# The service verifies these names before every model launch (lore_library/knowledge/runtime.py).
MODEL_KEY = "LORE_LIBRARY_LLM_API_KEY"
RUNTIME_VERSION = "1.19.6"
MAX_READ_LINES = 200  # one read_input call returns at most this many lines
SLUG = re.compile(r"[^a-z0-9]+")


def slug(value):
    """The file-name slug rule of the product: lowercase letters, digits and single hyphens."""
    return SLUG.sub("-", value.lower()).strip("-")[:40] or "topic"


def mirror_article(source):
    """(title, content) of one article that restates each non-blank line of one source and cites it."""
    name = source["path"].rsplit("/", 1)[-1]
    stem = name.rsplit(".", 1)[0]
    title = stem.replace("-", " ").capitalize()
    lines = source["data"].decode("utf-8").split("\n")
    if source["data"].endswith(b"\n"):
        lines.pop()  # a trailing LF does not start another line
    entries = [
        f"- L{number}: {text} [[src:{source['id']}#L{number}]]"
        for number, text in enumerate(lines, start=1)
        if text.strip()
    ]
    content = (
        f"# {title}\n\n"
        f"Scripted mirror of `{name}` ({source['format']}, {len(lines)} lines): "
        "each entry restates one original line and cites it.\n\n## Lines\n\n" + "\n".join(entries) + "\n"
    )
    return title, content


def queue(root, sources):
    """Queue the model steps of one Wiki generation for the scripted driver under ``root``.

    ``sources`` are the uploaded files of one library, in plan order, each with ``path``, ``id``,
    ``format`` and ``data``. The product runs one planning turn titled ``wiki-plan`` and then one
    turn per article titled ``wiki-<file name without .md>-a<attempt>``; each gets exactly one step.
    """
    scripts = Path(root) / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    for stale in scripts.glob("*.json"):
        stale.unlink()  # steps of an interrupted generation would be replayed by title
    articles, topics = [], []
    for position, source in enumerate(sources, start=1):
        title, content = mirror_article(source)
        name = source["path"].rsplit("/", 1)[-1]
        identity = slug(name.rsplit(".", 1)[0])
        # The product names an article after its position in the plan and the slug of its topic.
        filename = f"{position:02d}-{identity}.md"
        articles.append((filename, content, source))
        topics.append(
            {
                "slug": identity,
                "title": title,
                "sources": [source["id"]],
                "scope": f"Restate every line of `{name}`, citing each line it restates.",
            }
        )
    steps = {
        "wiki-plan": [
            {"call": ["GET", "/inputs"]},
            {"call": ["POST", "/plan", {"plan": {"topics": topics}}]},
            {"text": "plan saved"},
        ]
    }
    for filename, content, source in articles:
        steps[f"wiki-{filename[:-3]}-a1"] = [
            {
                "call": [
                    "POST",
                    "/inputs/read",
                    {
                        "source_id": source["id"],
                        "start_line": 1,
                        "end_line": min(MAX_READ_LINES, source["line_count"]),
                    },
                ]
            },
            {"call": ["POST", "/wiki", {"filename": filename, "content": content}]},
            {"text": f"saved {filename}"},
        ]
    for index, (match, step) in enumerate(steps.items()):
        path = scripts / f"{index:03d}-{match}.json"
        path.write_text(json.dumps({"match": match, "steps": [step]}), encoding="utf-8")
    return [filename for filename, _, _ in articles]


def seed_runtime_assets(runtime_dir):
    """Structural assets only, as ``tests/conftest.py::seed_scripted_runtime_assets`` writes them.

    They satisfy the layout checks of the service; they are not evidence that the native SDK loads.
    """
    home = Path(runtime_dir) / "opencode"
    catalog = home / "cache" / "opencode" / "models.json"
    catalog.parent.mkdir(parents=True, exist_ok=True)
    catalog.write_text(
        json.dumps(
            {
                "scripted": {
                    "id": "scripted",
                    "name": "Scripted",
                    "models": {
                        MODEL.split("/", 1)[1]: {
                            "id": MODEL.split("/", 1)[1],
                            "name": "Scripted bench model",
                            "limit": {"context": 200000, "output": 32000},
                        }
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    config = home / "config" / "opencode"
    plugin = config / "node_modules" / "@opencode-ai" / "plugin"
    (plugin / "dist").mkdir(parents=True, exist_ok=True)
    (plugin / "package.json").write_text(
        json.dumps(
            {
                "name": "@opencode-ai/plugin",
                "version": RUNTIME_VERSION,
                "type": "module",
                "main": "./dist/index.js",
                "exports": {".": "./dist/index.js"},
            }
        ),
        encoding="utf-8",
    )
    (plugin / "dist" / "index.js").write_text("export {};\n", encoding="utf-8")
    package = {"name": "lore-library-bench-runtime", "dependencies": {"@opencode-ai/plugin": RUNTIME_VERSION}}
    (config / "package.json").write_text(json.dumps(package), encoding="utf-8")
    (config / "package-lock.json").write_text(
        json.dumps(
            {
                "name": package["name"],
                "lockfileVersion": 3,
                "packages": {
                    "": package,
                    "node_modules/@opencode-ai/plugin": {"version": RUNTIME_VERSION},
                },
            }
        ),
        encoding="utf-8",
    )


def prepare(root, runtime_dir, source_root=None):
    """Write the scripted driver, its fake credential and the structural runtime assets."""
    root, runtime_dir = Path(root), Path(runtime_dir)
    if any(char.isspace() for char in str(root)):
        raise ValueError("the scripted root must be a path without whitespace (it goes into a shell command)")
    sys.path.insert(0, str(TESTS))
    from fake_opencode import Fake  # the scripted stand-in of the product tests

    driver = Fake(root, model_key=CREDENTIAL)  # writes <root>/bin/opencode; its sink is not needed here
    driver.close()
    (root / "key").write_text(CREDENTIAL, encoding="utf-8")
    seed_runtime_assets(runtime_dir)
    if source_root is not None:
        Path(source_root).mkdir(parents=True, exist_ok=True)
    settings = {
        "LORE_LIBRARY_RUNTIME_DIR": str(runtime_dir.resolve()),
        "LORE_LIBRARY_OPENCODE_BIN": str(driver.bin.resolve()),
        "LORE_LIBRARY_MODEL": MODEL,
        "LORE_LIBRARY_LLM_BASE_URL": BASE_URL,
        "LORE_LIBRARY_TOKEN_COMMAND": f"cat {(root / 'key').resolve()}",
    }
    return settings


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--root", required=True, help="directory for the scripted driver and its fake key")
    parser.add_argument("--runtime", required=True, help="the service's LORE_LIBRARY_RUNTIME_DIR")
    parser.add_argument("--source-root", help="create the service's LORE_LIBRARY_SOURCE_ROOT as well")
    args = parser.parse_args()
    try:
        settings = prepare(args.root, args.runtime, args.source_root)
    except (OSError, ValueError) as error:
        print(f"preparation failed: {error}", file=sys.stderr)
        return 1
    for name, value in settings.items():
        print(f"{name}={value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

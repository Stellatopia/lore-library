"""Management reads of the current Wiki batch, using its fixed manifest and existing vote service."""

import posixpath
from dataclasses import asdict

from lore_library.citations import parse_article
from lore_library.library_disk import LibraryError
from lore_library.wiki_candidates import WikiCandidates


def current_review(libraries, service, runtime_dir, library_id, *, change_id=None, network_id=None):
    """Bind the saved manifest and vote progress to the same current candidate."""
    try:
        library = libraries.get(library_id)
    except LibraryError as error:
        if change_id is None and error.reason in {
            "library-not-found",
            "library-archived",
            "library-unavailable",
        }:
            return None
        raise
    with library.locked():
        batch = WikiCandidates(runtime_dir, library).latest()
        if not batch or (change_id is not None and batch["change_id"] != change_id):
            return None
        progress = service.wiki_vote_progress(library_id, batch["change_id"], runtime_dir=runtime_dir)
        if network_id is not None and network_id not in progress["selected_at"]:
            return None
    return batch, progress


def _batch_item(batch, progress, network_id, articles):
    return {
        "type": "wiki",
        "library_id": batch["library_id"],
        "change_id": batch["change_id"],
        "version": batch["change_id"],
        "selected_at": progress["selected_at"][network_id],
        "article_count": len(batch["items"]),
        "published": bool(batch.get("published")),
        "progress": {
            key: progress[key] for key in ("status", "approved", "waiting", "rejected_by", "reason")
        },
        "articles": articles,
    }


def pending_batches(service, runtime_dir, network_id):
    items = []
    for row in service.list_libraries(network_id):
        member = row["network_id"]
        review = current_review(service.libraries, service, runtime_dir, row["library_id"], network_id=member)
        if review is None:
            continue
        batch, progress = review
        if member in progress["waiting"]:
            articles = [{"path": item["path"], "action": item["action"]} for item in batch["items"]]
            items.append(_batch_item(batch, progress, member, articles))
    return items


def batch_preview(service, runtime_dir, network_id, library_id, change_id, path):
    selected = next(
        (row for row in service.list_libraries(network_id) if row["library_id"] == library_id), None
    )
    if selected is None:
        return None
    member = selected["network_id"]
    review = current_review(
        service.libraries, service, runtime_dir, library_id, change_id=change_id, network_id=member
    )
    if review is None:
        return None
    batch, progress = review
    articles = []
    for item in batch["items"]:
        if path is not None and path != item["path"]:
            continue
        citations = []
        if item["text"] is not None:
            article = parse_article(item["text"], posixpath.dirname(item["path"]))
            for citation in article.citations:
                source = batch["sources"][citation.path]
                citations.append(
                    {**asdict(citation), "source_id": source["source_id"], "version": source["version"]}
                )
        articles.append(
            {key: item[key] for key in ("path", "action", "before", "text")} | {"citations": citations}
        )
    if not articles:
        return None
    return _batch_item(batch, progress, member, articles)

"""LL #62 and #63: what the intake cannot do yet. Each test is EXPECTED TO FAIL.

The file name does not match ``test_*.py``, so the default run does not collect it. Run it where a
database is configured and read the failures:

    python -m pytest -q -p no:cacheprovider tests/intake_gaps_ll62_ll63.py

- The way an original was provided (owner's file or external Agent) is not stored: ``Source`` is a
  closed contract and the table has no column for it. It is reported in response headers only.
- TXT, JSON and HTML originals cannot be stored: the ``format`` column accepts md, csv and jsonl by
  a database constraint. Locating their content works on bytes (``tests/test_locate.py``).
"""

import pytest

from conftest import UPLOAD_MEDIA
from lore_library.sources import MAX_BYTES  # noqa: F401  (the limit is not to be changed)

AGENT = {"Submission": "agent", "Digest": "sha-256=" + __import__("hashlib").sha256(b"Revenue\n").hexdigest()}


def upload(rig, library_id, name, content, **headers):
    return rig.c.post(
        rig.url(library_id) + "/sources",
        params={"filename": name},
        content=content,
        headers={**UPLOAD_MEDIA, **headers},
    )


@pytest.mark.usefixtures("fresh")
def test_a_stored_original_keeps_how_it_was_provided(rigs):
    rig = rigs("ll62-gap-provision")
    lid = rig.library()["id"]
    submitted = upload(rig, lid, "notes.md", b"Revenue\n", **AGENT)
    assert submitted.status_code == 201 and submitted.headers["provision"] == "agent"
    stored = rig.c.get(rig.url(lid) + f"/sources/{submitted.json()['id']}")
    assert stored.status_code == 200
    assert stored.json().get("provision") == "agent", "the stored record does not say how it was provided"


@pytest.mark.usefixtures("fresh")
@pytest.mark.parametrize(
    "name,content",
    [("notes.txt", b"Revenue\n"), ("data.json", b'{"amount": -1}\n'), ("page.html", b"<p>Revenue</p>\n")],
)
def test_txt_json_and_html_originals_can_be_stored(rigs, name, content):
    rig = rigs("ll63-gap-formats")
    lid = rig.library()["id"]
    response = upload(rig, lid, name, content)
    assert response.status_code == 201, response.text  # today: 415 unsupported media type

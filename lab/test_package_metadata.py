"""A wrong XML root in package metadata must not interrupt mixed imports."""

from io import BytesIO
from zipfile import ZipFile

import pytest
from file_evidence import check, extract, import_batch, report, verify_fragment
from test_missing_body import item, word
from test_office_evidence import book


@pytest.mark.parametrize(
    ("kind", "part"),
    [
        ("docx", "[Content_Types].xml"),
        ("docx", "word/_rels/document.xml.rels"),
        ("docx", "_rels/.rels"),
        ("xlsx", "[Content_Types].xml"),
    ],
)
@pytest.mark.parametrize("reverse", [False, True])
def test_invalid_metadata_among_valid_files(kind, part, reverse):
    source = word() if kind == "docx" else book()
    buffer = BytesIO()
    with ZipFile(BytesIO(source)) as original, ZipFile(buffer, "w") as damaged:
        assert part in original.namelist()
        for name in original.namelist():
            damaged.writestr(name, b"<invalid/>" if name == part else original.read(name))
    good, md = item(kind, source), item("md", b"Margin 17%")
    bad = item(kind, buffer.getvalue())
    inputs = [bad, md, good] if not reverse else [good, md, bad]
    store = {}
    receipts = import_batch(inputs, store)
    invalid = {"status": "invalid", "accepted": 0}
    assert store == {good[2]: source, md[2]: md[1]}
    for entry, record in zip(inputs, receipts, strict=True):
        if entry == bad:
            assert record == invalid
        else:
            assert record["status"] == "verified" and record["sha256"] == entry[2]
            assert verify_fragment(store, record, *record["fragments"][0])
    assert check(*bad, {}, "x") == "invalid"
    assert extract(*bad) == report(*bad, [[{}, "x"]]) == invalid

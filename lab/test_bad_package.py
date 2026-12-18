from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

from docx import Document
from file_evidence import check, extract, report


def test_truncated_document_does_not_abort_batch():
    doc = Document()
    doc.add_paragraph("public test")
    stream = BytesIO()
    doc.save(stream)
    damaged = BytesIO()
    with ZipFile(stream) as src, ZipFile(damaged, "w") as dest:
        for name in src.namelist():
            dest.writestr(name, b"<bad" if name == "word/document.xml" else src.read(name))
    data = damaged.getvalue()
    digest = sha256(data).hexdigest()
    invalid = {"status": "invalid", "accepted": 0}
    assert extract("docx", data, digest) == invalid
    assert check("docx", data, digest, {}, "private") == "invalid"
    assert report("docx", data, digest, [[{}, "private"]]) == invalid
    ok = stream.getvalue()
    assert extract("docx", ok, sha256(ok).hexdigest())["accepted"] == 1


def test_old_and_new_formats_share_batch_and_recheck_from_original():
    from file_evidence import import_batch, verify_fragment

    doc = Document()
    doc.add_paragraph("Income -20")
    output = BytesIO()
    doc.save(output)
    word = output.getvalue()
    md = b"# Finance\nIncome -20\n"
    items = [("md", md), ("docx", b"invalid"), ("docx", word)]
    originals = {}
    first, bad, last = import_batch(
        [(kind, data, sha256(data).hexdigest()) for kind, data in items], originals
    )
    assert bad == {"status": "invalid", "accepted": 0}
    assert set(originals) == {sha256(md).hexdigest(), sha256(word).hexdigest()}
    for record in first, last:
        loc, text = record["fragments"][-1]
        assert text == "Income -20"
        assert verify_fragment(originals, record, loc, text)
        assert not verify_fragment(originals, record, loc, "Income 20")
        originals[record["sha256"]] = b"changed"
        assert not verify_fragment(originals, record, loc, text)

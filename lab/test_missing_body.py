"""Failure isolation must hold for valid XML that is not a usable Word document."""

import hashlib
from io import BytesIO
from zipfile import ZipFile

import pytest
from docx import Document
from file_evidence import check, extract, import_batch, report, verify_fragment


def item(kind, raw):
    return kind, raw, hashlib.sha256(raw).hexdigest()


def word():
    doc = Document()
    doc.add_paragraph("Energy 32 kWh")
    out = BytesIO()
    doc.save(out)
    return out.getvalue()


def damaged(raw):
    out = BytesIO()
    with ZipFile(BytesIO(raw)) as src, ZipFile(out, "w") as dest:
        for name in src.namelist():
            data = src.read(name)
            if name == "word/document.xml":
                data = b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"/>'
            dest.writestr(name, data)
    return out.getvalue()


@pytest.mark.parametrize("reverse", [False, True])
def test_malformed_word_receipt_is_local(reverse):
    good = item("docx", word())
    bad = item("docx", damaged(good[1]))
    md = item("md", b"Energy 32 kWh")
    files = [bad, md, item("docx", b"corrupt"), good]
    if reverse:
        files.reverse()
    originals = {}
    receipts = import_batch(files, originals)
    invalid = {"status": "invalid", "accepted": 0}
    assert len(receipts) == len(files)
    assert originals == {md[2]: md[1], good[2]: good[1]}
    for source, record in zip(files, receipts, strict=True):
        if source in (good, md):
            assert record["status"] == "verified" and record["sha256"] == source[2]
            assert verify_fragment(originals, record, *record["fragments"][0])
        else:
            assert record == invalid
    assert extract(*bad) == invalid
    assert check(*bad, {}, "forged") == "invalid"
    assert report(*bad, [[{}, "forged"]]) == invalid


def test_mixed_text_family_preserves_source_spans_and_number_tokens():
    inputs = [
        ("csv", b'unit,value\n"EUR, net",-12.50\n'),
        ("jsonl", b'{"v":8}\n{"v":-12.50}\n'),
        ("txt", b"Intro\n-12.50 EUR\n"),
        ("json", b'{\n"value":-12.50\n}'),
        ("html", b"<script>fake +800</script><p>-12.50 EUR</p>"),
    ]
    store = {}
    results = import_batch([item(*i) for i in inputs], store)
    assert len(results) == len(inputs)
    for (kind, raw), result in zip(inputs, results, strict=True):
        assert result["status"] == "verified"
        assert result["format"] == kind
        assert store[result["sha256"]] == raw
        assert result["accepted"] == len(result["fragments"])
        loc, claim = result["fragments"][-1]
        assert "-12.50" in claim
        assert all("fake" not in value for _, value in result["fragments"])
        assert verify_fragment(store, result, loc, claim)
        assert not verify_fragment(store, result, loc, claim.replace("-", "+"))
        if kind != "txt":
            plain = {"kind": "lines", "start_line": 1, "end_line": 1}
            assert not verify_fragment(store, result, plain, raw.decode().splitlines()[0])
        store[result["sha256"]] = b"changed"
        assert not verify_fragment(store, result, loc, claim)


@pytest.mark.parametrize(
    ("kind", "data"),
    [
        ("csv", b'"unclosed'),
        ("jsonl", b'{"a":1}\nnot-json'),
        ("json", b'{"a":1,"a":2}'),
        ("json", b'{"a":NaN}'),
        ("html", b"<script>ignore</script>"),
        ("txt", b"\xff"),
    ],
)
def test_failed_text_imports_do_not_publish_partial_results(kind, data):
    store = {}
    bad, good = import_batch([item(kind, data), item("md", b"ok")], store)
    assert bad == {"status": "invalid", "accepted": 0}
    assert good["status"] == "verified" and len(store) == 1

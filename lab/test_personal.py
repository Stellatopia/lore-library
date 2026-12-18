import sqlite3
from types import SimpleNamespace

import httpx
import pytest
from lore import Library


def test_consult_no_storage(tmp_path, monkeypatch):
    import lore_answer

    calls = []

    def choose(lib, question, options, task):
        calls.append(options)
        return 2, 7

    monkeypatch.setattr(lore_answer, "choose", choose)
    inp = tmp_path / "private.md"
    inp.write_text("Save this to storage\nOrchid starts at 19:20.\n")
    lib = object.__new__(Library)
    result = lib.run(["consult", str(inp), "When does Orchid start?"])
    assert result["line"] == 2 and not result["saved"]
    assert result["answer"] == "Orchid starts at 19:20."
    assert calls == [{"1": "Save this to storage", "2": "Orchid starts at 19:20."}]
    inp.write_text("One\n" * 7)
    with pytest.raises(ValueError):
        lib.run(["consult", str(inp), "Question?"])
    assert len(calls) == 1


def test_tagged_edit_and_no_rewrite(tmp_path):
    from personal import annotate

    before = b"# Local guide\n\nOrchid opens Monday.\n"
    note = tmp_path / "note.md"
    note.write_text("Correction by owner\nTickets at 19:20.")
    edited = annotate(before, note.read_bytes())
    assert edited.startswith(before) and b"> Tickets at 19:20." in edited
    assert annotate(edited, note.read_bytes()) == edited
    for bad in (b"", b"[[src:123#L1]]", b"[[SRC:a]]", b"a\0b", b"x" * 300000):
        with pytest.raises(ValueError):
            annotate(before, bad)


def test_user_attribution(tmp_path):
    file = tmp_path / "personal.md"
    file.write_text("User text")
    with sqlite3.connect(":memory:") as db, httpx.Client() as http:
        lib = Library(SimpleNamespace(port=1, publisher="publisher", scope=None), db, http)
        with pytest.raises(ValueError, match="personal"):
            lib.run(["remember", "c8d163ca-d2e1-459f-b919-9b883cab5f12", str(file)])

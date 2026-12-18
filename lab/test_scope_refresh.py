from membership import Scope
from test_evidence_integration import EAST, WEST, Library, first, mentioning


def test_old_scope_cannot_restore_removed_member(tmp_path):
    path = tmp_path / "members.json"
    active = Scope([EAST, WEST], path)
    active.add(EAST)
    active.add(WEST)
    old = Scope([EAST, WEST], path)
    service = Library()
    ref = service.upload(WEST, "x.md", "denied evidence").ref(1)
    resolve = service.resolver(old, [])
    assert first(WEST, [ref], resolve, mentioning("denied"))
    active.remove(WEST)
    assert old.snapshot() == (EAST,)
    assert first(WEST, [ref], resolve, mentioning("denied")) is None
    old.add(EAST)
    assert Scope([EAST, WEST], path).snapshot() == (EAST,)

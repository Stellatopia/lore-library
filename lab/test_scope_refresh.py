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


def test_narrow_approval_preserves_other_members_and_evidence(tmp_path):
    path = tmp_path / "members.json"
    full = Scope([EAST, WEST], path)
    full.add(EAST)
    full.add(WEST)
    narrow = Scope([EAST], path)
    narrow.add(EAST)
    narrow.remove(WEST)
    assert not narrow.allows(WEST) and narrow.snapshot() == (EAST,)
    assert set(full.snapshot()) == {EAST, WEST}
    narrow.remove(EAST)
    reopened = Scope([EAST, WEST], path)
    assert reopened.snapshot() == (WEST,)
    service = Library()
    ref = service.upload(WEST, "x.md", "retained evidence").ref(1)
    assert first(WEST, [ref], service.resolver(reopened, []), mentioning("retained"))
    narrow.add(EAST)
    assert set(Scope([EAST, WEST], path).snapshot()) == {EAST, WEST}


def test_narrow_recovery_preserves_unrelated_library(tmp_path):
    path = tmp_path / "members.json"
    full = Scope([EAST, WEST], path)
    full.add(EAST)
    full.add(WEST)
    path.with_suffix(".revoked").write_text(EAST + "\n")
    assert Scope([EAST], path).snapshot() == ()
    assert Scope([EAST, WEST], path).snapshot() == (WEST,)

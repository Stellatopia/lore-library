from citation_cases import _exception, _question
from citation_entry import solve


def test_hidden_exception_is_indistinguishable():
    for condition in (True, None):
        for removed in (False, True):
            for at in ("2024-02-28", "2024-02-29", "2024-04-01"):
                for access in ({"readers": []}, {"excluded": ["r"]}):
                    row = _question(at, condition, B=_exception(**access, removed=removed))
                    for candidate in (row, dict(reversed(row.items()))):
                        assert solve(candidate) == {"decision": "insufficient", "refs": []}

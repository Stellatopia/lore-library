"""Independent graph and access checks for the owner-only recovery planner."""


def run(solve):
    base = dict(readers=["owner", "peer"], excluded=[], removed=False, applicable=True, available=True)
    scenario = dict(
        revision="v1",
        actor="owner",
        resume=None,
        budget=1,
        basis={
            "a": base | {"removed": True, "excluded": ["owner"]},
            "b": base,
            "c": base | {"applicable": False},
        },
        links={"first": ["a"], "mixed": ["first", "b"], "clean": ["b"], "expired": ["c"]},
    )
    first = solve(scenario)
    assert first["actions"] == [[1, "mixed"]] and first["pending"] == 1
    assert first["eligible"] == ["clean"]
    next_step = scenario | {"resume": first["resume"]}
    peer = solve(next_step | {"actor": "peer"})
    assert peer["actions"] == [[2, "first"]]
    assert solve(scenario | {"resume": peer["resume"]})["actions"] == []
    assert solve(next_step | {"revision": "v2"}) == {"state": "stale"}
    assert solve(scenario | {"resume": {"revision": "v1", "journal": [[True, "mixed"]]}}) is None
    assert solve(scenario | {"basis": scenario["basis"] | {"c": base}})["eligible"] == ["clean", "expired"]
    assert (
        solve(scenario | {"basis": scenario["basis"] | {"b": base | {"excluded": ["owner"]}}})["eligible"]
        == []
    )
    assert first == solve(scenario)
    return 9

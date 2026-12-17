"""LL #60 step 4: what the candidate's graph path does not do for an unaffected subject.

Needs the graph environment. From ``lab``:

    PYTHONPATH=..:. python -m unittest test_graph_gaps

EXPECTED TO FAIL on e01936b2. Not collected by ``tests/test_lab.py``. See ``test_graph_withdrawal.py``
for the behaviour that holds today.
"""

import tempfile
import unittest

from membership import Scope
from network import compare
from test_graph_withdrawal import NAMES, graph_for, libraries, libraries_of


class UnaffectedSubject(unittest.IsolatedAsyncioTestCase):
    async def test_an_unaffected_subject_stays_answerable_while_another_library_is_removed(self):
        """#60 step 4: an unaffected subject and its unrelated evidence must stay usable."""
        live = libraries()
        scope = Scope(NAMES)
        for name in NAMES:
            scope.add(name)
        with tempfile.TemporaryDirectory() as tmp:
            graph, snapshot = await graph_for(tmp, "gap", scope, live)
            try:
                cedar = await compare("Where does Cedar drain?", graph, snapshot, scope, live)
                self.assertEqual(
                    (cedar["path"], libraries_of(cedar)), (["Cedar", "Dahlia"], ["north", "south"])
                )
                scope.remove("east")  # belongs to the other relation only
                aster = await compare("Where does Aster drain?", graph, snapshot, scope, live)
                self.assertEqual(aster["path"], [])  # the affected relation is closed, as required
                kept = await compare("Where does Cedar drain?", graph, snapshot, scope, live)
                # Held today: compare returns nothing for every subject as soon as any member of the
                # graph is out, until the graph is rebuilt for the smaller membership.
                self.assertEqual(
                    (kept["path"], libraries_of(kept)),
                    (cedar["path"], libraries_of(cedar)),
                    "the unaffected relation was closed by the removal of an unrelated library",
                )
            finally:
                await graph.finalize_storages()

"""How the shared fixtures choose the transport of the migration authority.

``LORELIBRARY_TEST_ADMIN_TRANSPORT`` selects the local Unix socket (the default, as in CI) or the
loopback TCP endpoint. Each transport admits only its own endpoint, TCP is never selected
implicitly, and every other value is refused. These cases need no database: they prove the
selection itself, which on macOS runs once per session and in CI only ever takes the default.
"""

import pytest
from psycopg.conninfo import conninfo_to_dict

from conftest import verified_admin_conninfo

SOCKET = "host=/private/sockets/postgres port=5432 user=postgres"
LOOPBACK = "host=127.0.0.1 port=5433 user=postgres"

CASES = [
    # transport, authority, the refusal it must meet (None: admitted)
    (None, SOCKET, None),
    ("socket", SOCKET, None),
    ("tcp", LOOPBACK, None),
    (None, LOOPBACK, "must use the local Unix socket directory"),
    ("socket", LOOPBACK, "must use the local Unix socket directory"),
    ("tcp", SOCKET, "must use the loopback TCP endpoint"),
    ("tcp", "host=example.com port=5433 user=postgres", "must use the loopback TCP endpoint"),
    ("tcp", LOOPBACK + " hostaddr=127.0.0.2", "must use the loopback TCP endpoint"),
    ("bogus", SOCKET, r"must be one of \('socket', 'tcp'\): 'bogus'"),
    ("TCP", LOOPBACK, r"must be one of \('socket', 'tcp'\): 'TCP'"),
]


@pytest.mark.parametrize("transport,value,refusal", CASES)
def test_each_transport_admits_only_its_own_endpoint(monkeypatch, transport, value, refusal):
    monkeypatch.delenv("LORELIBRARY_TEST_ADMIN_TRANSPORT", raising=False)
    if transport is not None:
        monkeypatch.setenv("LORELIBRARY_TEST_ADMIN_TRANSPORT", transport)
    if refusal is None:
        assert conninfo_to_dict(verified_admin_conninfo(value)) == conninfo_to_dict(value)
    else:
        with pytest.raises(AssertionError, match=refusal):
            verified_admin_conninfo(value)

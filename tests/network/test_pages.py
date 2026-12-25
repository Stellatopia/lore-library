"""The knowledge-network management page and its graph (issue #359).

Real isolated PostgreSQL (a temporary database and least-privilege login per test), real ``files``
storage in temporary directories and a local HTTP stand-in for LightRAG's public API, including
``GET /graphs``. Synthetic text only; no real LightRAG, model, Docker service or production data.
"""

from __future__ import annotations

import html as html_lib
import re
import secrets
from contextlib import contextmanager
from urllib.parse import quote
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from test_rebuild import TEST_KEY, FakeLightRAG

from lore_library import network_migrate
from lore_library.app import create_app
from lore_library.config import FILES
from lore_library.network.lightrag import LightRAGClient
from lore_library.network.page_runtime import NetworkRuntime
from lore_library.network.rebuild import NetworkIndexService
from lore_library.network.service import NetworkService

COLLECTION = "/v1/libraries"
OCTET = {"Content-Type": "application/octet-stream"}
SAME = {"Sec-Fetch-Site": "same-origin"}


# -- temporary PostgreSQL ---------------------------------------------------------------


class TemporaryDatabase:
    def __init__(self, admin, admin_dsn, runtime_dsn, name, role):
        self.admin = admin
        self.admin_dsn = admin_dsn
        self.runtime_dsn = runtime_dsn
        self.name = name
        self.role = role

    def migrate(self):
        return network_migrate.apply(self.admin_dsn)


@pytest.fixture
def network_db(admin, admin_url):
    port = int(conninfo_to_dict(admin_url).get("port", 5432))
    name = f"lore_network_{uuid4().hex}"
    role = f"network_{uuid4().hex}"
    password = secrets.token_urlsafe(32)
    created_database = created_role = False
    try:
        admin.execute(
            sql.SQL(
                "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS "
                "CONNECTION LIMIT 5 PASSWORD {}"
            ).format(sql.Identifier(role), sql.Literal(password))
        )
        created_role = True
        admin.execute(
            sql.SQL(
                "CREATE DATABASE {} OWNER postgres ENCODING 'UTF8' TEMPLATE template0 "
                "LC_COLLATE 'C.UTF-8' LC_CTYPE 'C.UTF-8'"
            ).format(sql.Identifier(name))
        )
        created_database = True
        admin_dsn = make_conninfo(admin_url, dbname=name)
        with psycopg.connect(admin_dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(name)))
            conn.execute(
                sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                    sql.Identifier(name), sql.Identifier(role)
                )
            )
            conn.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
            conn.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(role)))
            conn.execute(
                sql.SQL(
                    "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE "
                    "ON TABLES TO {}"
                ).format(sql.Identifier(role))
            )
            conn.execute(sql.SQL("ALTER ROLE {} SET search_path = public").format(sql.Identifier(role)))
        runtime_dsn = f"postgresql://{role}:{quote(password)}@127.0.0.1:{port}/{name}"
        yield TemporaryDatabase(admin, admin_dsn, runtime_dsn, name, role)
    finally:
        if created_database:
            admin.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = %s AND pid <> pg_backend_pid()",
                (name,),
            )
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name)))
        if created_role:
            admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))
        remaining = (
            admin.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
            or admin.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
        )
        assert remaining is None, "temporary database or role was not removed"


# -- helpers ----------------------------------------------------------------------------


def create_library(client, name, title=None):
    response = client.post(COLLECTION, json={"name": name, "title": title or name})
    assert response.status_code == 201, response.text
    return response.json()


def upload(client, library_id, filename, text):
    response = client.post(
        f"{COLLECTION}/{library_id}/sources",
        params={"filename": filename},
        content=text.encode("utf-8"),
        headers=OCTET,
    )
    assert response.status_code == 201, response.text
    return response.json()


@contextmanager
def files_service(root, runtime):
    root.mkdir(exist_ok=True)
    with TestClient(
        create_app(storage=FILES, library_root=root, runtime_dir=runtime),
        base_url="http://127.0.0.1",
    ) as client:
        yield client


def attach_network(client, database, fake):
    service = NetworkService(database.runtime_dsn, client.app.state.libraries)
    index = NetworkIndexService(
        database.runtime_dsn,
        client.app.state.libraries,
        LightRAGClient(fake.url, api_key=TEST_KEY),
    )
    client.app.state.network = NetworkRuntime(service, index)
    return service, index


def post(client, path, data=None, **kwargs):
    headers = {**SAME, **kwargs.pop("headers", {})}
    return client.post(path, data=data or {}, headers=headers, **kwargs)


def form_of(page, ending):
    """The one form whose action ends with ``ending``: ``(action, inner html)``."""
    found = [
        match
        for match in re.finditer(r'<form[^>]*action="([^"]*)"[^>]*>(.*?)</form>', page, re.S)
        if match.group(1).endswith(ending)
    ]
    assert len(found) == 1, (ending, page)
    return found[0].group(1), found[0].group(2)


def form_with(page, ending, needle):
    found = [
        match
        for match in re.finditer(r'<form[^>]*action="([^"]*)"[^>]*>(.*?)</form>', page, re.S)
        if match.group(1).endswith(ending) and needle in match.group(2)
    ]
    assert len(found) == 1, (ending, needle, page)
    return found[0].group(1), found[0].group(2)


def hidden(form, name):
    match = re.search(rf'name="{re.escape(name)}" value="([^"]*)"', form)
    assert match, (name, form)
    return html_lib.unescape(match.group(1))


def node_card(page, node_id):
    anchor = "node-" + quote(node_id, safe="")
    match = re.search(
        rf'<article class="graph-node" id="{re.escape(anchor)}">.*?</article>',
        page,
        re.S,
    )
    assert match, node_id
    return match.group(0)


def publish_graph_from_docs(fake):
    """A LightRAG-shaped graph whose nodes and edges name the documents LightRAG holds now."""
    docs = sorted(fake.docs.values(), key=lambda doc: doc["file_source"])
    nodes, edges = [], []
    previous = None
    for index, doc in enumerate(docs, 1):
        title = doc["text"].strip().splitlines()[0].lstrip("# ").strip()
        node_id = f"doc-node-{index:02d}"
        chunk = f"{doc['id']}-chunk-000"
        nodes.append(
            {
                "id": node_id,
                "labels": ["entity"],
                "properties": {
                    "entity_name": title,
                    "description": doc["text"],
                    "source_id": chunk,
                    "file_path": doc["file_source"],
                },
            }
        )
        if previous is not None:
            edges.append(
                {
                    "source": previous,
                    "target": node_id,
                    "properties": {
                        "description": f"link {previous}->{node_id}",
                        "source_id": chunk,
                        "file_path": doc["file_source"],
                    },
                }
            )
        previous = node_id
    fake.graph_nodes = nodes
    fake.graph_edges = edges


# -- acceptance: manage a network from the page -----------------------------------------


def test_network_page_builds_selects_approves_rebuilds_and_a_new_client_reads_the_same(tmp_path, network_db):
    assert network_db.migrate() == ["0001_network", "0002_network_index"]
    fake = FakeLightRAG().start()
    root, runtime = tmp_path / "libraries", tmp_path / "runtime"
    try:
        with files_service(root, runtime) as client:
            service, _index = attach_network(client, network_db, fake)
            library_a = create_library(client, "personal-a", "个人库甲")
            library_b = create_library(client, "personal-b", "个人库乙")
            first_a = upload(client, library_a["id"], "alpha.md", "# Alpha\n\nalpha-token-one is here.\n")
            first_b = upload(client, library_b["id"], "beta.md", "# Beta\n\nbeta-token-one is here.\n")

            # Personal libraries and knowledge networks are different pages, linked from the header.
            personal = client.get("/page/libraries")
            assert personal.status_code == 200
            assert 'href="/page/networks"' in personal.text
            networks = client.get("/page/networks")
            assert networks.status_code == 200
            assert 'href="/page/libraries"' in networks.text and "知识网" in networks.text

            # Create a network with the real page form.
            action, _form = form_of(networks.text, "/page/networks")
            assert action == "/page/networks"
            created = post(client, action, data={"name": "synthetic-net"}, follow_redirects=False)
            assert created.status_code == 303, created.text
            network_url = created.headers["location"]
            assert network_url.startswith("/page/networks/")
            network_id = network_url.rsplit("/", 1)[-1]
            page = client.get(network_url)
            assert page.status_code == 200, page.text
            assert "synthetic-net" in page.text

            # Select the two libraries with the select form of the page.
            for library in (library_a, library_b):
                action, form = form_of(page.text, f"/page/networks/{network_id}/libraries")
                assert f'value="{library["id"]}"' in form
                selected = post(client, action, data={"library_id": library["id"]}, follow_redirects=False)
                assert selected.status_code == 303, selected.text
                page = client.get(network_url)
            assert "个人库甲" in page.text and "个人库乙" in page.text
            assert "已批准 1 篇" in page.text
            assert {m["source_id"] for m in service.list_mappings(network_id, status="approved")} == {
                first_a["id"],
                first_b["id"],
            }

            # Rebuild the first time with the page form.
            action, _form = form_of(page.text, f"/page/networks/{network_id}/rebuild")
            rebuilt = post(client, action, follow_redirects=False)
            assert rebuilt.status_code == 303, rebuilt.text
            page = client.get(network_url)
            assert "索引已就绪" in page.text
            assert len(fake.docs) == 2

            # A later source in a selected library stays pending until approved in the page.
            second_a = upload(client, library_a["id"], "gamma.md", "# Gamma\n\ngamma-token-two is here.\n")
            assert service.locate(network_id, library_a["id"], source_id=second_a["id"]) is None
            action, _form = form_of(page.text, f"/page/networks/{network_id}/refresh")
            refreshed = post(client, action, follow_redirects=False)
            assert refreshed.status_code == 303, refreshed.text
            page = client.get(network_url)
            assert "gamma-token-two is here." in page.text
            pending = service.list_pending(network_id)
            assert [mapping["source_id"] for mapping in pending] == [second_a["id"]]
            pending_mapping = pending[0]

            # A stale confirmation is refused as a page and leaves the source pending.
            stale = post(
                client,
                f"/page/networks/{network_id}/approve",
                data={
                    "library_id": pending_mapping["library_id"],
                    "source_id": pending_mapping["source_id"],
                    "version": str(pending_mapping["version"] + 1),
                },
            )
            assert stale.status_code == 409
            assert "version-changed" in stale.text
            assert service.list_pending(network_id) == pending

            # Rebuilding before approval never sends the pending source to LightRAG or the graph.
            action, _form = form_of(page.text, f"/page/networks/{network_id}/rebuild")
            post(client, action, follow_redirects=False)
            assert len(fake.docs) == 2
            assert all("gamma-token-two" not in doc["text"] for doc in fake.docs.values())
            publish_graph_from_docs(fake)
            graph = client.get(f"{network_url}/graph")
            assert graph.status_code == 200, graph.text
            assert "alpha-token-one" in graph.text and "beta-token-one" in graph.text
            assert "gamma-token-two" not in graph.text

            # Approve through the form the pending list renders.
            action, approve_form = form_with(page.text, "/approve", second_a["id"])
            assert hidden(approve_form, "library_id") == pending_mapping["library_id"]
            assert hidden(approve_form, "source_id") == pending_mapping["source_id"]
            assert hidden(approve_form, "version") == str(pending_mapping["version"])
            approved = post(
                client,
                action,
                data={
                    "library_id": hidden(approve_form, "library_id"),
                    "source_id": hidden(approve_form, "source_id"),
                    "version": hidden(approve_form, "version"),
                },
                follow_redirects=False,
            )
            assert approved.status_code == 303, approved.text
            page = client.get(network_url)
            assert "没有待审来源" in page.text
            assert service.list_pending(network_id) == []
            assert service.locate(network_id, library_a["id"], source_id=second_a["id"])["status"] == (
                "approved"
            )

            # Rebuild after approval; the new source now reaches the graph.
            action, _form = form_of(page.text, f"/page/networks/{network_id}/rebuild")
            rebuilt = post(client, action, follow_redirects=False)
            assert rebuilt.status_code == 303, rebuilt.text
            assert len(fake.docs) == 3
            publish_graph_from_docs(fake)
            page = client.get(network_url)
            assert "索引已就绪" in page.text
            graph = client.get(f"{network_url}/graph")
            assert "gamma-token-two" in graph.text

            # The single search form goes to the home page and preselects this network.
            search_match = re.search(r'<form method="get" action="/"[^>]*>(.*?)</form>', page.text, re.S)
            assert search_match, page.text
            assert f'name="network" value="{network_id}"' in search_match.group(1)
            redirected = client.get(
                "/", params={"network": network_id, "query": "alpha"}, follow_redirects=False
            )
            assert redirected.status_code == 307
            location = redirected.headers["location"]
            assert location.startswith("/page/libraries?")
            assert f"network={network_id}" in location
            home = client.get(location)
            assert home.status_code == 200
            assert "已为检索预选知识网" in home.text and "synthetic-net" in home.text

        # A new client on the same storage reads the same network, approvals and graph.
        with files_service(root, runtime) as client:
            service, index = attach_network(client, network_db, fake)
            page = client.get(network_url)
            assert page.status_code == 200, page.text
            assert "synthetic-net" in page.text
            assert "个人库甲" in page.text and "个人库乙" in page.text
            assert "索引已就绪" in page.text and "没有待审来源" in page.text
            assert {m["source_id"] for m in service.list_mappings(network_id, status="approved")} == {
                first_a["id"],
                first_b["id"],
                second_a["id"],
            }
            assert index.status(network_id)["generation"] == 3
            graph = client.get(f"{network_url}/graph")
            assert "gamma-token-two" in graph.text and "alpha-token-one" in graph.text
    finally:
        fake.close()


# -- acceptance: graph limit, expansion, source links and states ------------------------


def test_graph_page_limits_expands_links_back_and_distinguishes_the_states(tmp_path, network_db):
    assert network_db.migrate() == ["0001_network", "0002_network_index"]
    fake = FakeLightRAG().start()
    root, runtime = tmp_path / "libraries", tmp_path / "runtime"
    try:
        with files_service(root, runtime) as client:
            service, _index = attach_network(client, network_db, fake)

            # No build yet: an empty state, different from a successful but empty graph.
            empty_library = create_library(client, "empty", "空库")
            empty_network = service.create_network("empty-net")
            service.select_library(empty_network["id"], empty_library["id"])
            graph = client.get(f"/page/networks/{empty_network['id']}/graph")
            assert graph.status_code == 200, graph.text
            assert "还没有重建过索引" in graph.text
            assert "没有可显示的节点" not in graph.text

            page = client.get(f"/page/networks/{empty_network['id']}")
            action, _form = form_of(page.text, f"/page/networks/{empty_network['id']}/rebuild")
            assert post(client, action, follow_redirects=False).status_code == 303
            graph = client.get(f"/page/networks/{empty_network['id']}/graph")
            assert "索引已就绪，但还没有可显示的节点" in graph.text
            assert "还没有重建过索引" not in graph.text

            # A failed rebuild is said as a failure on the management page and the graph page.
            library = create_library(client, "many", "多来源库")
            for number in range(1, 14):
                upload(
                    client,
                    library["id"],
                    f"note-{number:02d}.md",
                    f"# Note {number:02d}\n\nmany-token-{number:02d} appears here.\n",
                )
            network = service.create_network("graph-net")
            service.select_library(network["id"], library["id"])
            base = f"/page/networks/{network['id']}"
            fake.fail_next_insert = True
            page = client.get(base)
            action, _form = form_of(page.text, f"{base}/rebuild")
            assert post(client, action, follow_redirects=False).status_code == 303
            page = client.get(base)
            assert "上次重建失败" in page.text
            graph = client.get(f"{base}/graph")
            assert "上次重建失败" in graph.text
            assert "没有可显示的节点" not in graph.text

            # A successful rebuild while LightRAG's graph endpoint fails is a distinct failure.
            action, _form = form_of(page.text, f"{base}/rebuild")
            assert post(client, action, follow_redirects=False).status_code == 303
            fake.fail_graph = True
            graph = client.get(f"{base}/graph")
            assert graph.status_code == 200
            assert "读取图谱失败" in graph.text
            assert "上次重建失败" not in graph.text
            assert "没有可显示的节点" not in graph.text
            fake.fail_graph = False

            # A graph with one hub and twelve leaves, plus a node from an unknown document.
            docs = sorted(fake.docs.values(), key=lambda doc: doc["text"])
            hub_doc, leaf_docs = docs[0], docs[1:]
            assert len(leaf_docs) == 12
            hub_id = "node-hub"
            nodes = [
                {
                    "id": hub_id,
                    "labels": ["entity"],
                    "properties": {
                        "entity_name": "A-hub",
                        "description": "center node many-hub",
                        "source_id": f"{hub_doc['id']}-chunk-000",
                        "file_path": hub_doc["file_source"],
                    },
                }
            ]
            edges = []
            for number, doc in enumerate(leaf_docs, 1):
                node_id = f"node-leaf-{number:02d}"
                nodes.append(
                    {
                        "id": node_id,
                        "labels": ["entity"],
                        "properties": {
                            "entity_name": f"B-leaf-{number:02d}",
                            "description": f"leaf node {number:02d}",
                            "source_id": f"{doc['id']}-chunk-000",
                            "file_path": doc["file_source"],
                        },
                    }
                )
                edges.append(
                    {
                        "source": hub_id,
                        "target": node_id,
                        "properties": {
                            "description": f"relation-to-leaf-{number:02d}",
                            "source_id": f"{doc['id']}-chunk-000",
                            "file_path": doc["file_source"],
                        },
                    }
                )
            nodes.append(
                {
                    "id": "node-rogue",
                    "labels": [],
                    "properties": {
                        "entity_name": "Rogue-node",
                        "description": "rogue-content",
                        "file_path": "stellatopia-item-unknown-g1",
                    },
                }
            )
            fake.graph_nodes = nodes
            fake.graph_edges = edges

            graph = client.get(f"{base}/graph")
            assert graph.status_code == 200, graph.text
            assert "A-hub" in graph.text
            assert graph.text.count('class="graph-node"') == 10
            hub_card = node_card(graph.text, hub_id)
            assert hub_card.count('class="graph-edge"') == 10
            assert "relation-to-leaf-10" in hub_card
            assert "relation-to-leaf-11" not in hub_card
            assert "B-leaf-11" not in graph.text
            assert "rogue-content" not in graph.text
            assert fake.graph_requests[-1]["label"] == "*"

            # Expanding the hub renders the remaining adjacent nodes and relations.
            expand = html_lib.unescape(re.search(r'href="([^"]*node=node-hub[^"]*)"', hub_card).group(1))
            expanded = client.get(expand)
            assert expanded.status_code == 200, expanded.text
            hub_card = node_card(expanded.text, hub_id)
            assert hub_card.count('class="graph-edge"') == 12
            assert "relation-to-leaf-12" in hub_card
            assert expanded.text.count('class="graph-node"') == 10

            # Showing more nodes adds the remaining node cards.
            more = html_lib.unescape(re.search(r'href="([^"]*nodes=13[^"]*)"', expanded.text).group(1))
            all_nodes = client.get(more)
            assert all_nodes.status_code == 200, all_nodes.text
            assert all_nodes.text.count('class="graph-node"') == 13
            assert "B-leaf-12" in all_nodes.text
            assert "rogue-content" not in all_nodes.text

            # A relation links back to the source page of its personal library.
            row = next(
                line
                for line in all_nodes.text.splitlines()
                if "relation-to-leaf-01" in line and "graph-edge" in line
            )
            source_href = next(
                html_lib.unescape(href)
                for href in re.findall(r'href="([^"]*)"', row)
                if href.startswith("/page/libraries/")
            )
            back = client.get(source_href)
            assert back.status_code == 200, back.text
            assert "many-token-02" in back.text
            assert "多来源库" in back.text or "Note 02" in back.text

            # Bad page parameters and unknown networks answer as error pages.
            assert client.get(f"{base}/graph", params={"nodes": "abc"}).status_code == 422
            assert client.get(f"/page/networks/{uuid4()}/graph").status_code == 404
    finally:
        fake.close()


# -- refusal: page forms refuse bad input and other sites --------------------------------


def test_network_pages_refuse_bad_input_and_cross_origin_requests(tmp_path, network_db):
    assert network_db.migrate() == ["0001_network", "0002_network_index"]
    fake = FakeLightRAG().start()
    root, runtime = tmp_path / "libraries", tmp_path / "runtime"
    try:
        with files_service(root, runtime) as client:
            service, _index = attach_network(client, network_db, fake)
            library = create_library(client, "personal", "个人库")

            cross = client.post(
                "/page/networks", data={"name": "cross"}, headers={"Sec-Fetch-Site": "cross-site"}
            )
            assert cross.status_code == 403
            assert "cross-origin-request" in cross.text

            empty = post(client, "/page/networks", data={"name": "   "})
            assert empty.status_code == 422
            assert "invalid-input" in empty.text
            assert service.list_networks() == []

            created = post(client, "/page/networks", data={"name": "refusal-net"}, follow_redirects=False)
            assert created.status_code == 303
            network_id = created.headers["location"].rsplit("/", 1)[-1]

            unknown_library = post(
                client,
                f"/page/networks/{network_id}/libraries",
                data={"library_id": str(uuid4())},
            )
            assert unknown_library.status_code == 404
            assert "library-not-found" in unknown_library.text
            assert service.list_libraries(network_id) == []

            # Selecting the real library works; then a bad version form is refused.
            assert (
                post(
                    client,
                    f"/page/networks/{network_id}/libraries",
                    data={"library_id": library["id"]},
                    follow_redirects=False,
                ).status_code
                == 303
            )
            bad_version = post(
                client,
                f"/page/networks/{network_id}/approve",
                data={"library_id": library["id"], "source_id": "0" * 64, "version": "not-a-number"},
            )
            assert bad_version.status_code == 422
            assert "invalid-input" in bad_version.text

            missing = post(
                client,
                f"/page/networks/{uuid4()}/libraries",
                data={"library_id": library["id"]},
            )
            assert missing.status_code == 404
            assert "network-not-found" in missing.text

            assert client.get("/page/networks/not-a-uuid").status_code == 422
    finally:
        fake.close()

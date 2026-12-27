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
from lore_library.network.graph import assemble_graph
from lore_library.network.lightrag import LightRAGClient
from lore_library.network.page_runtime import NetworkRuntime
from lore_library.network.rebuild import NetworkIndexService, file_source
from lore_library.network.service import NetworkService
from lore_library.sources import MAX_BYTES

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
    assert network_db.migrate() == [
        "0001_network",
        "0002_network_index",
        "0003_network_default_upload",
        "0004_network_source_pending",
        "0005_network_source_joined_via",
        "0006_network_source_approval",
        "0007_network_index_cleanup",
        "0008_network_source_rejection",
        "0009_incremental_submission",
        "0011_reinstated_admission",
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    fake = FakeLightRAG().start()
    root, runtime = tmp_path / "libraries", tmp_path / "runtime"
    try:
        with files_service(root, runtime) as client:
            service, index = attach_network(client, network_db, fake)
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

            # Both libraries already share the automatically created first generation.
            assert index.status(network_id)["generation"] == 1
            assert len(fake.docs) == 2
            # The explicit form creates the next generation.
            action, _form = form_of(page.text, f"/page/networks/{network_id}/rebuild")
            rebuilt = post(client, action, follow_redirects=False)
            assert rebuilt.status_code == 303, rebuilt.text
            page = client.get(network_url)
            assert "索引已就绪" in page.text
            assert index.status(network_id)["generation"] == 2
            assert len(fake.docs) == 2

            # A later source in a selected library stays pending until approved in the page.
            second_a = upload(client, library_a["id"], "gamma.md", "# Gamma\n\ngamma-token-two is here.\n")
            assert service.locate(network_id, library_a["id"], source_id=second_a["id"])["status"] == (
                "pending"
            )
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
            assert "待检索词：alpha" in home.text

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
            assert index.status(network_id)["generation"] == 4
            graph = client.get(f"{network_url}/graph")
            assert "gamma-token-two" in graph.text and "alpha-token-one" in graph.text
    finally:
        fake.close()


# -- acceptance: graph limit, expansion, source links and states ------------------------


def test_graph_page_limits_expands_links_back_and_distinguishes_the_states(tmp_path, network_db):
    assert network_db.migrate() == [
        "0001_network",
        "0002_network_index",
        "0003_network_default_upload",
        "0004_network_source_pending",
        "0005_network_source_joined_via",
        "0006_network_source_approval",
        "0007_network_index_cleanup",
        "0008_network_source_rejection",
        "0009_incremental_submission",
        "0011_reinstated_admission",
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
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

            # A build still running is said as running, not as a failed build.
            with psycopg.connect(network_db.admin_dsn, autocommit=True) as conn:
                conn.execute(
                    "INSERT INTO public.network_index_build "
                    "(id, network_id, generation, status, documents_total) "
                    "VALUES (%s, %s::uuid, 99, 'running', 0)",
                    (uuid4(), empty_network["id"]),
                )
            running_page = client.get(f"/page/networks/{empty_network['id']}")
            assert "索引正在重建" in running_page.text
            assert "上次重建失败" not in running_page.text
            running_graph = client.get(f"/page/networks/{empty_network['id']}/graph")
            assert "索引正在重建" in running_graph.text
            assert "上次重建失败" not in running_graph.text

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
            docs = list(fake.docs.values())
            hub_doc = next(doc for doc in docs if "many-token-01" in doc["text"])
            leaf_docs = sorted(
                (doc for doc in docs if doc is not hub_doc),
                key=lambda doc: doc["text"].split("many-token-", 1)[1][:2],
            )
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

            # Truncation is said, and names and descriptions are escaped as text.
            fake.graph_truncated = True
            fake.graph_nodes = [
                {
                    "id": "node-xss",
                    "labels": [],
                    "properties": {
                        "entity_name": '<script>alert("x")</script>',
                        "description": '<b>quoted</b> & "q"',
                        "source_id": f"{hub_doc['id']}-chunk-000",
                        "file_path": hub_doc["file_source"],
                    },
                }
            ]
            fake.graph_edges = []
            escaped = client.get(f"{base}/graph")
            assert escaped.status_code == 200
            assert "LightRAG 返回的图被截断" in escaped.text
            assert "<script>alert" not in escaped.text
            assert "&lt;script&gt;alert" in escaped.text
            assert "<b>quoted</b>" not in escaped.text and "&lt;b&gt;quoted&lt;/b&gt;" in escaped.text

            # Expansion links stop at the page cap of 200 and say so.
            big_nodes = [
                {
                    "id": "node-hub",
                    "labels": [],
                    "properties": {
                        "entity_name": "A-hub",
                        "description": "hub",
                        "source_id": f"{hub_doc['id']}-chunk-000",
                        "file_path": hub_doc["file_source"],
                    },
                }
            ]
            big_edges = []
            for number in range(1, 206):
                node_id = f"node-leaf-{number:03d}"
                big_nodes.append(
                    {
                        "id": node_id,
                        "labels": [],
                        "properties": {
                            "entity_name": f"B-leaf-{number:03d}",
                            "description": "",
                            "source_id": f"{hub_doc['id']}-chunk-000",
                            "file_path": hub_doc["file_source"],
                        },
                    }
                )
                big_edges.append(
                    {
                        "source": "node-hub",
                        "target": node_id,
                        "properties": {
                            "description": f"many-edge-{number:03d}",
                            "source_id": f"{hub_doc['id']}-chunk-000",
                            "file_path": hub_doc["file_source"],
                        },
                    }
                )
            fake.graph_nodes = big_nodes
            fake.graph_edges = big_edges
            fake.graph_truncated = False
            capped_nodes = client.get(f"{base}/graph", params={"nodes": "200"})
            assert capped_nodes.status_code == 200, capped_nodes.text
            assert capped_nodes.text.count('class="graph-node"') == 200
            assert "最多显示前 200 个节点" in capped_nodes.text
            assert "nodes=205" not in capped_nodes.text and "nodes=210" not in capped_nodes.text
            capped_edges = client.get(
                f"{base}/graph", params={"nodes": "10", "node": "node-hub", "neighbors": "200"}
            )
            assert capped_edges.status_code == 200, capped_edges.text
            capped_hub = node_card(capped_edges.text, "node-hub")
            assert capped_hub.count('class="graph-edge"') == 200
            assert "最多显示前 200 个相邻节点" in capped_hub
            assert "neighbors=205" not in capped_edges.text and "neighbors=210" not in capped_edges.text

            # Bad page parameters and unknown networks answer as error pages.
            assert client.get(f"{base}/graph", params={"nodes": "abc"}).status_code == 422
            assert client.get(f"{base}/graph", params={"nodes": "²"}).status_code == 422
            assert client.get(f"/page/networks/{uuid4()}/graph").status_code == 404
    finally:
        fake.close()


# -- refusal: page forms refuse bad input and other sites --------------------------------


def test_network_pages_refuse_bad_input_and_cross_origin_requests(tmp_path, network_db):
    assert network_db.migrate() == [
        "0001_network",
        "0002_network_index",
        "0003_network_default_upload",
        "0004_network_source_pending",
        "0005_network_source_joined_via",
        "0006_network_source_approval",
        "0007_network_index_cleanup",
        "0008_network_source_rejection",
        "0009_incremental_submission",
        "0011_reinstated_admission",
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    fake = FakeLightRAG().start()
    root, runtime = tmp_path / "libraries", tmp_path / "runtime"
    try:
        with files_service(root, runtime) as client:
            service, _index = attach_network(client, network_db, fake)
            library = create_library(client, "personal", '<script>alert("lib")</script>')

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
            selected_page = client.get(f"/page/networks/{network_id}")
            assert "<script>alert" not in selected_page.text
            assert "&lt;script&gt;alert" in selected_page.text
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


# -- acceptance: removing a whole library from the management page (issue #465) ----------


def test_network_page_removes_ordinary_library_protects_default_and_shows_cleanup(tmp_path, network_db):
    assert network_db.migrate() == [
        "0001_network",
        "0002_network_index",
        "0003_network_default_upload",
        "0004_network_source_pending",
        "0005_network_source_joined_via",
        "0006_network_source_approval",
        "0007_network_index_cleanup",
        "0008_network_source_rejection",
        "0009_incremental_submission",
        "0011_reinstated_admission",
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    fake = FakeLightRAG().start()
    root, runtime = tmp_path / "libraries", tmp_path / "runtime"
    try:
        with files_service(root, runtime) as client:
            service, index = attach_network(client, network_db, fake)
            network = service.create_network("remove-net")
            base = f"/page/networks/{network['id']}"
            library_a = create_library(client, "removable-a", "解除库甲")
            library_b = create_library(client, "removable-b", "解除库乙")
            upload(client, library_a["id"], "a.md", "# A\n\nremove-token-a is here.\n")
            upload(client, library_b["id"], "b.md", "# B\n\nremove-token-b is here.\n")
            service.select_library(network["id"], library_a["id"])
            service.select_library(network["id"], library_b["id"])
            default = upload_through_page(client, network["id"], "d.md", b"# D\n\ndefault-token.\n")
            assert default.status_code == 303, default.text
            default_id = service.default_upload_library(network["id"])["library_id"]
            action, _form = form_of(client.get(base).text, f"{base}/rebuild")
            assert post(client, action, follow_redirects=False).status_code == 303
            page = client.get(base)
            assert "索引已就绪" in page.text
            assert 'class="badge default-upload">默认上传库</span>' in page.text
            assert "默认上传库，不能解除关联" in page.text
            remove_a = f"{base}/libraries/{library_a['id']}/remove"
            remove_b = f"{base}/libraries/{library_b['id']}/remove"
            assert f'href="{remove_a}"' in page.text
            assert f'href="{remove_b}"' in page.text
            assert f"{base}/libraries/{default_id}/remove" not in page.text

            # The default upload library is refused as a page and as a direct submission.
            refused = client.get(f"{base}/libraries/{default_id}/remove")
            assert refused.status_code == 409, refused.text
            assert "default-upload-library" in refused.text
            forged = post(client, f"{base}/libraries/{default_id}/remove")
            assert forged.status_code == 409, forged.text
            assert "default-upload-library" in forged.text
            assert {m["library_id"] for m in service.list_libraries(network["id"])} == {
                library_a["id"],
                library_b["id"],
                default_id,
            }
            assert fake.docs and all(doc["file_source"] not in fake.deleted for doc in fake.docs.values())

            # Opening the confirmation and cancelling changes nothing.
            confirm = client.get(remove_a)
            assert confirm.status_code == 200, confirm.text
            assert "不会删除个人库里的原件" in confirm.text
            assert "不影响其他知识网" in confirm.text
            assert f'action="{remove_a}"' in confirm.text
            assert "取消，回到知识网" in confirm.text
            assert library_a["id"] in [m["library_id"] for m in service.list_libraries(network["id"])]

            # A cross-site form is refused whole.
            cross = client.post(remove_a, data={"confirm": "yes"}, headers={"Sec-Fetch-Site": "cross-site"})
            assert cross.status_code == 403 and "cross-origin-request" in cross.text
            assert library_a["id"] in [m["library_id"] for m in service.list_libraries(network["id"])]

            # A wrong network is refused and removes nothing.
            wrong = post(
                client,
                f"/page/networks/{uuid4()}/libraries/{library_a['id']}/remove",
                data={"confirm": "yes"},
            )
            assert wrong.status_code == 404 and "network-not-found" in wrong.text

            # Removing library A through the confirm form cleans up its index copies.
            removed = post(client, remove_a, data={"confirm": "yes"}, follow_redirects=False)
            assert removed.status_code == 303, removed.text
            location = removed.headers["location"]
            assert f"removed={library_a['id']}" in location and "outcome=removed" in location
            assert library_a["id"] not in [m["library_id"] for m in service.list_libraries(network["id"])]
            assert service.list_mappings(network["id"], library_id=library_a["id"]) == []
            a_docs = {doc_id for doc_id, doc in fake.docs.items() if "remove-token-a" in doc["text"]}
            page = client.get(location)
            assert page.status_code == 200, page.text
            assert "已解除关联：解除库甲" in page.text
            assert "清理完成" in page.text
            assert re.search(r"已清理 \d+/\d+，耗时合计 \d+ ms", page.text)
            assert set(a_docs) <= set(fake.deleted)
            assert all(doc_id not in fake.docs for doc_id in a_docs)
            assert "重试未清理的项" not in page.text
            # The network without a default-protected change stays usable: the index is not
            # shown as unavailable while its documents are being cleaned up.
            assert "索引已就绪" in page.text
            assert "index-paused" not in page.text
            # The other ordinary library and the default library keep working.
            assert "解除库乙" in page.text
            assert f'href="/page/libraries/{default_id}"' in page.text

            # A library with failing cleanup shows the failed items and a retry form.
            fake.fail_delete = True
            removed_b = post(client, remove_b, data={"confirm": "yes"}, follow_redirects=False)
            assert removed_b.status_code == 303, removed_b.text
            page = client.get(removed_b.headers["location"])
            assert page.status_code == 200, page.text
            assert "清理失败" in page.text and "重试未清理的项" in page.text
            assert "已解除关联：解除库乙" in page.text
            assert library_b["id"] not in [m["library_id"] for m in service.list_libraries(network["id"])]
            failed = index.removed_library_cleanup(network["id"], library_b["id"])
            assert failed and all(one["deleted_at"] is None for one in failed)
            assert all(one["cleanup_error"] for one in failed)
            # A refresh shows the same recorded state, with durations.
            again = client.get(base, params={"removed": library_b["id"]})
            assert "清理失败" in again.text

            fake.fail_delete = False
            retry_action, retry_form = form_of(page.text, f"{base}/cleanup")
            assert hidden(retry_form, "library_id") == library_b["id"]
            retried = post(client, retry_action, data={"library_id": library_b["id"]}, follow_redirects=False)
            assert retried.status_code == 303, retried.text
            page = client.get(retried.headers["location"])
            assert "清理完成" in page.text
            assert "重试未清理的项" not in page.text
            assert all(
                one["deleted_at"] is not None
                for one in index.removed_library_cleanup(network["id"], library_b["id"])
            )

            # Repeating the removal of an already removed library changes nothing; the page
            # shows the recorded cleanup state of the earlier removal again.
            repeat = post(client, remove_a, data={"confirm": "yes"}, follow_redirects=False)
            assert repeat.status_code == 303, repeat.text
            assert "outcome=none" in repeat.headers["location"]
            page = client.get(repeat.headers["location"])
            assert "已解除关联：解除库甲" in page.text
            assert "清理完成" in page.text
            assert {m["library_id"] for m in service.list_libraries(network["id"])} == {default_id}

            # An unknown library id in the query shows no removal section.
            assert "已解除关联" not in client.get(base, params={"removed": str(uuid4())}).text

        # A network without a default upload library renders an empty network after its last
        # ordinary library is removed.
        with files_service(root, runtime) as client:
            service, index = attach_network(client, network_db, fake)
            empty_net = service.create_network("empty-after-remove")
            only = create_library(client, "only", "唯一库")
            upload(client, only["id"], "only.md", "# Only\n\nonly-token stays.\n")
            service.select_library(empty_net["id"], only["id"])
            base = f"/page/networks/{empty_net['id']}"
            action, _form = form_of(client.get(base).text, f"{base}/rebuild")
            assert post(client, action, follow_redirects=False).status_code == 303
            removed = post(
                client,
                f"{base}/libraries/{only['id']}/remove",
                data={"confirm": "yes"},
                follow_redirects=False,
            )
            assert removed.status_code == 303, removed.text
            page = client.get(removed.headers["location"])
            assert page.status_code == 200, page.text
            assert service.list_libraries(empty_net["id"]) == []
            assert "还没有选库。" in page.text
            # The empty network is said as empty, not as a failed build or a cleanup error.
            assert "上次重建失败" not in page.text
            assert "index-paused" not in page.text
    finally:
        fake.close()


def test_network_page_deletes_with_confirmation_and_reports_cleanup(tmp_path, network_db):
    """Deleting a network (issue #487): opening, refreshing or cancelling the confirmation never
    deletes; the server demands confirm=yes and the submitted id itself, so a missing confirm,
    a replay or a stale form deletes nothing; the list page states the pending cleanup only
    from the persistent record, never from the query, and never shows a live network as
    deleted; a plain revisit without any query lists the same pending record and drains it
    item by item; a retry names the deleted network's id, generation and key exactly and
    anything else processes nothing; the only elapsed_ms shown comes from the just-run call,
    named by a one-shot token, never from the URL."""
    assert network_db.migrate() == [
        "0001_network",
        "0002_network_index",
        "0003_network_default_upload",
        "0004_network_source_pending",
        "0005_network_source_joined_via",
        "0006_network_source_approval",
        "0007_network_index_cleanup",
        "0008_network_source_rejection",
        "0009_incremental_submission",
        "0011_reinstated_admission",
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    fake = FakeLightRAG().start()
    root, runtime = tmp_path / "libraries", tmp_path / "runtime"
    try:
        with files_service(root, runtime) as client:
            service, index = attach_network(client, network_db, fake)
            network = service.create_network("doomed-net")
            network_id = network["id"]
            base = f"/page/networks/{network_id}"
            library = create_library(client, "doomed-a", "删除库甲")
            upload(client, library["id"], "a.md", "# A\n\ndelete-token-a is here.\n")
            service.select_library(network_id, library["id"])
            default = upload_through_page(client, network_id, "d.md", b"# D\n\ndelete-default.\n")
            assert default.status_code == 303, default.text
            action, _form = form_of(client.get(base).text, f"{base}/rebuild")
            assert post(client, action, follow_redirects=False).status_code == 303
            assert network_id in client.get("/page/networks").text
            assert fake.docs

            # Opening the confirmation changes nothing.
            delete_url = f"{base}/delete"
            confirm = client.get(delete_url)
            assert confirm.status_code == 200, confirm.text
            assert "删除知识网：doomed-net" in confirm.text
            assert "删除不可恢复" in confirm.text
            assert "新建同名知识网不会承接它的历史" in confirm.text
            assert "个人库里的原件全部保留" in confirm.text
            assert "待审件会在个人库自动生效" in confirm.text
            assert "删除库甲" in confirm.text
            assert hidden(confirm.text, "network_id") == network_id
            assert "取消，回到知识网" in confirm.text
            assert service.get_network(network_id)["id"] == network_id
            assert fake.docs and all(doc["file_source"] not in fake.deleted for doc in fake.docs.values())

            # Refreshing the confirmation and cancelling change nothing either.
            assert client.get(delete_url).status_code == 200
            assert service.get_network(network_id)["id"] == network_id

            # A cross-site form is refused whole.
            cross = post(
                client,
                delete_url,
                data={"network_id": network_id, "confirm": "yes"},
                headers={"Sec-Fetch-Site": "cross-site"},
            )
            assert cross.status_code == 403 and "cross-origin-request" in cross.text
            assert service.get_network(network_id)["id"] == network_id

            # A form that names another id than the URL is refused before anything runs.
            mismatched = post(client, delete_url, data={"network_id": str(uuid4()), "confirm": "yes"})
            assert mismatched.status_code == 422, mismatched.text
            assert service.get_network(network_id)["id"] == network_id

            # The server demands confirm=yes itself: a missing or other value is refused
            # with no change at all, not just by the browser's checkbox.
            for data in ({"network_id": network_id}, {"network_id": network_id, "confirm": "no"}):
                refused = post(client, delete_url, data=data)
                assert refused.status_code == 422, refused.text
                assert "invalid-input" in refused.text
                assert service.get_network(network_id)["id"] == network_id
                assert fake.docs and all(doc["file_source"] not in fake.deleted for doc in fake.docs.values())

            # The submitted delete removes the network and runs the recorded cleanup. Its
            # redirect carries an opaque token that names this call's trusted outcome; the
            # first follow-up shows that elapsed_ms once, a refresh of the same URL nothing.
            deleted = post(
                client,
                delete_url,
                data={"network_id": network_id, "confirm": "yes"},
                follow_redirects=False,
            )
            assert deleted.status_code == 303, deleted.text
            location = deleted.headers["location"]
            assert f"deleted={network_id}" in location and "run=" in location
            assert "ran=" not in location and "elapsed=" not in location
            page = client.get(location)
            assert page.status_code == 200, page.text
            assert "已删除知识网的清理状态" in page.text
            run_line = re.search(r"本次清理处理了 (\d+) 项，耗时合计 (\d+) ms", page.text)
            assert run_line and int(run_line.group(1)) > 0 and int(run_line.group(2)) > 0
            assert "删除已提交" not in page.text
            # The token was consumed: the same URL now shows nothing, and the deletion itself
            # is proven by the network being gone everywhere.
            page = client.get(location)
            assert "已删除知识网的清理状态" not in page.text
            assert service.list_networks() == []
            gone = client.get(base)
            assert gone.status_code == 404 and "network-not-found" in gone.text
            home = client.get("/", params={"network": network_id})
            assert home.status_code == 200 and "已为检索预选知识网" not in home.text
            assert not fake.docs
            assert index.pending_cleanup(network_id) == []

            # The same-named network that is recreated afterwards is a different network, and
            # a replayed or stale submission of the old form cannot delete it. A live network
            # is never shown as deleted, whatever the query says.
            again = service.create_network("doomed-net")
            assert again["id"] != network_id
            replay = post(
                client,
                delete_url,
                data={"network_id": network_id, "confirm": "yes"},
            )
            assert replay.status_code == 404 and "network-not-found" in replay.text
            assert service.get_network(again["id"])["id"] == again["id"]
            assert client.get(f"/page/networks/{uuid4()}/delete").status_code == 404
            for params in (
                {"deleted": again["id"]},
                {"deleted": again["id"], "run": "0" * 32},
                {"deleted": str(uuid4())},
                {"run": "0" * 32},
            ):
                forged = client.get("/page/networks", params=params)
                assert forged.status_code == 200 and "已删除知识网的清理状态" not in forged.text

            # A failing cleanup keeps the failed items, their reasons and the retry entries on
            # the list page even on a plain revisit without any query parameter, straight from
            # the persistent record; the network row is already gone.
            fake.fail_delete = True
            doomed = service.create_network("doomed-net-2")
            doomed_id = doomed["id"]
            doomed_base = f"/page/networks/{doomed_id}"
            doomed_library = create_library(client, "doomed-b", "删除库乙")
            upload(client, doomed_library["id"], "b.md", "# B\n\ndelete-token-b is here.\n")
            service.select_library(doomed_id, doomed_library["id"])
            action, _form = form_of(client.get(doomed_base).text, f"{doomed_base}/rebuild")
            assert post(client, action, follow_redirects=False).status_code == 303
            deleted = post(
                client,
                f"{doomed_base}/delete",
                data={"network_id": doomed_id, "confirm": "yes"},
                follow_redirects=False,
            )
            assert deleted.status_code == 303, deleted.text
            page = client.get(deleted.headers["location"])
            assert page.status_code == 200, page.text
            assert "已删除知识网的清理状态" in page.text
            assert "本次清理处理了" in page.text and "耗时合计" in page.text
            pending = index.pending_cleanup(doomed_id)
            assert pending and all(one["cleanup_error"] for one in pending)

            # A plain revisit — no query at all — lists the same record again.
            plain = client.get("/page/networks")
            assert "已删除知识网的清理状态" in plain.text
            assert "本次清理" not in plain.text  # the run line was one-shot
            assert "清理失败" in plain.text and "剩余待清理" in plain.text
            assert f"剩余待清理 {len(pending)} 项" in plain.text
            assert plain.text.count("重试这一项") == len(pending)

            # A retry that does not name a recorded item exactly is refused whole: a stale or
            # forged generation or key processes nothing, not even the other pending rows.
            fake.fail_delete = False
            retry_form = re.search(
                r'<form method="post" action="(/page/networks/deleted/[^"]*)/cleanup" class="form">'
                r'.*?name="generation" value="([^"]*)".*?name="item_key" value="([^"]*)"',
                plain.text,
                re.S,
            )
            assert retry_form, plain.text
            retry_url = f"{retry_form.group(1)}/cleanup"
            generation, item_key = retry_form.group(2), retry_form.group(3)
            deleted_before = set(fake.deleted)
            for data in ({}, {"generation": generation}, {"item_key": item_key}):
                wrong = post(client, retry_url, data=data)
                assert wrong.status_code == 422, (data, wrong.text)
                assert "invalid-input" in wrong.text
            for data in (
                {"generation": str(int(generation) + 1), "item_key": item_key},
                {"generation": generation, "item_key": "forged-key"},
            ):
                wrong = post(client, retry_url, data=data)
                assert wrong.status_code == 404, (data, wrong.text)
                assert "cleanup-item-not-found" in wrong.text
            live_target = post(
                client,
                f"/page/networks/deleted/{again['id']}/cleanup",
                data={"generation": generation, "item_key": item_key},
            )
            assert live_target.status_code == 409 and "network-not-deleted" in live_target.text
            assert index.pending_cleanup(doomed_id) == pending
            assert set(fake.deleted) == deleted_before

            # Retrying the named items one by one drains the record: the plain list page shows
            # the remaining count go down to zero and then the section disappear; the first
            # response after each retry states that one call's trusted elapsed_ms, once.
            left = list(pending)
            while left:
                plain = client.get("/page/networks")
                form = re.search(
                    r'<form method="post" action="(/page/networks/deleted/[^"]*)/cleanup" class="form">'
                    r'.*?name="generation" value="([^"]*)".*?name="item_key" value="([^"]*)"',
                    plain.text,
                    re.S,
                )
                assert form, (len(left), plain.text)
                retried = post(
                    client,
                    f"{form.group(1)}/cleanup",
                    data={"generation": form.group(2), "item_key": form.group(3)},
                    follow_redirects=False,
                )
                assert retried.status_code == 303, retried.text
                assert "ran=" not in retried.headers["location"]
                assert f"deleted={doomed_id}" in retried.headers["location"]
                first = client.get(retried.headers["location"])
                run_line = re.search(r"本次清理处理了 1 项，耗时合计 (\d+) ms", first.text)
                assert run_line and int(run_line.group(1)) > 0
                assert "本次清理" not in client.get(retried.headers["location"]).text
                left = [
                    one
                    for one in left
                    if not (str(one["generation"]) == form.group(2) and one["item_key"] == form.group(3))
                ]
                plain = client.get("/page/networks")
                if left:
                    assert f"剩余待清理 {len(left)} 项" in plain.text
                else:
                    assert "已删除知识网的清理状态" not in plain.text
            assert index.pending_cleanup(doomed_id) == []
            assert set(fake.deleted) - deleted_before
            # The recreated network and its cleanup record were untouched by those retries.
            assert index.pending_cleanup(network_id) == []
    finally:
        fake.close()


def test_graph_page_shows_entity_type_instead_of_a_repeated_node_name_label(tmp_path, network_db):
    assert network_db.migrate() == [
        "0001_network",
        "0002_network_index",
        "0003_network_default_upload",
        "0004_network_source_pending",
        "0005_network_source_joined_via",
        "0006_network_source_approval",
        "0007_network_index_cleanup",
        "0008_network_source_rejection",
        "0009_incremental_submission",
        "0011_reinstated_admission",
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    fake = FakeLightRAG().start()
    root, runtime = tmp_path / "libraries", tmp_path / "runtime"
    try:
        with files_service(root, runtime) as client:
            service, _index = attach_network(client, network_db, fake)
            library = create_library(client, "labels", "标签库")
            upload(client, library["id"], "note.md", "# Note\n\nlabel-token appears here.\n")
            network = service.create_network("labels-net")
            service.select_library(network["id"], library["id"])
            base = f"/page/networks/{network['id']}"
            page = client.get(base)
            action, _form = form_of(page.text, f"{base}/rebuild")
            assert post(client, action, follow_redirects=False).status_code == 303
            doc = next(iter(fake.docs.values()))

            def node(node_id, labels, entity_type=None):
                properties = {
                    "description": f"{node_id} description",
                    "source_id": f"{doc['id']}-chunk-000",
                    "file_path": doc["file_source"],
                }
                if entity_type is not None:
                    properties["entity_type"] = entity_type
                return {"id": node_id, "labels": labels, "properties": properties}

            fake.graph_nodes = [
                node("蓝鲸计划", ["蓝鲸计划"], entity_type="event"),
                node("multi", ["multi", "organization"], entity_type="event"),
                node("untyped", [], entity_type=None),
            ]
            fake.graph_edges = []
            graph = client.get(f"{base}/graph")
            assert graph.status_code == 200, graph.text

            # The title keeps the entity name; the badge shows its type instead of repeating it.
            named = node_card(graph.text, "蓝鲸计划")
            assert "<h3>蓝鲸计划</h3>" in named
            assert '<span class="badge label">event</span>' in named
            assert '<span class="badge label">蓝鲸计划</span>' not in named

            # Labels that differ from the name are kept, even alongside one that repeats it.
            multi = node_card(graph.text, "multi")
            assert '<span class="badge label">organization</span>' in multi
            assert '<span class="badge label">multi</span>' not in multi

            # Empty labels under a node without an entity type stay without a badge.
            untyped = node_card(graph.text, "untyped")
            assert 'class="badge label"' not in untyped
    finally:
        fake.close()


def test_graph_page_joins_sep_text_and_keeps_sep_source_paths(tmp_path, network_db):
    assert network_db.migrate() == [
        "0001_network",
        "0002_network_index",
        "0003_network_default_upload",
        "0004_network_source_pending",
        "0005_network_source_joined_via",
        "0006_network_source_approval",
        "0007_network_index_cleanup",
        "0008_network_source_rejection",
        "0009_incremental_submission",
        "0011_reinstated_admission",
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    fake = FakeLightRAG().start()
    root, runtime = tmp_path / "libraries", tmp_path / "runtime"
    try:
        with files_service(root, runtime) as client:
            service, _index = attach_network(client, network_db, fake)
            library = create_library(client, "sep", "分隔符库")
            upload(client, library["id"], "note-one.md", "# One\n\nsep-token-one appears here.\n")
            upload(client, library["id"], "note-two.md", "# Two\n\nsep-token-two appears here.\n")
            network = service.create_network("sep-net")
            service.select_library(network["id"], library["id"])
            base = f"/page/networks/{network['id']}"
            page = client.get(base)
            action, _form = form_of(page.text, f"{base}/rebuild")
            assert post(client, action, follow_redirects=False).status_code == 303
            first, second = sorted(fake.docs.values(), key=lambda doc: doc["file_source"])

            fake.graph_nodes = [
                {
                    "id": "na",
                    "labels": [],
                    "properties": {
                        "entity_name": "A-node",
                        "description": "first part<SEP>second part",
                        "file_path": f"{first['file_source']}<SEP>{second['file_source']}",
                    },
                },
                {
                    "id": "nb",
                    "labels": [],
                    "properties": {
                        "entity_name": "B-node",
                        "description": "single description",
                        "source_id": f"{second['id']}-chunk-000",
                        "file_path": second["file_source"],
                    },
                },
            ]
            fake.graph_edges = [
                {
                    "source": "na",
                    "target": "nb",
                    "properties": {
                        "description": "left relation<SEP>right relation",
                        "keywords": "ignored<SEP>value",
                        "source_id": f"{first['id']}-chunk-000",
                        "file_path": first["file_source"],
                    },
                },
                {
                    "source": "na",
                    "target": "nb",
                    "properties": {
                        "description": "",
                        "keywords": "key one<SEP>key two",
                        "source_id": f"{second['id']}-chunk-000",
                        "file_path": second["file_source"],
                    },
                },
            ]
            graph = client.get(f"{base}/graph")
            assert graph.status_code == 200, graph.text
            assert "&lt;SEP&gt;" not in graph.text and "<SEP>" not in graph.text

            card = node_card(graph.text, "na")
            assert "first part；second part" in card
            # Both documents still come from the <SEP>-joined file_path.
            assert "note-one.md" in card and "note-two.md" in card
            assert "left relation；right relation" in card
            assert "key one；key two" in card

            assert "single description" in node_card(graph.text, "nb")
    finally:
        fake.close()


# -- graph assembly: the real LightRAG response shapes ------------------------------------


def test_graph_assembly_understands_sep_lists_source_ids_and_filters_untrusted():
    def document(name, *, kind="raw", library_id="lib-1", source_id=None):
        return {
            "status": "processed",
            "deleted_at": None,
            "file_source": f"fs-{name}",
            "document_id": f"doc-{name}",
            "kind": kind,
            "library_id": library_id,
            "source_id": source_id if source_id is not None else name,
            "path": f"raw/{name}.md",
        }

    documents = [document("one"), document("two"), document("pending")]
    mappings = [
        {"library_id": "lib-1", "source_id": "one", "path": "raw/one.md", "status": "approved"},
        {"library_id": "lib-1", "source_id": "two", "path": "raw/two.md", "status": "approved"},
        {"library_id": "lib-1", "source_id": "pending", "path": "raw/pending.md", "status": "pending"},
    ]
    payload = {
        "nodes": [
            {
                "id": "n1",
                "labels": [],
                "properties": {
                    "entity_name": "Multi",
                    "entity_type": "topic",
                    "file_path": "fs-one<SEP>fs-two",
                },
            },
            {
                "id": "n2",
                "labels": ["concept"],
                "properties": {
                    "entity_name": "List",
                    "file_path": ["fs-two"],
                    "source_id": "doc-two-chunk-000",
                },
            },
            {
                "id": "n3",
                "labels": [],
                "properties": {
                    "entity_name": "Chunks",
                    "source_id": ["doc-one-chunk-000<SEP>doc-two-chunk-000"],
                },
            },
            {
                "id": "n4",
                "labels": [],
                "properties": {"entity_name": "Pending", "file_path": "fs-pending"},
            },
            {
                "id": "n5",
                "labels": [],
                "properties": {"entity_name": "Rogue", "file_path": "fs-unknown"},
            },
        ],
        "edges": [
            {"source": "n1", "target": "n2", "properties": {"description": "fallback edge"}},
            {"source": "n1", "target": "n4", "properties": {"description": "to pending"}},
            {
                "source": "n1",
                "target": "n2",
                "properties": {"description": "chunk source edge", "source_id": "doc-one-chunk-000"},
            },
            {
                "source": "n1",
                "target": "n2",
                "properties": {"description": "doc source edge", "source_id": "doc-two"},
            },
            {
                "source": "n1",
                "target": "n2",
                "properties": {"description": "file source edge", "file_path": "fs-two"},
            },
            {
                "source": "n1",
                "target": "n2",
                "properties": {"description": "multi source edge", "file_path": "fs-one<SEP>fs-two"},
            },
            {
                "source": "n1",
                "target": "n2",
                "properties": {"description": "pending source edge", "file_path": "fs-pending"},
            },
        ],
        "truncated": True,
    }
    graph = assemble_graph(documents, mappings, payload)
    nodes = {node["id"]: node for node in graph["nodes"]}
    assert set(nodes) == {"n1", "n2", "n3"}
    assert [source["path"] for source in nodes["n1"]["sources"]] == ["raw/one.md", "raw/two.md"]
    assert nodes["n1"]["labels"] == ["topic"] and nodes["n1"]["name"] == "Multi"
    assert nodes["n2"]["labels"] == ["concept"] and len(nodes["n2"]["sources"]) == 1
    assert len(nodes["n3"]["sources"]) == 2
    incident = graph["adjacency"]["n1"]
    assert [edge["description"] for edge in incident] == [
        "chunk source edge",
        "doc source edge",
        "file source edge",
        "multi source edge",
    ]
    by_description = {edge["description"]: edge for edge in incident}
    assert [source["path"] for source in by_description["chunk source edge"]["sources"]] == ["raw/one.md"]
    assert [source["path"] for source in by_description["doc source edge"]["sources"]] == ["raw/two.md"]
    assert [source["path"] for source in by_description["file source edge"]["sources"]] == ["raw/two.md"]
    assert [source["path"] for source in by_description["multi source edge"]["sources"]] == [
        "raw/one.md",
        "raw/two.md",
    ]
    assert [edge["description"] for edge in graph["adjacency"]["n2"]] == [
        edge["description"] for edge in incident
    ]
    assert graph["adjacency"]["n3"] == []
    assert graph["truncated"] is True


def test_graph_assembly_drops_edges_without_their_own_approved_provenance():
    def document(name):
        return {
            "status": "processed",
            "deleted_at": None,
            "file_source": f"fs-{name}",
            "document_id": f"doc-{name}",
            "kind": "raw",
            "library_id": "lib-1",
            "source_id": name,
            "path": f"raw/{name}.md",
        }

    documents = [document("a"), document("b"), document("pending")]
    mappings = [
        {"library_id": "lib-1", "source_id": "a", "path": "raw/a.md", "status": "approved"},
        {"library_id": "lib-1", "source_id": "b", "path": "raw/b.md", "status": "approved"},
        {"library_id": "lib-1", "source_id": "pending", "path": "raw/pending.md", "status": "pending"},
    ]
    payload = {
        "nodes": [
            {"id": "na", "labels": [], "properties": {"entity_name": "A", "file_path": "fs-a"}},
            {"id": "nb", "labels": [], "properties": {"entity_name": "B", "file_path": "fs-b"}},
        ],
        "edges": [
            # Another network's documents are not part of this build or its approved sources.
            {
                "source": "na",
                "target": "nb",
                "properties": {
                    "description": "other net path",
                    "file_path": "fs-other-net",
                    "source_id": "doc-other-net-chunk-000",
                },
            },
            # A relation with no own provenance must not borrow its endpoints' sources.
            {"source": "na", "target": "nb", "properties": {"description": "no provenance"}},
            # A current-build document without an approved mapping is not an approved source.
            {
                "source": "na",
                "target": "nb",
                "properties": {"description": "pending provenance", "file_path": "fs-pending"},
            },
        ],
        "truncated": False,
    }
    graph = assemble_graph(documents, mappings, payload)
    assert {node["id"] for node in graph["nodes"]} == {"na", "nb"}
    assert graph["adjacency"] == {"na": [], "nb": []}


def test_graph_assembly_rejects_mixed_items_with_any_untrusted_or_unresolved_segment():
    def document(name):
        return {
            "status": "processed",
            "deleted_at": None,
            "file_source": f"fs-{name}",
            "document_id": f"doc-{name}",
            "kind": "raw",
            "library_id": "lib-1",
            "source_id": name,
            "path": f"raw/{name}.md",
        }

    documents = [document("a"), document("b"), document("pending"), document("changed")]
    mappings = [
        {"library_id": "lib-1", "source_id": "a", "path": "raw/a.md", "status": "approved"},
        {"library_id": "lib-1", "source_id": "b", "path": "raw/b.md", "status": "approved"},
        {"library_id": "lib-1", "source_id": "pending", "path": "raw/pending.md", "status": "pending"},
        # The approved mapping's path no longer matches the current-build document.
        {"library_id": "lib-1", "source_id": "changed", "path": "raw/old-changed.md", "status": "approved"},
    ]
    unknown_path = "stellatopia-item-000000000000000000000000-g1"
    old_path = "stellatopia-item-111111111111111111111111-g0"
    payload = {
        "nodes": [
            {
                "id": "ok",
                "labels": [],
                "properties": {
                    "entity_name": "TrustedNode",
                    "file_path": "fs-a<SEP>fs-b",
                    "source_id": "doc-a-chunk-000<SEP>doc-b-chunk-000",
                },
            },
            {
                "id": "chunk",
                "labels": [],
                "properties": {"entity_name": "ChunkNode", "source_id": "doc-b-chunk-000"},
            },
            {
                "id": "mixed-unknown",
                "labels": [],
                "properties": {
                    "entity_name": "LeakedUnknown",
                    "description": "leaked-unknown-node",
                    "file_path": f"fs-a<SEP>{unknown_path}",
                },
            },
            {
                "id": "mixed-pending",
                "labels": [],
                "properties": {
                    "entity_name": "LeakedPending",
                    "description": "leaked-pending-node",
                    "file_path": "fs-a<SEP>fs-pending",
                },
            },
            {
                "id": "mixed-old",
                "labels": [],
                "properties": {
                    "entity_name": "LeakedOld",
                    "description": "leaked-old-node",
                    "file_path": f"fs-a<SEP>{old_path}",
                },
            },
            {
                "id": "mixed-changed",
                "labels": [],
                "properties": {
                    "entity_name": "LeakedChanged",
                    "description": "leaked-changed-node",
                    "file_path": "fs-a<SEP>fs-changed",
                },
            },
            {
                "id": "mixed-chunk",
                "labels": [],
                "properties": {
                    "entity_name": "LeakedChunk",
                    "description": "leaked-chunk-node",
                    "source_id": "doc-a-chunk-000<SEP>doc-unknown-chunk-000",
                },
            },
        ],
        "edges": [
            {
                "source": "ok",
                "target": "chunk",
                "properties": {
                    "description": "trusted relation",
                    "file_path": "fs-a<SEP>fs-b",
                    "source_id": "doc-a-chunk-000<SEP>doc-b-chunk-000",
                },
            },
            {
                "source": "ok",
                "target": "chunk",
                "properties": {
                    "description": "leaked-unknown-edge",
                    "file_path": f"fs-a<SEP>{unknown_path}",
                },
            },
            {
                "source": "ok",
                "target": "chunk",
                "properties": {
                    "description": "leaked-pending-edge",
                    "file_path": "fs-a<SEP>fs-pending",
                },
            },
            {
                "source": "ok",
                "target": "chunk",
                "properties": {
                    "description": "leaked-old-edge",
                    "file_path": f"fs-a<SEP>{old_path}",
                },
            },
            {
                "source": "ok",
                "target": "chunk",
                "properties": {
                    "description": "leaked-changed-edge",
                    "file_path": "fs-a<SEP>fs-changed",
                },
            },
            {
                "source": "ok",
                "target": "chunk",
                "properties": {
                    "description": "leaked-chunk-edge",
                    "source_id": "doc-a-chunk-000<SEP>doc-unknown-chunk-000",
                },
            },
            {
                "source": "ok",
                "target": "mixed-unknown",
                "properties": {"description": "leaked-dead-end-edge", "file_path": "fs-a"},
            },
        ],
        "truncated": False,
    }
    graph = assemble_graph(documents, mappings, payload)
    leaked = [node["description"] for node in graph["nodes"] if "leaked" in node["description"]]
    leaked.extend(
        edge["description"]
        for edges in graph["adjacency"].values()
        for edge in edges
        if "leaked" in edge["description"]
    )
    assert leaked == []
    nodes = {node["id"]: node for node in graph["nodes"]}
    assert set(nodes) == {"ok", "chunk"}
    assert [source["path"] for source in nodes["ok"]["sources"]] == ["raw/a.md", "raw/b.md"]
    assert [source["path"] for source in nodes["chunk"]["sources"]] == ["raw/b.md"]
    assert [edge["description"] for edge in graph["adjacency"]["ok"]] == ["trusted relation"]
    assert [edge["description"] for edge in graph["adjacency"]["chunk"]] == ["trusted relation"]
    assert [source["path"] for source in graph["adjacency"]["chunk"][0]["sources"]] == [
        "raw/a.md",
        "raw/b.md",
    ]


def test_graph_assembly_rejects_mixed_source_lists_with_any_bad_segment():
    def document(name):
        return {
            "status": "processed",
            "deleted_at": None,
            "file_source": f"fs-{name}",
            "document_id": f"doc-{name}",
            "kind": "raw",
            "library_id": "lib-1",
            "source_id": name,
            "path": f"raw/{name}.md",
        }

    documents = [document("a"), document("b"), document("pending")]
    mappings = [
        {"library_id": "lib-1", "source_id": "a", "path": "raw/a.md", "status": "approved"},
        {"library_id": "lib-1", "source_id": "b", "path": "raw/b.md", "status": "approved"},
        {"library_id": "lib-1", "source_id": "pending", "path": "raw/pending.md", "status": "pending"},
    ]
    unknown_path = "stellatopia-item-000000000000000000000000-g1"
    old_path = "stellatopia-item-111111111111111111111111-g0"
    payload = {
        "nodes": [
            {
                "id": "ok",
                "labels": [],
                "properties": {
                    "entity_name": "TrustedList",
                    "file_path": ["fs-a", "fs-b"],
                    "source_id": ["doc-a-chunk-000<SEP>doc-b-chunk-000"],
                },
            },
            {
                "id": "ids",
                "labels": [],
                "properties": {
                    "entity_name": "IdList",
                    "source_id": ["doc-a-chunk-000", "doc-b"],
                },
            },
            {
                "id": "mixed-unknown",
                "labels": [],
                "properties": {
                    "entity_name": "LeakedListUnknown",
                    "description": "leaked-list-unknown-node",
                    "file_path": ["fs-a", unknown_path],
                },
            },
            {
                "id": "mixed-pending",
                "labels": [],
                "properties": {
                    "entity_name": "LeakedListPending",
                    "description": "leaked-list-pending-node",
                    "file_path": ["fs-a", "fs-pending"],
                },
            },
            {
                "id": "mixed-old",
                "labels": [],
                "properties": {
                    "entity_name": "LeakedListOld",
                    "description": "leaked-list-old-node",
                    "file_path": ["fs-a", old_path],
                },
            },
            {
                "id": "mixed-chunk",
                "labels": [],
                "properties": {
                    "entity_name": "LeakedListChunk",
                    "description": "leaked-list-chunk-node",
                    "source_id": ["doc-a-chunk-000", "doc-unknown-chunk-000"],
                },
            },
        ],
        "edges": [
            {
                "source": "ok",
                "target": "ids",
                "properties": {
                    "description": "trusted list relation",
                    "file_path": ["fs-a", "fs-b"],
                    "source_id": ["doc-a-chunk-000", "doc-b-chunk-000"],
                },
            },
            {
                "source": "ok",
                "target": "ids",
                "properties": {
                    "description": "leaked-list-unknown-edge",
                    "file_path": ["fs-a", unknown_path],
                },
            },
            {
                "source": "ok",
                "target": "ids",
                "properties": {
                    "description": "leaked-list-pending-edge",
                    "source_id": ["doc-a-chunk-000", "doc-pending-chunk-000"],
                },
            },
            {
                "source": "ok",
                "target": "ids",
                "properties": {
                    "description": "leaked-list-old-edge",
                    "source_id": ["doc-a-chunk-000", "doc-old-chunk-000"],
                },
            },
            {
                "source": "ok",
                "target": "mixed-unknown",
                "properties": {
                    "description": "leaked-list-dead-end-edge",
                    "file_path": ["fs-a", "fs-b"],
                },
            },
        ],
        "truncated": False,
    }
    graph = assemble_graph(documents, mappings, payload)
    leaked = [node["description"] for node in graph["nodes"] if "leaked" in node["description"]]
    leaked.extend(
        edge["description"]
        for edges in graph["adjacency"].values()
        for edge in edges
        if "leaked" in edge["description"]
    )
    assert leaked == []
    nodes = {node["id"]: node for node in graph["nodes"]}
    assert set(nodes) == {"ok", "ids"}
    assert [source["path"] for source in nodes["ok"]["sources"]] == ["raw/a.md", "raw/b.md"]
    assert [source["path"] for source in nodes["ids"]["sources"]] == ["raw/a.md", "raw/b.md"]
    assert [edge["description"] for edge in graph["adjacency"]["ok"]] == ["trusted list relation"]
    assert [edge["description"] for edge in graph["adjacency"]["ids"]] == ["trusted list relation"]


def test_graph_assembly_drops_items_the_library_no_longer_backs():
    def document(name):
        return {
            "status": "processed",
            "deleted_at": None,
            "file_source": f"fs-{name}",
            "document_id": f"doc-{name}",
            "kind": "raw",
            "library_id": "lib-1",
            "source_id": name,
            "path": f"raw/{name}.md",
        }

    documents = [document("a"), document("b")]
    mappings = [
        {"library_id": "lib-1", "source_id": "a", "path": "raw/a.md", "status": "approved"},
        {"library_id": "lib-1", "source_id": "b", "path": "raw/b.md", "status": "approved"},
    ]
    payload = {
        "nodes": [
            {"id": "na", "labels": [], "properties": {"entity_name": "A", "file_path": "fs-a"}},
            {"id": "nb", "labels": [], "properties": {"entity_name": "B", "file_path": "fs-b"}},
            {"id": "nc", "labels": [], "properties": {"entity_name": "C", "file_path": "fs-b"}},
        ],
        "edges": [
            # The mixed description is dropped whole, never trimmed to its surviving part.
            {
                "source": "na",
                "target": "nb",
                "properties": {
                    "description": "stale mixed edge",
                    "file_path": "fs-a<SEP>fs-b",
                },
            },
            {"source": "nb", "target": "nc", "properties": {"description": "live edge", "file_path": "fs-b"}},
        ],
        "truncated": False,
    }
    calls = []

    def verify(file_source):
        calls.append(file_source)
        return file_source != "fs-a"

    graph = assemble_graph(documents, mappings, payload, verify=verify)
    assert {node["id"] for node in graph["nodes"]} == {"nb", "nc"}
    assert [edge["description"] for edge in graph["adjacency"]["nb"]] == ["live edge"]
    assert [edge["description"] for edge in graph["adjacency"]["nc"]] == ["live edge"]
    # Every occurrence is checked; the request-wide reuse lives in the verifier it is given.
    assert calls == ["fs-a", "fs-b", "fs-b", "fs-b"]
    # Without a verifier the assembly stays as it was.
    assert {node["id"] for node in assemble_graph(documents, mappings, payload)["nodes"]} == {
        "na",
        "nb",
        "nc",
    }


def test_graph_page_real_response_hides_mixed_untrusted_segments_and_keeps_valid_ones(tmp_path, network_db):
    assert network_db.migrate() == [
        "0001_network",
        "0002_network_index",
        "0003_network_default_upload",
        "0004_network_source_pending",
        "0005_network_source_joined_via",
        "0006_network_source_approval",
        "0007_network_index_cleanup",
        "0008_network_source_rejection",
        "0009_incremental_submission",
        "0011_reinstated_admission",
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    fake = FakeLightRAG().start()
    root, runtime = tmp_path / "libraries", tmp_path / "runtime"
    try:
        with files_service(root, runtime) as client:
            service, _index = attach_network(client, network_db, fake)
            library = create_library(client, "real-shape", "真实格式库")
            upload(client, library["id"], "note-a.md", "# Note A\n\nalpha-token-one.\n")
            upload(client, library["id"], "note-b.md", "# Note B\n\nbeta-token-two.\n")
            network = service.create_network("real-shape-net")
            service.select_library(network["id"], library["id"])
            base = f"/page/networks/{network['id']}"
            page = client.get(base)
            action, _form = form_of(page.text, f"{base}/rebuild")
            assert post(client, action, follow_redirects=False).status_code == 303
            first = next(doc for doc in fake.docs.values() if "alpha-token-one" in doc["text"])
            second = next(doc for doc in fake.docs.values() if "beta-token-two" in doc["text"])

            # A later upload stays pending; its next-generation file_source is never in this build.
            pending_source = upload(
                client, library["id"], "pending-c.md", "# Pending C\n\npending-token-three.\n"
            )
            page = client.get(base)
            action, _form = form_of(page.text, f"{base}/refresh")
            assert post(client, action, follow_redirects=False).status_code == 303
            assert [m["source_id"] for m in service.list_pending(network["id"])] == [pending_source["id"]]
            pending_path = file_source(network["id"], f"raw:{library['id']}:{pending_source['id']}", 2)
            old_path = file_source(network["id"], f"raw:{library['id']}:{first['id']}", 0)
            unknown_path = "stellatopia-item-000000000000000000000000-g1"
            chunk_a = f"{first['id']}-chunk-000"
            chunk_b = f"{second['id']}-chunk-000"

            fake.graph_nodes = [
                {
                    "id": "entity-trusted",
                    "labels": ["entity"],
                    "properties": {
                        "entity_id": "entity-trusted",
                        "entity_type": "概念",
                        "description": "trusted-merged-node<SEP>trusted-second-node",
                        "file_path": f"{first['file_source']}<SEP>{second['file_source']}",
                        "source_id": f"{chunk_a}<SEP>{chunk_b}",
                        "created_at": 1766000000,
                        "truncate": "false",
                    },
                },
                {
                    "id": "entity-chunk",
                    "labels": ["entity"],
                    "properties": {
                        "entity_id": "entity-chunk",
                        "entity_type": "概念",
                        "description": "trusted-chunk-node",
                        "file_path": second["file_source"],
                        "source_id": chunk_b,
                        "created_at": 1766000000,
                        "truncate": "false",
                    },
                },
                {
                    "id": "entity-by-id",
                    "labels": ["entity"],
                    "properties": {
                        "entity_id": "entity-by-id",
                        "entity_type": "概念",
                        "description": "trusted-only-id-node",
                        "source_id": chunk_a,
                        "created_at": 1766000000,
                        "truncate": "false",
                    },
                },
                {
                    "id": "node-leaked-unknown",
                    "labels": ["entity"],
                    "properties": {
                        "entity_id": "node-leaked-unknown",
                        "entity_type": "概念",
                        "description": "leaked-unknown-node-marker",
                        "file_path": f"{first['file_source']}<SEP>{unknown_path}",
                        "source_id": chunk_a,
                        "created_at": 1766000000,
                        "truncate": "false",
                    },
                },
                {
                    "id": "node-leaked-pending",
                    "labels": ["entity"],
                    "properties": {
                        "entity_id": "node-leaked-pending",
                        "entity_type": "概念",
                        "description": "leaked-pending-node-marker",
                        "file_path": f"{first['file_source']}<SEP>{pending_path}",
                        "source_id": chunk_a,
                        "created_at": 1766000000,
                        "truncate": "false",
                    },
                },
                {
                    "id": "node-leaked-old",
                    "labels": ["entity"],
                    "properties": {
                        "entity_id": "node-leaked-old",
                        "entity_type": "概念",
                        "description": "leaked-old-node-marker",
                        "file_path": f"{first['file_source']}<SEP>{old_path}",
                        "source_id": chunk_a,
                        "created_at": 1766000000,
                        "truncate": "false",
                    },
                },
                {
                    "id": "node-leaked-list",
                    "labels": ["entity"],
                    "properties": {
                        "entity_id": "node-leaked-list",
                        "entity_type": "概念",
                        "description": "leaked-list-node-marker",
                        "file_path": [first["file_source"], "other-net-doc.md"],
                        "source_id": [chunk_a, "doc-other-net-chunk-000"],
                        "created_at": 1766000000,
                        "truncate": "false",
                    },
                },
                {
                    "id": "node-leaked-chunk",
                    "labels": ["entity"],
                    "properties": {
                        "entity_id": "node-leaked-chunk",
                        "entity_type": "概念",
                        "description": "leaked-chunk-node-marker",
                        "source_id": f"{chunk_a}<SEP>doc-rogue-chunk-000",
                        "created_at": 1766000000,
                        "truncate": "false",
                    },
                },
            ]
            fake.graph_edges = [
                {
                    "source": "entity-trusted",
                    "target": "entity-chunk",
                    "properties": {
                        "source_id": f"{chunk_a}<SEP>{chunk_b}",
                        "file_path": f"{first['file_source']}<SEP>{second['file_source']}",
                        "description": "trusted-edge-marker",
                        "keywords": "trusted-edge-keywords",
                        "weight": 2.0,
                        "created_at": 1766000000,
                        "truncate": "false",
                    },
                },
                {
                    "source": "entity-trusted",
                    "target": "entity-chunk",
                    "properties": {
                        "source_id": chunk_a,
                        "file_path": f"{first['file_source']}<SEP>{unknown_path}",
                        "description": "leaked-unknown-edge-marker",
                        "weight": 1.0,
                    },
                },
                {
                    "source": "entity-trusted",
                    "target": "entity-chunk",
                    "properties": {
                        "source_id": chunk_a,
                        "file_path": f"{first['file_source']}<SEP>{pending_path}",
                        "description": "leaked-pending-edge-marker",
                        "weight": 1.0,
                    },
                },
                {
                    "source": "entity-trusted",
                    "target": "entity-chunk",
                    "properties": {
                        "source_id": chunk_a,
                        "file_path": f"{first['file_source']}<SEP>{old_path}",
                        "description": "leaked-old-edge-marker",
                        "weight": 1.0,
                    },
                },
                {
                    "source": "entity-trusted",
                    "target": "entity-chunk",
                    "properties": {
                        "source_id": [chunk_a, "doc-other-net-chunk-000"],
                        "file_path": [first["file_source"], "other-net-doc.md"],
                        "description": "leaked-list-edge-marker",
                        "weight": 1.0,
                    },
                },
                {
                    "source": "entity-trusted",
                    "target": "entity-chunk",
                    "properties": {
                        "source_id": f"{chunk_a}<SEP>doc-rogue-chunk-000",
                        "file_path": first["file_source"],
                        "description": "leaked-chunk-edge-marker",
                        "weight": 1.0,
                    },
                },
                {
                    "source": "entity-trusted",
                    "target": "node-leaked-unknown",
                    "properties": {
                        "source_id": chunk_a,
                        "file_path": first["file_source"],
                        "description": "leaked-dead-end-edge-marker",
                        "weight": 1.0,
                    },
                },
            ]

            graph = client.get(f"{base}/graph")
            assert graph.status_code == 200, graph.text
            assert "&lt;SEP&gt;" not in graph.text and "<SEP>" not in graph.text
            assert graph.text.count('class="graph-node"') == 3
            for marker in (
                "leaked-unknown-node-marker",
                "leaked-pending-node-marker",
                "leaked-old-node-marker",
                "leaked-list-node-marker",
                "leaked-chunk-node-marker",
                "leaked-unknown-edge-marker",
                "leaked-pending-edge-marker",
                "leaked-old-edge-marker",
                "leaked-list-edge-marker",
                "leaked-chunk-edge-marker",
                "leaked-dead-end-edge-marker",
            ):
                assert marker not in graph.text

            trusted = node_card(graph.text, "entity-trusted")
            assert "trusted-merged-node；trusted-second-node" in trusted
            assert "note-a.md" in trusted and "note-b.md" in trusted
            assert "trusted-edge-marker" in trusted
            chunk = node_card(graph.text, "entity-chunk")
            assert "trusted-chunk-node" in chunk and "note-b.md" in chunk
            assert "trusted-edge-marker" in chunk
            by_id = node_card(graph.text, "entity-by-id")
            assert "trusted-only-id-node" in by_id and "note-a.md" in by_id
    finally:
        fake.close()


def test_graph_page_hides_expired_source_content_without_rebuild(tmp_path, network_db):
    # Issue #533, on the #466 repro: the remote index still returns the old extraction after
    # one source is expired; the graph drops what only that source proves and keeps the rest.
    assert network_db.migrate() == [
        "0001_network",
        "0002_network_index",
        "0003_network_default_upload",
        "0004_network_source_pending",
        "0005_network_source_joined_via",
        "0006_network_source_approval",
        "0007_network_index_cleanup",
        "0008_network_source_rejection",
        "0009_incremental_submission",
        "0011_reinstated_admission",
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    fake = FakeLightRAG().start()
    root, runtime = tmp_path / "libraries", tmp_path / "runtime"
    try:
        with files_service(root, runtime) as client:
            service, _index = attach_network(client, network_db, fake)
            library = create_library(client, "stale-graph", "过期图谱库")
            first = upload(client, library["id"], "note-a.md", "# Note A\n\nalpha-token-one.\n")
            second = upload(client, library["id"], "note-b.md", "# Note B\n\nbeta-token-two.\n")
            network = service.create_network("stale-graph-net")
            service.select_library(network["id"], library["id"])
            base = f"/page/networks/{network['id']}"
            page = client.get(base)
            action, _form = form_of(page.text, f"{base}/rebuild")
            assert post(client, action, follow_redirects=False).status_code == 303
            stale_fs = file_source(network["id"], f"raw:{library['id']}:{first['id']}", 1)
            live_fs = file_source(network["id"], f"raw:{library['id']}:{second['id']}", 1)
            fake.graph_nodes = [
                {
                    "id": "entity-a",
                    "labels": ["entity"],
                    "properties": {
                        "entity_name": "Entity A",
                        "description": "stale-alpha-node-marker",
                        "file_path": stale_fs,
                    },
                },
                {
                    "id": "entity-b",
                    "labels": ["entity"],
                    "properties": {
                        "entity_name": "Entity B",
                        "description": "fresh-beta-node-marker",
                        "file_path": live_fs,
                    },
                },
                {
                    "id": "entity-b2",
                    "labels": ["entity"],
                    "properties": {
                        "entity_name": "Entity B2",
                        "description": "fresh-beta2-node-marker",
                        "file_path": live_fs,
                    },
                },
            ]
            fake.graph_edges = [
                {
                    "source": "entity-a",
                    "target": "entity-b",
                    "properties": {
                        "description": "mixed-stale-edge-marker",
                        "file_path": f"{stale_fs}<SEP>{live_fs}",
                    },
                },
                {
                    "source": "entity-b",
                    "target": "entity-b2",
                    "properties": {
                        "description": "beta-only-edge-marker",
                        "file_path": live_fs,
                    },
                },
            ]

            graph = client.get(f"{base}/graph")
            assert graph.status_code == 200, graph.text
            for marker in (
                "stale-alpha-node-marker",
                "fresh-beta-node-marker",
                "fresh-beta2-node-marker",
                "mixed-stale-edge-marker",
                "beta-only-edge-marker",
            ):
                assert marker in graph.text

            expired = client.post(f"{COLLECTION}/{library['id']}/sources/{first['id']}/expire", json={})
            assert expired.status_code == 200, expired.text

            graph = client.get(f"{base}/graph")
            assert graph.status_code == 200, graph.text
            # A's own node and the edge only it and the stale wiki mix prove are gone whole.
            assert "stale-alpha-node-marker" not in graph.text
            assert "mixed-stale-edge-marker" not in graph.text
            assert "alpha-token-one" not in graph.text
            # B's own content and the edge it proves on its own remain, still traceable.
            for marker in (
                "fresh-beta-node-marker",
                "fresh-beta2-node-marker",
                "beta-only-edge-marker",
            ):
                assert marker in graph.text
            assert "note-b.md" in node_card(graph.text, "entity-b")
    finally:
        fake.close()


def test_graph_page_hides_source_without_every_network_approval_until_both_approve(
    tmp_path, monkeypatch, network_db
):
    # Issue #474: while only one of two selected networks has approved a pending source, its raw
    # document, derived wiki and derived relations must not reach the graph. A stale build can
    # still hold them after the second network selects the library again, so the graph verifier
    # must re-check effectiveness. Both networks' approval of the same version restores them.
    from test_rebuild import (
        MIXED_PATH,
        PENDING_NOTES,
        PENDING_PATH,
        WIKI_PATH,
        add_pending_derived_content,
        prepared_world,
        unlink_before_479,
    )

    assert network_db.migrate() == [
        "0001_network",
        "0002_network_index",
        "0003_network_default_upload",
        "0004_network_source_pending",
        "0005_network_source_joined_via",
        "0006_network_source_approval",
        "0007_network_index_cleanup",
        "0008_network_source_rejection",
        "0009_incremental_submission",
        "0011_reinstated_admission",
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    fake = FakeLightRAG().start()
    try:
        with prepared_world(tmp_path, monkeypatch) as world:
            client = world.client
            service, index = attach_network(client, network_db, fake)
            library_id = world.libraries["a"]["id"]
            first = service.create_network("graph-consent-a")
            second = service.create_network("graph-consent-b")
            for network in (first, second):
                assert service.select_library(network["id"], library_id)["first"] is True

            pending = upload(client, library_id, "pending-notes.md", PENDING_NOTES)
            add_pending_derived_content(client, library_id, world.sources["a"]["shared-notes.md"], pending)
            mapping = service.locate(first["id"], library_id, source_id=pending["id"])
            assert mapping["status"] == "pending"
            assert (
                service.approve(first["id"], library_id, pending["id"], mapping["version"])["status"]
                == "approved"
            )
            assert service.source_approval(library_id, pending["id"], mapping["version"]) == {
                "effective": False,
                "network_ids": [],
            }

            # With B away, A's next build accepts the locally approved source and its derived
            # content. B's first selection of the library again is not an explicit vote, so the
            # already built documents become stale and must stop verifying.
            unlink_before_479(network_db, second["id"], library_id, pending["id"])
            report = index.rebuild(first["id"])
            assert report["status"] == "succeeded", report
            build = index.status(first["id"])
            pending_raw = next(
                document
                for document in build["documents"]
                if document["kind"] == "raw" and document["source_id"] == pending["id"]
            )
            pending_wiki = next(
                document
                for document in build["documents"]
                if document["kind"] == "wiki" and document["path"] == PENDING_PATH
            )
            mixed_wiki = next(
                document
                for document in build["documents"]
                if document["kind"] == "wiki" and document["path"] == MIXED_PATH
            )
            relations = next(
                document
                for document in build["documents"]
                if document["kind"] == "relations" and document["library_id"] == library_id
            )
            approved_raw = next(
                document
                for document in build["documents"]
                if document["kind"] == "raw"
                and document["source_id"] == world.sources["a"]["shared-notes.md"]["id"]
            )
            shared_wiki = next(
                document
                for document in build["documents"]
                if document["kind"] == "wiki" and document["path"] == WIKI_PATH
            )
            assert service.select_library(second["id"], library_id)["first"] is True
            assert service.locate(second["id"], library_id, source_id=pending["id"])["status"] == "pending"
            assert (
                service.source_approval(library_id, pending["id"], mapping["version"])["effective"] is False
            )

            fake.graph_nodes = [
                {
                    "id": "pending-raw-node",
                    "labels": ["entity"],
                    "properties": {
                        "entity_name": "Pending Raw",
                        "description": "pending-raw-marker",
                        "file_path": pending_raw["file_source"],
                    },
                },
                {
                    "id": "pending-wiki-node",
                    "labels": ["entity"],
                    "properties": {
                        "entity_name": "Pending Wiki",
                        "description": "pending-wiki-marker",
                        "file_path": pending_wiki["file_source"],
                    },
                },
                {
                    "id": "mixed-wiki-node",
                    "labels": ["entity"],
                    "properties": {
                        "entity_name": "Mixed Wiki",
                        "description": "mixed-wiki-marker",
                        "file_path": mixed_wiki["file_source"],
                    },
                },
                {
                    "id": "pending-relations-node",
                    "labels": ["entity"],
                    "properties": {
                        "entity_name": "Pending Relations",
                        "description": "pending-relations-marker",
                        "file_path": relations["file_source"],
                    },
                },
                {
                    "id": "approved-a-node",
                    "labels": ["entity"],
                    "properties": {
                        "entity_name": "Approved A",
                        "description": "approved-node-a-marker",
                        "file_path": approved_raw["file_source"],
                    },
                },
                {
                    "id": "approved-b-node",
                    "labels": ["entity"],
                    "properties": {
                        "entity_name": "Approved B",
                        "description": "approved-node-b-marker",
                        "file_path": approved_raw["file_source"],
                    },
                },
            ]
            fake.graph_edges = [
                {
                    "source": "approved-a-node",
                    "target": "approved-b-node",
                    "properties": {
                        "description": "mixed-pending-edge-marker",
                        "file_path": f"{pending_raw['file_source']}<SEP>{approved_raw['file_source']}",
                    },
                },
                {
                    "source": "approved-a-node",
                    "target": "approved-b-node",
                    "properties": {
                        "description": "approved-only-edge-marker",
                        "file_path": approved_raw["file_source"],
                    },
                },
            ]

            base = f"http://127.0.0.1/page/networks/{first['id']}/graph"
            graph = client.get(base)
            assert graph.status_code == 200, graph.text
            for marker in (
                "pending-raw-marker",
                "pending-wiki-marker",
                "mixed-wiki-marker",
                "pending-relations-marker",
                "mixed-pending-edge-marker",
                "zephyr42",
                PENDING_PATH,
            ):
                assert marker not in graph.text
            for marker in (
                "approved-node-a-marker",
                "approved-node-b-marker",
                "approved-only-edge-marker",
            ):
                assert marker in graph.text
            assert graph.text.count('class="graph-node"') == 2

            # Both networks now approve the same version; the ordinary rebuild takes the source,
            # its wiki and its relations in, and the graph shows them again.
            assert (
                service.approve(second["id"], library_id, pending["id"], mapping["version"])["status"]
                == "approved"
            )
            assert service.source_approval(library_id, pending["id"], mapping["version"])["effective"] is True
            report = index.rebuild(first["id"])
            assert report["status"] == "succeeded", report
            assert report["generation"] == 2
            recovered = index.status(first["id"])["documents"]
            recovered_pending = next(
                document
                for document in recovered
                if document["kind"] == "raw" and document["source_id"] == pending["id"]
            )
            recovered_wiki = next(
                document
                for document in recovered
                if document["kind"] == "wiki" and document["path"] == PENDING_PATH
            )
            recovered_relations = next(
                document
                for document in recovered
                if document["kind"] == "relations" and document["library_id"] == library_id
            )
            recovered_approved = next(
                document
                for document in recovered
                if document["kind"] == "raw"
                and document["source_id"] == world.sources["a"]["shared-notes.md"]["id"]
            )
            assert shared_wiki["file_source"] != next(
                document["file_source"]
                for document in recovered
                if document["kind"] == "wiki" and document["path"] == WIKI_PATH
            )
            fake.graph_nodes = [
                {
                    "id": "pending-raw-node",
                    "labels": ["entity"],
                    "properties": {
                        "entity_name": "Recovered Pending Raw",
                        "description": "recovered-pending-raw-marker",
                        "file_path": recovered_pending["file_source"],
                    },
                },
                {
                    "id": "pending-wiki-node",
                    "labels": ["entity"],
                    "properties": {
                        "entity_name": "Recovered Pending Wiki",
                        "description": "recovered-pending-wiki-marker",
                        "file_path": recovered_wiki["file_source"],
                    },
                },
                {
                    "id": "pending-relations-node",
                    "labels": ["entity"],
                    "properties": {
                        "entity_name": "Recovered Relations",
                        "description": "recovered-relations-marker",
                        "file_path": recovered_relations["file_source"],
                    },
                },
                {
                    "id": "approved-node",
                    "labels": ["entity"],
                    "properties": {
                        "entity_name": "Recovered Approved",
                        "description": "recovered-approved-marker",
                        "file_path": recovered_approved["file_source"],
                    },
                },
            ]
            fake.graph_edges = [
                {
                    "source": "pending-raw-node",
                    "target": "approved-node",
                    "properties": {
                        "description": "recovered-mixed-edge-marker",
                        "file_path": (
                            f"{recovered_pending['file_source']}<SEP>{recovered_approved['file_source']}"
                        ),
                    },
                }
            ]
            recovered_graph = client.get(base)
            assert recovered_graph.status_code == 200, recovered_graph.text
            for marker in (
                "recovered-pending-raw-marker",
                "recovered-pending-wiki-marker",
                "recovered-relations-marker",
                "recovered-approved-marker",
                "recovered-mixed-edge-marker",
            ):
                assert marker in recovered_graph.text
            assert recovered_graph.text.count('class="graph-node"') == 4
    finally:
        fake.close()


# -- acceptance: direct upload on the network management page (issue #459) ---------------


def upload_through_page(client, network_id, filename, data, media="text/markdown", *, headers=None, **fields):
    return post(
        client,
        f"/page/networks/{network_id}/upload",
        files={"file": (filename, data, media)},
        data=fields or None,
        headers=headers or {},
        follow_redirects=False,
    )


def test_network_page_uploads_directly_shows_pending_and_approves(tmp_path, network_db):
    assert network_db.migrate() == [
        "0001_network",
        "0002_network_index",
        "0003_network_default_upload",
        "0004_network_source_pending",
        "0005_network_source_joined_via",
        "0006_network_source_approval",
        "0007_network_index_cleanup",
        "0008_network_source_rejection",
        "0009_incremental_submission",
        "0011_reinstated_admission",
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    fake = FakeLightRAG().start()
    root, runtime = tmp_path / "libraries", tmp_path / "runtime"
    try:
        with files_service(root, runtime) as client:
            service, _index = attach_network(client, network_db, fake)
            network = service.create_network("direct-upload-net")
            other = create_library(client, "bystander", "旁观库")
            upload(client, other["id"], "keep.md", "# Keep\n\nbystander-token stays here.\n")
            other_before = client.get(f"/v1/libraries/{other['id']}/sources").json()

            # Opening the management page shows the form and creates no library.
            page = client.get(f"/page/networks/{network['id']}")
            assert page.status_code == 200, page.text
            assert "上传来源" in page.text
            action, upload_form = form_of(page.text, f"/page/networks/{network['id']}/upload")
            assert 'enctype="multipart/form-data"' in page.text
            assert 'name="library_id"' not in upload_form
            assert [item["id"] for item in client.get(COLLECTION).json()["items"]] == [other["id"]]
            assert service.default_upload_library(network["id"]) is None

            # A client-supplied library id is ignored: the network's upload library is used.
            first = upload_through_page(
                client,
                network["id"],
                "first.md",
                "# First\n\ndirect-page-token one.\n",
                library_id=other["id"],
            )
            assert first.status_code == 303, first.text
            location = first.headers["location"]
            assert location.startswith(f"/page/networks/{network['id']}?")
            page = client.get(location)
            assert page.status_code == 200, page.text
            assert "上传成功：" in page.text and "当前尚不可检索" in page.text
            assert 'class="notice network-upload-feedback"' in page.text
            assert "已可检索" not in page.text
            pending = service.list_pending(network["id"])
            assert len(pending) == 1 and pending[0]["status"] == "pending"
            assert pending[0]["joined_via"] == "direct-upload"
            library_id = pending[0]["library_id"]
            assert library_id != other["id"]
            assert service.default_upload_library(network["id"])["library_id"] == library_id
            assert f'href="/page/libraries/{library_id}"' in page.text
            approve_action, approve_form = form_with(page.text, "/approve", pending[0]["source_id"])
            assert hidden(approve_form, "version") == str(pending[0]["version"])
            assert client.get(f"/v1/libraries/{other['id']}/sources").json() == other_before

            # A new client opens the same network page without the upload notice.
            fresh = client.get(f"/page/networks/{network['id']}")
            assert "network-upload-feedback" not in fresh.text
            assert approve_action == f"/page/networks/{network['id']}/approve"

            approved = post(
                client,
                approve_action,
                data={
                    "library_id": hidden(approve_form, "library_id"),
                    "source_id": hidden(approve_form, "source_id"),
                    "version": hidden(approve_form, "version"),
                },
                follow_redirects=False,
            )
            assert approved.status_code == 303, approved.text
            assert service.list_pending(network["id"]) == []

            # Uploading the approved bytes again reports the real approved state, writes nothing.
            sources_before = client.get(f"/v1/libraries/{library_id}/sources").json()
            repeated = upload_through_page(
                client, network["id"], "first.md", b"# First\n\ndirect-page-token one.\n"
            )
            assert repeated.status_code == 303, repeated.text
            page = client.get(repeated.headers["location"])
            assert page.status_code == 200, page.text
            assert "未重复写入" in page.text and "且本知识网已批准" in page.text
            assert "上传成功：" not in page.text
            assert service.list_pending(network["id"]) == []
            assert client.get(f"/v1/libraries/{library_id}/sources").json() == sources_before
            libraries = client.get(COLLECTION).json()["items"]
            assert sorted(item["id"] for item in libraries) == sorted([other["id"], library_id])
    finally:
        fake.close()


def test_network_upload_refuses_bad_input_cancel_unknown_network_and_cross_origin(tmp_path, network_db):
    assert network_db.migrate() == [
        "0001_network",
        "0002_network_index",
        "0003_network_default_upload",
        "0004_network_source_pending",
        "0005_network_source_joined_via",
        "0006_network_source_approval",
        "0007_network_index_cleanup",
        "0008_network_source_rejection",
        "0009_incremental_submission",
        "0011_reinstated_admission",
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    fake = FakeLightRAG().start()
    root, runtime = tmp_path / "libraries", tmp_path / "runtime"
    try:
        with files_service(root, runtime) as client:
            service, _index = attach_network(client, network_db, fake)
            network = service.create_network("refusal-net")

            cross = upload_through_page(
                client,
                network["id"],
                "cross.md",
                b"# Cross\n",
                headers={"Sec-Fetch-Site": "cross-site"},
            )
            assert cross.status_code == 403 and "cross-origin-request" in cross.text

            unknown = upload_through_page(client, str(uuid4()), "unknown.md", b"# Unknown\n")
            assert unknown.status_code == 404 and "network-not-found" in unknown.text

            cancel = post(client, f"/page/networks/{network['id']}/upload", data={"type": ""})
            assert cancel.status_code == 422 and "invalid-input" in cancel.text

            no_name = upload_through_page(client, network["id"], "", b"# Empty name\n")
            assert no_name.status_code == 422 and "invalid-input" in no_name.text

            bad_kind = upload_through_page(client, network["id"], "kind.md", b"# Kind\n", type="elsewhere")
            assert bad_kind.status_code == 422 and "invalid-input" in bad_kind.text

            bad_pdf = upload_through_page(
                client, network["id"], "bad.pdf", b"not a pdf", media="application/pdf"
            )
            assert bad_pdf.status_code == 415 and "unsupported-media-type" in bad_pdf.text

            too_big = upload_through_page(client, network["id"], "big.md", b"a" * (MAX_BYTES + 1))
            assert too_big.status_code == 413 and "source-too-large" in too_big.text

            assert client.get(COLLECTION).json()["items"] == []
            assert service.default_upload_library(network["id"]) is None
            assert service.list_mappings(network["id"]) == []

    finally:
        fake.close()


def test_network_upload_refuses_unavailable_bound_library_without_creating_another(tmp_path, network_db):
    assert network_db.migrate() == [
        "0001_network",
        "0002_network_index",
        "0003_network_default_upload",
        "0004_network_source_pending",
        "0005_network_source_joined_via",
        "0006_network_source_approval",
        "0007_network_index_cleanup",
        "0008_network_source_rejection",
        "0009_incremental_submission",
        "0011_reinstated_admission",
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    fake = FakeLightRAG().start()
    root, runtime = tmp_path / "libraries", tmp_path / "runtime"
    try:
        with files_service(root, runtime) as client:
            service, _index = attach_network(client, network_db, fake)
            network = service.create_network("archived-bound-net")
            library = create_library(client, "bound", "绑定库")
            service.select_library(network["id"], library["id"])
            service.register_default_upload_library(network["id"], library["id"])
            etag = client.get(f"{COLLECTION}/{library['id']}").headers["ETag"]
            # The archive entrance refuses the default upload library of a living network (#541);
            # this test keeps checking the upload side of an already archived bound library, so
            # the archive is made through the library root, as older data could hold it.
            refused_archive = client.post(f"{COLLECTION}/{library['id']}/archive", headers={"If-Match": etag})
            assert refused_archive.status_code == 409, refused_archive.text
            assert "default-upload-library" in refused_archive.text
            client.app.state.hub.archive(library["id"], expected_revision=int(etag.strip('"')))

            refused = upload_through_page(
                client, network["id"], "archived.md", b"# Archived\n\narchived-token lost.\n"
            )
            assert refused.status_code == 409, refused.text
            assert "library-archived" in refused.text
            assert "storage-failure" not in refused.text
            all_libraries = client.get(COLLECTION, params={"status": "all"}).json()["items"]
            assert [item["id"] for item in all_libraries] == [library["id"]]
            assert service.default_upload_library(network["id"])["library_id"] == library["id"]
            assert service.list_mappings(network["id"]) == []
    finally:
        fake.close()


# -- acceptance: how each source joined and where its original lives (issue #460) -------


def source_items(page, kind):
    """The list items of one source status kind (``pending`` or ``approved``)."""
    return re.findall(rf'<li class="{kind}-source">(.*?)</li>', page, re.S)


def source_href(item):
    """The unescaped address of the title link of one source item."""
    match = re.search(r'<h3><a[^>]* href="([^"]*)"', item)
    assert match, item
    return html_lib.unescape(match.group(1))


def test_network_page_distinguishes_direct_upload_and_library_sources(tmp_path, network_db):
    assert network_db.migrate() == [
        "0001_network",
        "0002_network_index",
        "0003_network_default_upload",
        "0004_network_source_pending",
        "0005_network_source_joined_via",
        "0006_network_source_approval",
        "0007_network_index_cleanup",
        "0008_network_source_rejection",
        "0009_incremental_submission",
        "0011_reinstated_admission",
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    fake = FakeLightRAG().start()
    root, runtime = tmp_path / "libraries", tmp_path / "runtime"
    try:
        with files_service(root, runtime) as client:
            service, _index = attach_network(client, network_db, fake)
            net_a = service.create_network("origin-a")
            net_b = service.create_network("origin-b")
            library = create_library(client, "existing", "已有库")
            old = upload(client, library["id"], "same.md", "# Old\n\nfrom-library-token.  \n")
            service.select_library(net_a["id"], library["id"])
            base_a = f"/page/networks/{net_a['id']}"

            # A direct upload with the same filename goes to A's own default upload library.
            uploaded = upload_through_page(client, net_a["id"], "same.md", b"# New\n\ndirect-token.\n")
            assert uploaded.status_code == 303, uploaded.text
            pending_a = service.list_pending(net_a["id"])
            assert len(pending_a) == 1
            direct = pending_a[0]
            upload_library = direct["library_id"]
            assert upload_library != library["id"]
            assert direct["joined_via"] == "direct-upload"
            assert service.default_upload_library(net_a["id"])["library_id"] == upload_library
            from_library = service.locate(net_a["id"], library["id"], source_id=old["id"])
            assert from_library["joined_via"] == "library"
            assert from_library["path"] == direct["path"]
            assert from_library["version"] >= 1 and direct["version"] >= 1

            page = client.get(base_a)
            assert page.status_code == 200, page.text
            pending_rows = source_items(page.text, "pending")
            approved_rows = source_items(page.text, "approved")
            assert len(pending_rows) == 1 and len(approved_rows) == 1
            direct_row, library_row = pending_rows[0], approved_rows[0]
            assert "本网直接上传" in direct_row and "从已有库加入" not in direct_row
            assert "从已有库加入" in library_row and "本网直接上传" not in library_row
            assert f'href="/page/libraries/{upload_library}"' in direct_row
            assert f"来源版本 {direct['version']}" in direct_row
            assert "same.md" in direct_row
            assert f'href="/page/libraries/{library["id"]}"' in library_row
            assert f"来源版本 {from_library['version']}" in library_row
            assert "same.md" in library_row
            assert f"path={quote(direct['path'], safe='')}" in source_href(direct_row)
            assert f"path={quote(from_library['path'], safe='')}" in source_href(library_row)

            # Each title opens the source in the library that actually holds the original.
            direct_page = client.get(source_href(direct_row))
            assert direct_page.status_code == 200, direct_page.text
            assert "direct-token." in direct_page.text
            assert "from-library-token." not in direct_page.text
            library_page = client.get(source_href(library_row))
            assert library_page.status_code == 200, library_page.text
            assert "from-library-token." in library_page.text
            assert "direct-token." not in library_page.text
            # The upload library is marked as A's default on the page.
            assert '<span class="badge default-upload">默认上传库</span>' in page.text
            assert (
                '<p class="default-upload-library">本网络的默认上传库：'
                f'<a href="/page/libraries/{upload_library}">'
            ) in page.text

            # Approve through the pending row; both sources stay distinguishable.
            action, approve_form = form_with(page.text, "/approve", direct["source_id"])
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
            page = client.get(base_a)
            assert source_items(page.text, "pending") == []
            approved_rows = source_items(page.text, "approved")
            assert len(approved_rows) == 2
            direct_rows = [row for row in approved_rows if "本网直接上传" in row]
            library_rows = [row for row in approved_rows if "从已有库加入" in row]
            assert len(direct_rows) == 1 and len(library_rows) == 1
            assert f"path={quote(direct['path'], safe='')}" in source_href(direct_rows[0])
            assert source_href(direct_rows[0]) != source_href(library_rows[0])

            # Refresh and a library title change keep the origin, both rows and their targets.
            refresh_action, _refresh = form_of(page.text, f"{base_a}/refresh")
            assert post(client, refresh_action, follow_redirects=False).status_code == 303
            detail = client.get(f"{COLLECTION}/{library['id']}").json()
            renamed = client.patch(
                f"{COLLECTION}/{library['id']}",
                json={"title": '改名库<script>alert("x")</script>'},
                headers={"If-Match": f'"{detail["revision"]}"'},
            )
            assert renamed.status_code == 200, renamed.text
            page = client.get(base_a)
            assert page.status_code == 200, page.text
            assert "<script>alert" not in page.text
            assert "&lt;script&gt;alert" in page.text
            assert "改名库" in page.text
            approved_rows = source_items(page.text, "approved")
            assert len(approved_rows) == 2
            direct_rows = [row for row in approved_rows if "本网直接上传" in row]
            library_rows = [row for row in approved_rows if "从已有库加入" in row]
            assert len(direct_rows) == 1 and len(library_rows) == 1
            assert "改名库" in library_rows[0] and "&lt;script&gt;" in library_rows[0]
            assert f'href="/page/libraries/{upload_library}"' in direct_rows[0]
            assert "direct-token." in client.get(source_href(direct_rows[0])).text
            assert "from-library-token." in client.get(source_href(library_rows[0])).text

            # B selects A's upload library: its source joined from an existing library, and the
            # library is neither marked B's default nor B's direct upload.
            service.select_library(net_b["id"], upload_library)
            base_b = f"/page/networks/{net_b['id']}"
            page_b = client.get(base_b)
            assert page_b.status_code == 200, page_b.text
            assert service.default_upload_library(net_b["id"]) is None
            shared_b = service.locate(net_b["id"], upload_library, source_id=direct["source_id"])
            assert shared_b["joined_via"] == "library"
            b_approved = source_items(page_b.text, "approved")
            assert len(b_approved) == 1
            b_row = b_approved[0]
            assert "从已有库加入" in b_row and "本网直接上传" not in b_row
            assert f'href="/page/libraries/{upload_library}"' in b_row
            assert f"来源版本 {shared_b['version']}" in b_row
            assert "direct-token." in client.get(source_href(b_row)).text
            assert '<span class="badge default-upload">默认上传库</span>' not in page_b.text
            assert "本网络还没有默认上传库" in page_b.text

            # B's own upload creates B's own default library; A's upload library stays shared.
            own = upload_through_page(client, net_b["id"], "own.md", b"# Own\n\nb-own-token.\n")
            assert own.status_code == 303, own.text
            b_default = service.default_upload_library(net_b["id"])
            assert b_default is not None and b_default["library_id"] != upload_library
            assert service.default_upload_library(net_a["id"])["library_id"] == upload_library
            page_b = client.get(base_b)
            b_pending = source_items(page_b.text, "pending")
            assert len(b_pending) == 1 and "本网直接上传" in b_pending[0]
            assert f'href="/page/libraries/{b_default["library_id"]}"' in b_pending[0]
            b_approved = source_items(page_b.text, "approved")
            assert len(b_approved) == 1 and "从已有库加入" in b_approved[0]
            assert f'href="/page/libraries/{upload_library}"' in b_approved[0]

            # A's own sources and default library remain unchanged after B's uploads.
            page_a = client.get(base_a)
            assert len(source_items(page_a.text, "approved")) == 2
            assert f'href="/page/libraries/{upload_library}"' in page_a.text
            assert service.default_upload_library(net_a["id"])["library_id"] == upload_library
    finally:
        fake.close()


# -- a rejected source is not counted pending and its re-upload says so (issue #475) -------


def test_rejected_source_is_not_counted_pending_and_reupload_feedback_names_it(tmp_path, network_db):
    assert network_db.migrate() == [
        "0001_network",
        "0002_network_index",
        "0003_network_default_upload",
        "0004_network_source_pending",
        "0005_network_source_joined_via",
        "0006_network_source_approval",
        "0007_network_index_cleanup",
        "0008_network_source_rejection",
        "0009_incremental_submission",
        "0011_reinstated_admission",
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    fake = FakeLightRAG().start()
    root, runtime = tmp_path / "libraries", tmp_path / "runtime"
    try:
        with files_service(root, runtime) as client:
            service, _index = attach_network(client, network_db, fake)
            network = service.create_network("reject-page-net")
            first = upload_through_page(client, network["id"], "first.md", b"# First\n\nfirst-token one.\n")
            assert first.status_code == 303, first.text
            upload_library = service.default_upload_library(network["id"])["library_id"]
            pending = service.list_pending(network["id"])
            assert len(pending) == 1
            base = f"/page/networks/{network['id']}"
            page = client.get(base)
            assert '<span class="badge pending">待审 1 篇</span>' in page.text

            refused = post(
                client,
                f"{base}/reject",
                data={
                    "library_id": upload_library,
                    "source_id": pending[0]["source_id"],
                    "version": str(pending[0]["version"]),
                    "reason": "页面拒绝的原因",
                },
                follow_redirects=False,
            )
            assert refused.status_code == 303, refused.text
            page = client.get(base)
            assert "待审 0 篇" in page.text and "待审 1 篇" not in page.text
            assert "没有待审来源。" in page.text
            assert (
                service.source_rejection(upload_library, pending[0]["source_id"])["reason"]
                == "页面拒绝的原因"
            )

            # Re-uploading the same bytes reports the rejection, not an existing pending item.
            repeat = upload_through_page(client, network["id"], "again.md", b"# First\n\nfirst-token one.\n")
            assert repeat.status_code == 303, repeat.text
            page = client.get(repeat.headers["location"])
            assert page.status_code == 200, page.text
            assert "已被知识网拒绝" in page.text
            assert "待审项已存在" not in page.text
            assert "没有待审来源。" in page.text
    finally:
        fake.close()


def test_page_counts_current_members_and_only_matching_manual_votes(tmp_path, network_db):
    network_db.migrate()
    with files_service(tmp_path / "libraries", tmp_path / "runtime") as client:
        service = NetworkService(network_db.runtime_dsn, client.app.state.libraries)
        client.app.state.network = NetworkRuntime(service, None, "LightRAG 未配置")
        library = create_library(client, "samples")["id"]
        old = upload(client, library, "sample.md", "First observation.")
        a, b, c = [service.create_network(name)["id"] for name in ("East", "North", "West")]
        for member in (a, b):
            service.select_library(member, library)
        new = upload(client, library, "sample.md", "Second observation.")
        vote = {"library_id": library, "source_id": new["id"], "version": new["version"]}

        def row(member, status, source):
            page = client.get(f"/page/networks/{member}")
            assert page.status_code == 200
            return next(item for item in source_items(page.text, status) if source["path"] in item)

        assert "已批准 0/2 · 待批知识网 East、North" in row(a, "pending", new)
        assert (
            post(client, f"/page/networks/{a}/approve", data=vote, follow_redirects=False).status_code == 303
        )
        for member, status in ((a, "approved"), (b, "pending")):
            item = row(member, status, new)
            assert "已批准 1/2 · 待批知识网 North" in item and "/retry-source" not in item
        assert "vote-progress" not in row(a, "approved", old)

        # Page snapshots of the changed electorate. A first-selection grant or a missing row is not a vote.
        service.select_library(c, library)
        assert "已批准 1/3 · 待批知识网 North、West" in row(a, "approved", new)
        with psycopg.connect(network_db.admin_dsn) as conn:
            conn.execute(
                "DELETE FROM network_source WHERE network_id=%s AND library_id=%s AND source_id=%s",
                (c, library, new["id"]),
            )
        assert "已批准 1/3 · 待批知识网 North、West" in row(a, "approved", new)
        assert service.remove_library(b, library)["removed"]
        assert "已批准 1/2 · 待批知识网 West" in row(a, "approved", new)


def test_rejected_source_shows_saved_reason_on_management_list_and_original(tmp_path, network_db):
    network_db.migrate()
    with files_service(tmp_path / "libraries", tmp_path / "runtime") as client:
        service = NetworkService(network_db.runtime_dsn, client.app.state.libraries)
        client.app.state.network = NetworkRuntime(service, None, None)
        library = create_library(client, "field-notes")["id"]
        a, b = [service.create_network(name)["id"] for name in ("East", "North & West")]
        for net in (a, b):
            service.select_library(net, library)
        source = upload(client, library, "field.md", "Original field notes for human review.")
        data = {"library_id": library, "source_id": source["id"], "version": source["version"]}
        url = f"/page/networks/{b}"
        pending = source_items(client.get(url).text, "pending")[0]
        assert f'action="{url}/reject"' in pending and "取消" in pending
        assert (
            post(client, f"/page/networks/{a}/approve", data=data, follow_redirects=False).status_code == 303
        )
        empty = post(client, url + "/reject", data={**data, "reason": "  "})
        assert empty.status_code == 422 and "请填写拒绝原因" in empty.text
        assert service.source_rejection(library, source["id"]) is None
        reason = '请补充 <b>观察条件</b> & "附件"'
        assert (
            post(client, url + "/reject", data={**data, "reason": reason}, follow_redirects=False).status_code
            == 303
        )
        stale = post(client, f"/page/networks/{a}/approve", data=data)
        assert stale.status_code == 409
        for net in (a, b):
            page = client.get(f"/page/networks/{net}").text
            assert f"/networks/{net}/approve" not in page and f"/networks/{net}/retry-source" not in page
        # A decision belongs to the original even after its rejecting network unlinks the library.
        assert service.remove_library(b, library)["removed"]
        pages = [
            client.get(f"/page/libraries/{library}/sources"),
            client.get(f"/page/libraries/{library}/view", params={"path": source["path"]}),
        ]
        for page in pages:
            assert page.status_code == 200
            assert "已拒绝" in page.text and "North &amp; West" in page.text
            assert "&lt;b&gt;观察条件&lt;/b&gt; &amp;" in page.text and reason not in page.text
            assert "新文件" in page.text and "/retry-source" not in page.text
        assert "Original field notes for human review." in pages[1].text

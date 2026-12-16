#!/bin/bash
set -euo pipefail
: "${PY:?python with LL deps}"
export LORE_LIBRARY_TEST_QMD_BIN="$PWD/env/node_modules/.bin/qmd"
cd ll
export NO_PROXY=localhost,127.0.0.1 no_proxy=localhost,127.0.0.1
export PATH="$(dirname "$PY"):$PATH"
pw=$(openssl rand -hex 20)
id=$(docker run --rm -d --name st-p1-batch-001-pg -e POSTGRES_PASSWORD="$pw" -p 127.0.0.1::5432 postgres:16)
trap 'docker stop "$id" >/dev/null' EXIT
for i in {1..45}; do docker exec "$id" pg_isready -h 127.0.0.1 >/dev/null && break; sleep 1; done
port=$(docker port "$id" 5432/tcp|cut -d: -f2)
docker exec -i "$id" psql -U postgres -v ON_ERROR_STOP=1 <<SQL
SHOW server_version;
REVOKE ALL ON DATABASE postgres FROM PUBLIC;
REVOKE ALL ON DATABASE template1 FROM PUBLIC;
CREATE ROLE lore_library_test LOGIN PASSWORD '$pw' CONNECTION LIMIT 5
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE DATABASE lore_library_test OWNER postgres ENCODING 'UTF8' TEMPLATE template0
  LC_COLLATE 'C.UTF-8' LC_CTYPE 'C.UTF-8';
CREATE DATABASE lore_library_dev OWNER postgres ENCODING 'UTF8' TEMPLATE template0
  LC_COLLATE 'C.UTF-8' LC_CTYPE 'C.UTF-8';
CREATE DATABASE ai_compose_kit_dev OWNER postgres ENCODING 'UTF8' TEMPLATE template0
  LC_COLLATE 'C.UTF-8' LC_CTYPE 'C.UTF-8';
CREATE DATABASE ai_compose_kit_test OWNER postgres ENCODING 'UTF8' TEMPLATE template0
  LC_COLLATE 'C.UTF-8' LC_CTYPE 'C.UTF-8';
REVOKE ALL ON DATABASE lore_library_test FROM PUBLIC;
REVOKE ALL ON DATABASE lore_library_dev FROM PUBLIC;
REVOKE ALL ON DATABASE ai_compose_kit_dev FROM PUBLIC;
REVOKE ALL ON DATABASE ai_compose_kit_test FROM PUBLIC;
GRANT CONNECT ON DATABASE lore_library_test TO lore_library_test;
-- Schema privileges are per database; apply them inside the test database.
\c lore_library_test
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO lore_library_test;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE
  ON TABLES TO lore_library_test;
ALTER ROLE lore_library_test SET search_path = public;

SQL
sock=$(mktemp -d /private/tmp/stpg.XXXXXX)
"$PY" lab/admin_socket.py "$id" "$sock/.s.PGSQL.$port" &
relay=$!
trap 'kill "$relay" || true; docker stop "$id" >/dev/null; unlink "$sock/.s.PGSQL.$port"; rmdir "$sock"' EXIT
export LORELIBRARY_TEST_ADMIN_URL="host=$sock port=$port user=postgres"
export LORELIBRARY_TEST_CLUSTER_ID=$(docker exec "$id" psql -U postgres -Atc 'SELECT system_identifier FROM pg_control_system()')
export LORELIBRARY_TEST_DATABASE_URL="postgresql://lore_library_test:$pw@127.0.0.1:$port/lore_library_test"
LORE_LIBRARY_MIGRATION_URL="$LORELIBRARY_TEST_ADMIN_URL dbname=lore_library_test" "$PY" -m lore_library.migrate
export PYTHONPATH="$PWD/lab:$PWD/tests:$PWD"
"$PY" -m pytest -p no:cacheprovider -q -s --tb=short tests/test_batch_replay.py "$@"

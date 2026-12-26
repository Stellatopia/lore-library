-- Deleting a network whose index was never fully cleaned must not lose the pending cleanup
-- with the network row (issue #485). ``network_index_document`` cascades away with the
-- network, so every still undeleted recorded copy — across all generations, failed builds
-- included, detached libraries included — is copied here in the deleting transaction, keeping
-- each item's attribution, the recorded failure basis, its originating ``build_id`` and the
-- verbatim ``incremental_attempt`` receipt state (NULL, empty, a saved receipt or a pending
-- deletion marker). Cleaned items (``deleted_at`` set, no ``cleanup_error``) are not
-- registered. Remote deletion itself is a later card; this table only preserves what a
-- targeted cleanup must still visit, readable across a restart, and a recorded receipt is
-- provenance, never a deletion authorization.
-- No foreign key on ``network_id``: the row it references is the one being deleted.

CREATE TABLE public.network_index_cleanup (
    network_id uuid NOT NULL,
    generation integer NOT NULL CHECK (generation >= 1),
    build_id uuid NOT NULL,
    item_key text NOT NULL CHECK (item_key <> ''),
    kind text NOT NULL CHECK (kind IN ('raw', 'wiki', 'relations')),
    library_id text NOT NULL CHECK (library_id <> ''),
    source_id text,
    path text NOT NULL CHECK (path <> ''),
    content_sha256 text NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    file_source text NOT NULL CHECK (file_source <> ''),
    track_id text,
    document_id text,
    status text NOT NULL CHECK (status IN ('pending', 'processed', 'failed')),
    error text,
    cleanup_error text,
    incremental_attempt jsonb,
    recorded_at timestamptz NOT NULL,
    PRIMARY KEY (network_id, generation, item_key)
);

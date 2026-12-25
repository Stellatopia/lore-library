-- Knowledge network LightRAG index builds (issue #150), isolated from phase 1 tables.
-- Each rebuild keeps its generation, counts, actual per-document outcome and skipped derived
-- content; `deleted_at` records which remote documents were removed from LightRAG.

CREATE TABLE public.network_index_build (
    id uuid PRIMARY KEY,
    network_id uuid NOT NULL REFERENCES public.network (id) ON DELETE CASCADE,
    generation integer NOT NULL CHECK (generation >= 1),
    status text NOT NULL CHECK (status IN ('running', 'succeeded', 'failed')),
    documents_total integer NOT NULL DEFAULT 0 CHECK (documents_total >= 0),
    documents_succeeded integer NOT NULL DEFAULT 0 CHECK (documents_succeeded >= 0),
    documents_failed integer NOT NULL DEFAULT 0 CHECK (documents_failed >= 0),
    skipped jsonb NOT NULL DEFAULT '[]'::jsonb,
    error text,
    started_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    UNIQUE (network_id, generation),
    CHECK (documents_succeeded + documents_failed <= documents_total)
);

CREATE TABLE public.network_index_document (
    build_id uuid NOT NULL REFERENCES public.network_index_build (id) ON DELETE CASCADE,
    network_id uuid NOT NULL REFERENCES public.network (id) ON DELETE CASCADE,
    generation integer NOT NULL CHECK (generation >= 1),
    item_key text NOT NULL CHECK (item_key <> ''),
    kind text NOT NULL CHECK (kind IN ('raw', 'wiki', 'relations')),
    library_id text NOT NULL CHECK (library_id <> ''),
    source_id text,
    path text NOT NULL CHECK (path <> ''),
    content_sha256 text NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    file_source text NOT NULL UNIQUE CHECK (file_source <> ''),
    track_id text,
    document_id text,
    status text NOT NULL CHECK (status IN ('pending', 'processed', 'failed')),
    error text,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    deleted_at timestamptz,
    PRIMARY KEY (build_id, item_key)
);

CREATE INDEX network_index_document_network_generation
    ON public.network_index_document (network_id, generation, deleted_at);

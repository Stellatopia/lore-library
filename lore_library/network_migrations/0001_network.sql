-- Knowledge network membership and source mapping (issue #149), isolated from phase 1 tables.
-- The migration ledger is public.network_schema_migration; phase 1 keeps public.schema_migration.

CREATE TABLE public.network (
    id uuid PRIMARY KEY,
    name text NOT NULL UNIQUE CHECK (name <> ''),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE public.network_library (
    network_id uuid NOT NULL REFERENCES public.network (id) ON DELETE CASCADE,
    library_id text NOT NULL CHECK (library_id <> ''),
    selected_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (network_id, library_id)
);

CREATE TABLE public.network_source (
    network_id uuid NOT NULL,
    library_id text NOT NULL,
    source_id text NOT NULL CHECK (source_id <> ''),
    path text NOT NULL CHECK (path <> ''),
    version bigint NOT NULL CHECK (version >= 1),
    content_sha256 text NOT NULL,
    title text,
    filename text,
    line_count integer NOT NULL CHECK (line_count >= 0),
    line_offset integer NOT NULL CHECK (line_offset >= 0),
    summary text,
    status text NOT NULL CHECK (status IN ('approved', 'pending')),
    recorded_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (network_id, library_id, source_id),
    UNIQUE (network_id, library_id, path),
    FOREIGN KEY (network_id, library_id)
        REFERENCES public.network_library (network_id, library_id) ON DELETE CASCADE
);

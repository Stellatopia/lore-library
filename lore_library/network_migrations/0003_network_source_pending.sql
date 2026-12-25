-- Unfinished source registration markers (issue #471).
-- An upload records a marker before committing its original; recording the pending mappings for
-- every associated network removes it in the same transaction. A marker left by a failed
-- registration keeps the original from being bulk-approved by a network's first selection.

CREATE TABLE public.network_source_pending (
    library_id text NOT NULL CHECK (library_id <> ''),
    source_id text NOT NULL CHECK (source_id <> ''),
    recorded_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (library_id, source_id)
);

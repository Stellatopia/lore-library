CREATE TABLE public.raw_source (
    id uuid PRIMARY KEY,
    library_id uuid NOT NULL REFERENCES public.library (id) ON DELETE RESTRICT,
    filename text NOT NULL CHECK (char_length(filename) BETWEEN 1 AND 255),
    format text NOT NULL CHECK (format IN ('md', 'csv', 'jsonl')),
    version integer NOT NULL DEFAULT 1 CHECK (version = 1),
    byte_size integer NOT NULL CHECK (byte_size BETWEEN 1 AND 1048576),
    line_count integer NOT NULL CHECK (line_count >= 1),
    sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    created_at timestamptz NOT NULL DEFAULT statement_timestamp()
);

CREATE INDEX raw_source_library ON public.raw_source (library_id, created_at, id);

CREATE TABLE public.wiki_article (
    library_id uuid NOT NULL REFERENCES public.library (id) ON DELETE RESTRICT,
    filename text NOT NULL CHECK (filename ~ '^[0-9]{2}-[a-z0-9]+(-[a-z0-9]+)*\.md$'),
    title text NOT NULL CHECK (char_length(title) BETWEEN 1 AND 300),
    content text NOT NULL,
    sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    citations integer NOT NULL CHECK (citations >= 0),
    unverified integer NOT NULL CHECK (unverified >= 0),
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    PRIMARY KEY (library_id, filename)
);

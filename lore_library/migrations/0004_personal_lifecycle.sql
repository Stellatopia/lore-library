-- Personal knowledge lifecycle (LL #50 B1). Additive: no existing row is rewritten.

-- An edition of a source is immutable; a replacement is a new row with the next version, so the
-- legacy "every source is version 1" guard becomes a positive-version guard. The scoped identity
-- lets lifecycle rows reference originals only within their own library.
ALTER TABLE public.raw_source DROP CONSTRAINT raw_source_version_check;
ALTER TABLE public.raw_source ADD CONSTRAINT raw_source_version_check CHECK (version >= 1);
ALTER TABLE public.raw_source ADD CONSTRAINT raw_source_scoped_identity UNIQUE (id, library_id);

-- The lifecycle of each original: current, superseded by its one successor, or removed by the
-- owner. Bytes and metadata of the original are never touched.
CREATE TABLE public.raw_source_lifecycle (
    source_id uuid NOT NULL,
    library_id uuid NOT NULL,
    status text NOT NULL DEFAULT 'current' CHECK (status IN ('current', 'superseded', 'removed')),
    revision integer NOT NULL DEFAULT 1 CHECK (revision >= 1),
    predecessor_source_id uuid,
    PRIMARY KEY (source_id, library_id),
    FOREIGN KEY (source_id, library_id)
        REFERENCES public.raw_source (id, library_id) ON DELETE CASCADE,
    FOREIGN KEY (predecessor_source_id, library_id)
        REFERENCES public.raw_source (id, library_id) ON DELETE SET NULL (predecessor_source_id),
    UNIQUE (predecessor_source_id)
);

INSERT INTO public.raw_source_lifecycle (source_id, library_id)
SELECT id, library_id FROM public.raw_source;

-- Revisions of one library's knowledge. knowledge_revision counts committed Wiki change sets and
-- is the ETag of every direct Wiki mutation; corpus_revision counts uploads, replacements and
-- removals; generation_corpus_revision is the corpus a generation was computed from.
CREATE TABLE public.library_knowledge_state (
    library_id uuid PRIMARY KEY REFERENCES public.library (id) ON DELETE CASCADE,
    knowledge_revision bigint NOT NULL DEFAULT 0 CHECK (knowledge_revision >= 0),
    corpus_revision bigint NOT NULL DEFAULT 0 CHECK (corpus_revision >= 0),
    generation_corpus_revision bigint CHECK (generation_corpus_revision >= 0)
);

-- Reconstruct the state of existing libraries from their own rows: every original was one upload
-- and an existing Wiki is one publication. The corpus such a legacy Wiki was generated from is
-- unknown and stays unknown.
INSERT INTO public.library_knowledge_state (library_id, knowledge_revision, corpus_revision)
SELECT l.id,
       CASE WHEN EXISTS (SELECT 1 FROM public.wiki_article w WHERE w.library_id = l.id) THEN 1 ELSE 0 END,
       (SELECT count(*) FROM public.raw_source r WHERE r.library_id = l.id)
FROM public.library l;

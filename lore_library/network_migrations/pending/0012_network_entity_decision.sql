-- #526. Stage outside the default plan until network migrations 0001 through 0011 are complete.
CREATE TABLE public.network_entity_decision (
    network_id uuid NOT NULL,
    pair_key bytea NOT NULL,
    left_ref jsonb NOT NULL,
    right_ref jsonb NOT NULL,
    left_library text GENERATED ALWAYS AS (left_ref->>'library_id') STORED NOT NULL,
    left_source text GENERATED ALWAYS AS (left_ref->>'source_id') STORED NOT NULL,
    right_library text GENERATED ALWAYS AS (right_ref->>'library_id') STORED NOT NULL,
    right_source text GENERATED ALWAYS AS (right_ref->>'source_id') STORED NOT NULL,
    left_alias text NOT NULL CHECK (left_alias <> ''),
    right_alias text NOT NULL CHECK (right_alias <> ''),
    left_meaning varchar(80),
    right_meaning varchar(80),
    decision text NOT NULL CHECK (decision IN ('same', 'different', 'pending')),
    source text NOT NULL CHECK (source IN ('model', 'user')),
    searchable boolean NOT NULL DEFAULT false,
    CHECK (NOT searchable OR (decision = 'same' AND source = 'user')),
    PRIMARY KEY (network_id, pair_key),
    CHECK (left_ref <> right_ref),
    FOREIGN KEY (network_id, left_library, left_source)
        REFERENCES public.network_source (network_id, library_id, source_id) ON DELETE CASCADE,
    FOREIGN KEY (network_id, right_library, right_source)
        REFERENCES public.network_source (network_id, library_id, source_id) ON DELETE CASCADE
);

CREATE INDEX network_entity_decision_left ON public.network_entity_decision
    (network_id, left_library, left_source);
CREATE INDEX network_entity_decision_right ON public.network_entity_decision
    (network_id, right_library, right_source);

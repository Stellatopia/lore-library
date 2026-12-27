-- #646. Existing verdicts retain their display names and require a separate opt-in.
ALTER TABLE public.network_entity_decision
    ADD COLUMN searchable boolean NOT NULL DEFAULT false,
    ADD COLUMN alias_revision bigint NOT NULL DEFAULT 0,
    ADD CONSTRAINT network_entity_searchable_same
        CHECK (NOT searchable OR (decision = 'same' AND source = 'user'));

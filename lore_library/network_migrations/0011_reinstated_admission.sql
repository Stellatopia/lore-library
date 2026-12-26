-- A still-applicable admission from an earlier selection can satisfy a reinstated source's
-- round without becoming a manual vote. Removing the membership removes this proof with it.
ALTER TABLE public.network_source
    ADD COLUMN reinstated_grant boolean NOT NULL DEFAULT false;

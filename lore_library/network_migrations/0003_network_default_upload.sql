-- Default upload library per knowledge network (issue #455). A network may have none; the
-- system upload flow marks one selected library, and a network never holds more than one.

ALTER TABLE public.network_library
    ADD COLUMN is_default boolean NOT NULL DEFAULT false;

CREATE UNIQUE INDEX network_library_one_default
    ON public.network_library (network_id) WHERE is_default;

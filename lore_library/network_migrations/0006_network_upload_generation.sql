-- Default upload library generations per knowledge network (issue #457 with #462 removal).
-- Removing a default upload library advances the generation so the next valid upload creates a
-- new ordinary personal library under a deterministic new name instead of reusing or colliding
-- with the removed one.

ALTER TABLE public.network
    ADD COLUMN upload_library_generation integer NOT NULL DEFAULT 0
    CHECK (upload_library_generation >= 0);

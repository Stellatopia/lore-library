-- How a source joined a knowledge network (issue #458).
-- Each mapping records whether this network uploaded the source directly or read it from a
-- library that already held it. The method belongs to the network, library, source and version
-- it was recorded for and is never inferred for a whole library.

ALTER TABLE public.network_source
    ADD COLUMN joined_via text NOT NULL DEFAULT 'library'
    CHECK (joined_via IN ('library', 'direct-upload'));

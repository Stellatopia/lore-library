-- Precise attribution of incrementally named index copies (issue #486). A raw
-- incremental copy's flat name mixes the approved version into the derivation;
-- recording that version when the name is first derived lets the deleted
-- network's targeted cleanup recompute the name exactly instead of guessing.
-- ``network_index_document`` records it, and the deleting transaction keeps it
-- with the pending copy in ``network_index_cleanup``. Nullable: rebuild-form
-- copies derive their name without a version, and copies recorded before this
-- migration keep no version, so their pending rows are refused, never guessed
-- away. No row here changes any already registered migration.

ALTER TABLE public.network_index_document ADD COLUMN naming_version integer;
ALTER TABLE public.network_index_cleanup ADD COLUMN naming_version integer;

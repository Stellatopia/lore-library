-- NULL permits a new submission. An object records an attempt even if the POST
-- response was lost. A returned track is a lookup hint until independently polled.
ALTER TABLE public.network_index_document ADD COLUMN incremental_attempt jsonb;
-- A pre-upgrade pending row cannot prove that no upload was attempted.
UPDATE public.network_index_document SET incremental_attempt = '{}'
WHERE status = 'pending' AND deleted_at IS NULL;

-- Targeted cleanup of a removed library's index documents (issue #464) records each
-- item's outcome and actual duration. A failed deletion keeps ``deleted_at`` unset and
-- names its error here, so a retry only picks up the remaining items.
ALTER TABLE public.network_index_document ADD COLUMN cleanup_error text;
ALTER TABLE public.network_index_document ADD COLUMN cleanup_ms integer;

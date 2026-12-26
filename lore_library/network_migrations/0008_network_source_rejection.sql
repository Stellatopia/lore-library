-- The rejection of one source ends its approval for every network (issue #475).
-- The record is keyed by the source identity of the holding library, not by any network
-- mapping: removing an association must not lose the reason or the rejecting network, and
-- a repeat cannot overwrite the saved reason.
CREATE TABLE public.network_source_rejection (
    library_id text NOT NULL CHECK (library_id <> ''),
    source_id text NOT NULL CHECK (source_id <> ''),
    version bigint NOT NULL CHECK (version >= 1),
    network_id uuid NOT NULL,
    reason text NOT NULL CHECK (reason <> ''),
    decided_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (library_id, source_id)
);

-- A rejected mapping is a final decision the pending and approved lists no longer offer.
ALTER TABLE public.network_source DROP CONSTRAINT network_source_status_check;
ALTER TABLE public.network_source
    ADD CONSTRAINT network_source_status_check CHECK (status IN ('approved', 'pending', 'rejected'));

-- A first-selection grant is not a manual vote on a pending shared source.
ALTER TABLE public.network_source ADD COLUMN explicit_vote boolean NOT NULL DEFAULT false;

-- Before this migration a later mapping was always inserted pending, so only a
-- manual confirmation could have approved it. Initial grants share the membership
-- transaction's timestamp. An ambiguous old initial grant is not proof of a vote.
UPDATE public.network_source s SET explicit_vote = true
  FROM public.network_library l
 WHERE (s.network_id, s.library_id) = (l.network_id, l.library_id)
   AND s.status = 'approved' AND s.recorded_at <> l.selected_at;

-- The receipt survives removal of a member's mapping. A retry cannot announce
-- activation of the same version twice, including after a lost mapping is repaired.
CREATE TABLE public.network_source_activation (
    library_id text NOT NULL,
    source_id text NOT NULL,
    version bigint NOT NULL CHECK (version >= 1),
    snapshot jsonb, -- NULL while this version still needs manual approval
    PRIMARY KEY (library_id, source_id, version)
);

-- Preserve pre-upgrade unanimous snapshots, including historical first selections.
-- A mixed set of initial grants and later votes cannot establish unanimity on a
-- previously pending submission; leave it for explicit confirmation.
WITH snapshots AS (
    SELECT s.*, jsonb_build_object(
        'source_id', s.source_id, 'path', s.path, 'version', s.version,
        'content_sha256', s.content_sha256, 'title', s.title, 'filename', s.filename,
        'line_count', s.line_count, 'line_offset', s.line_offset, 'summary', s.summary
    ) AS live
      FROM public.network_source s
), membership AS (
    SELECT library_id, count(*) AS required FROM public.network_library GROUP BY library_id
)
INSERT INTO public.network_source_activation (library_id, source_id, version, snapshot)
SELECT s.library_id, s.source_id, s.version, s.live
  FROM snapshots s JOIN membership m USING (library_id)
 WHERE s.status = 'approved'
   AND NOT EXISTS (SELECT 1 FROM public.network_source_pending p
                    WHERE (p.library_id, p.source_id) = (s.library_id, s.source_id))
 GROUP BY s.library_id, s.source_id, s.version, s.live, m.required
HAVING count(*) = m.required AND (bool_and(s.explicit_vote) OR bool_and(NOT s.explicit_vote));

-- Keep a pending round even if its original networks later leave. An automatic
-- grant in a newly associated network must not turn that round into historical data.
INSERT INTO public.network_source_activation (library_id, source_id, version)
SELECT DISTINCT library_id, source_id, version FROM public.network_source
ON CONFLICT DO NOTHING;

-- The old approve operation kept recorded_at unchanged. For an unreleased version
-- the initial grant cannot prove a vote. Expose it in the existing pending list.
UPDATE public.network_source s SET status = 'pending'
  FROM public.network_source_activation a
 WHERE (s.library_id, s.source_id, s.version) = (a.library_id, a.source_id, a.version)
   AND a.snapshot IS NULL AND s.status = 'approved' AND NOT s.explicit_vote;

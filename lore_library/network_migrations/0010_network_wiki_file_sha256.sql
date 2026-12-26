-- Historic builds did not record the Wiki front matter. Only a new build can attest it.
ALTER TABLE public.network_index_document ADD COLUMN wiki_file_sha256 text
    CHECK (wiki_file_sha256 IS NULL OR (kind = 'wiki' AND wiki_file_sha256 ~ '^[0-9a-f]{64}$'));

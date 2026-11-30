-- Per Knesset: documents by extraction status, chunks and embedded chunks. For the UI's Data
-- page, which would otherwise count millions of chunks on every load. Rebuilt by `dbt build`
-- (nightly, right after `structure`); `counted_at` says when.
with docs as (
    select
        knesset_num,
        count(*) as documents,
        count(*) filter (where status = 'done') as extracted,
        count(*) filter (where status = 'pending') as pending,
        count(*) filter (where status = 'failed') as failed,
        count(*) filter (where status like 'skipped%') as skipped
    from {{ source('text', 'documents') }}
    where knesset_num is not null
    group by 1
),

chunks as (
    select
        d.knesset_num,
        count(*) as chunks,
        count(*) filter (where c.embedding is not null) as embedded
    from {{ source('text', 'chunks') }} c
    join {{ source('text', 'documents') }} d using (doc_id)
    where d.knesset_num is not null
    group by 1
)

select
    docs.knesset_num,
    docs.documents,
    docs.extracted,
    docs.pending,
    docs.failed,
    docs.skipped,
    coalesce(chunks.chunks, 0) as chunks,
    coalesce(chunks.embedded, 0) as embedded,
    now() as counted_at
from docs
left join chunks using (knesset_num)

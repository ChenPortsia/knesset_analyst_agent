-- One row per committee session: length, agenda by item type, and from its protocol the words,
-- speakers, attendance and who chaired it. chair_kind compares the chairing person (the
-- protocol's יור tag, most words) with their committee position on the session date:
-- official (יו"ר ועדה), member, substitute_member (מ"מ חבר ועדה), other (an MK not on the
-- committee that day; mostly special committees, whose memberships the source lacks), cancelled
-- (status מבוטלת), unknown (held, but no protocol or no chair tag).
with protocol as (
    select distinct on (parent_id) parent_id as committee_session_id, doc_id
    from {{ source('text', 'documents') }}
    where parent_type = 'committee_session' and status = 'done' and group_type = 'פרוטוקול ועדה'
    order by parent_id, doc_id
),

speakers as (
    select p.committee_session_id, sp.speaker_raw, sp.role, sp.person_id,
           sum(sp.n_words) as words
    from protocol p
    join {{ source('text', 'section_speakers') }} sp using (doc_id)
    group by 1, 2, 3, 4
),

talk as (
    select committee_session_id, sum(words) as words, count(distinct speaker_raw) as n_speakers
    from speakers
    group by 1
),

chair as (
    select distinct on (committee_session_id)
        committee_session_id, person_id as chair_person_id, speaker_raw as chair_raw,
        words as chair_words,
        count(*) over (partition by committee_session_id) as n_chair_names
    from speakers
    where role = 'יור'
    order by committee_session_id, words desc
),

attendance as (
    select p.committee_session_id,
           count(*) filter (where pa.grp like 'חברי %') as n_members_present,
           count(*) filter (where pa.grp = 'מוזמנים') as n_guests
    from protocol p
    join {{ source('text', 'participants') }} pa using (doc_id)
    group by 1
),

items as (
    select session_id as committee_session_id,
           count(*) filter (where item_type_id = 2) as n_bill_items,
           count(*) filter (where item_type_id = 1) as n_query_items,
           count(*) filter (where item_type_id = 4) as n_motion_items,
           count(*) filter (where item_type_id = 11) as n_topic_items
    from {{ ref('fct_session_item') }}
    where session_type = 'committee'
    group by 1
),

roles as (
    select person_id, committee_id, position_desc, start_date, finish_date
    from {{ ref('fct_person_position') }}
    where committee_id is not null
)

select
    s.committee_session_id,
    s.committee_id,
    s.committee_name,
    s.knesset_num,
    s.start_date,
    s.type_desc,
    s.status_desc,
    case when extract(epoch from s.finish_date - s.start_date) between 60 and 54000
         then round(extract(epoch from s.finish_date - s.start_date) / 60)::int end
        as duration_min,
    s.n_items,
    coalesce(i.n_bill_items, 0) as n_bill_items,
    coalesce(i.n_query_items, 0) as n_query_items,
    coalesce(i.n_motion_items, 0) as n_motion_items,
    coalesce(i.n_topic_items, 0) as n_topic_items,
    p.doc_id is not null as has_protocol,
    t.words,
    t.n_speakers,
    a.n_members_present,
    a.n_guests,
    c.chair_person_id,
    coalesce(dp.full_name, c.chair_raw) as chair_name,
    c.chair_raw like 'מ"מ%' as chair_titled_acting,
    c.n_chair_names,
    round(c.chair_words::numeric / nullif(t.words, 0), 3) as chair_word_share,
    case
        when c.chair_person_id is null and s.status_desc = 'מבוטלת' then 'cancelled'
        when c.chair_person_id is null then 'unknown'
        when k.rank = 1 then 'official'
        when k.rank = 2 then 'member'
        when k.rank = 3 then 'substitute_member'
        else 'other'
    end as chair_kind,
    oc.official_chair_id,
    f.faction_name as chair_faction
from {{ ref('fct_committee_session') }} s
left join protocol p using (committee_session_id)
left join talk t using (committee_session_id)
left join chair c using (committee_session_id)
left join attendance a using (committee_session_id)
left join items i using (committee_session_id)
left join {{ ref('dim_person') }} dp on dp.person_id = c.chair_person_id
left join lateral (
    select min(case when r.position_desc = 'יו"ר ועדה' then 1
                    when r.position_desc in ('חבר ועדה', 'חברת ועדה') then 2
                    when r.position_desc like 'מ"מ%' then 3 end) as rank
    from roles r
    where r.person_id = c.chair_person_id and r.committee_id = s.committee_id
      and s.start_date >= r.start_date
      and s.start_date < coalesce(r.finish_date + interval '1 day', 'infinity')
) k on true
left join lateral (
    select r.person_id as official_chair_id
    from roles r
    where r.committee_id = s.committee_id and r.position_desc = 'יו"ר ועדה'
      and s.start_date >= r.start_date
      and s.start_date < coalesce(r.finish_date + interval '1 day', 'infinity')
    order by r.start_date desc
    limit 1
) oc on true
left join lateral (
    select pp.faction_name
    from {{ ref('fct_person_position') }} pp
    where pp.person_id = c.chair_person_id and pp.faction_name is not null
      and s.start_date >= pp.start_date
      and s.start_date < coalesce(pp.finish_date + interval '1 day', 'infinity')
    order by pp.start_date desc
    limit 1
) f on true

-- One row per committee per Knesset: its metadata, chairs, members, sessions and hours, agenda
-- by item type, bills it prepared, and how its sessions were chaired (official chair, member,
-- substitute member, other MK, unknown).
with sessions as (
    select
        committee_id,
        count(*) as sessions,
        count(*) filter (where has_protocol) as sessions_with_protocol,
        min(start_date) as first_session,
        max(start_date) as last_session,
        round(sum(duration_min) / 60.0, 1) as hours,
        percentile_cont(0.5) within group (order by duration_min) as median_duration_min,
        sum(n_items) as agenda_items,
        sum(n_bill_items) as bill_items,
        sum(n_query_items) as query_items,
        sum(n_motion_items) as motion_items,
        sum(n_topic_items) as topic_items,
        sum(words) as words,
        count(*) filter (where chair_kind = 'official') as chaired_official,
        count(*) filter (where chair_kind = 'member') as chaired_member,
        count(*) filter (where chair_kind = 'substitute_member') as chaired_substitute_member,
        count(*) filter (where chair_kind = 'other') as chaired_other,
        count(*) filter (where chair_kind = 'unknown') as chaired_unknown,
        count(*) filter (where chair_kind = 'cancelled') as cancelled_sessions
    from {{ ref('fct_committee_session_profile') }}
    group by 1
),

roles as (
    select
        pp.committee_id,
        string_agg(distinct p.full_name, ', ') filter (where pp.position_desc = 'יו"ר ועדה')
            as chairs,
        count(distinct pp.person_id) filter (where pp.position_desc in ('חבר ועדה', 'חברת ועדה'))
            as members,
        count(distinct pp.person_id) filter (where pp.position_desc like 'מ"מ%')
            as substitute_members
    from {{ ref('fct_person_position') }} pp
    left join {{ ref('dim_person') }} p using (person_id)
    where pp.committee_id is not null
    group by 1
),

bills as (
    select committee_id, count(*) as bills_prepared, count(*) filter (where is_passed) as bills_passed
    from {{ ref('fct_bill') }}
    where committee_id is not null
    group by 1
)

select
    c.committee_id,
    c.committee_name,
    c.knesset_num,
    c.category_desc,
    c.committee_type_desc,
    c.parent_committee_id,
    c.start_date,
    c.finish_date,
    r.chairs,
    coalesce(r.members, 0) as members,
    coalesce(r.substitute_members, 0) as substitute_members,
    coalesce(s.sessions, 0) as sessions,
    coalesce(s.sessions_with_protocol, 0) as sessions_with_protocol,
    s.first_session,
    s.last_session,
    s.hours,
    s.median_duration_min,
    coalesce(s.agenda_items, 0) as agenda_items,
    coalesce(s.bill_items, 0) as bill_items,
    coalesce(s.query_items, 0) as query_items,
    coalesce(s.motion_items, 0) as motion_items,
    coalesce(s.topic_items, 0) as topic_items,
    s.words,
    coalesce(b.bills_prepared, 0) as bills_prepared,
    coalesce(b.bills_passed, 0) as bills_passed,
    coalesce(s.chaired_official, 0) as chaired_official,
    coalesce(s.chaired_member, 0) as chaired_member,
    coalesce(s.chaired_substitute_member, 0) as chaired_substitute_member,
    coalesce(s.chaired_other, 0) as chaired_other,
    coalesce(s.chaired_unknown, 0) as chaired_unknown,
    coalesce(s.cancelled_sessions, 0) as cancelled_sessions
from {{ ref('dim_committee') }} c
left join sessions s using (committee_id)
left join roles r using (committee_id)
left join bills b using (committee_id)

-- One row per role usa-wa publishes (#527, #529), identified by its entity_id.
-- all_varchar gives '' for absent; nullif restores it, and a blank qualifier is
-- absence to PM's own guard too (enforce_role_forbids_qualifier btrims).
--
-- role_type is PM's slug from here on. usa-wa's slug passes through unchanged
-- unless PM's vocabulary files the office under another one (#974):
-- `president_of_the_senate` has no domain prefix, which rule 2 requires of a
-- non-jurisdictional type (docs/SCHEMA_INDEXES.md), and PM already types the
-- House's presiding officer, the Speaker, `chamber_leader`. The title carries
-- the office. published_role_type_unknown_to_pm checks the translated slug.
with role_type_map as (
    select * from (
        values
        ('president_of_the_senate', 'chamber_leader')
    ) as t (producer_slug, pm_slug)
),

roles as (
    select
        entity_id,
        nullif(trim(role_key), '') as role_key,
        nullif(trim(role_type), '') as role_type,
        nullif(trim(name), '') as name,
        nullif(trim(org_entity_id), '') as org_entity_id,
        nullif(trim(district), '') as district,
        nullif(trim(qualifier), '') as qualifier
    from {{ source('usa_wa', 'roles') }}
)

select
    r.entity_id,
    r.role_key,
    coalesce(m.pm_slug, r.role_type) as role_type,
    r.name,
    r.org_entity_id,
    r.district,
    r.qualifier
from roles as r
left join role_type_map as m on m.producer_slug = r.role_type

-- One row per span usa-wa publishes (#527), identified by its span_key (#525).
-- all_varchar gives '' for absent; nullif restores it. A date that does not cast
-- is null rather than an error, and a missing start is named in schema.yml.
-- membership_type (1.8.0, #671) is a closed vocabulary: an unknown value halts.
--
-- start_date is the one date PM stores for a span's start. It is valid_from,
-- except for a projected committee officer (#1011, usa-wa#727): a caucus names
-- its officers after the election, so under `dated` [valid_from,
-- valid_from_latest] is the window the decision fell in, and usa-wa's contract
-- has a one-date consumer take valid_from_latest where it differs. Member-elect
-- spans (chamber-*-elect) keep valid_from: their members are elected that day.
-- A valid_from_latest past valid_to is ignored: PM has no start <= end CHECK, so
-- taking it would land an inverted tenure silently (CR 1).
with spans as (
    select
        nullif(trim(span_key), '') as span_key,
        entity_id,
        nullif(trim(role_key), '') as role_key,
        nullif(trim(span_kind), '') as span_kind,
        try_cast(nullif(trim(valid_from), '') as date) as valid_from,
        try_cast(nullif(trim(valid_from_latest), '') as date) as valid_from_latest,
        try_cast(nullif(trim(valid_to), '') as date) as valid_to,
        nullif(trim(membership_type), '') as membership_type
    from {{ source('usa_wa', 'assignments') }}
)

select
    span_key,
    entity_id,
    role_key,
    valid_from,
    valid_to,
    membership_type,
    case
        when
            span_kind like 'committee-%-elect'
            and valid_from_latest is not null
            and (valid_to is null or valid_from_latest <= valid_to)
            then valid_from_latest
        else valid_from
    end as start_date
from spans

-- Identity only, same scope rule as desired_people: no crosswalk row is a
-- create; live or merged is in scope; archived or unresolvable is out.
--
-- `active` is what a create writes and nothing else (#1099): the manifest binds
-- it as `identity`, so an anchored org's flag is never compared and stays PM's
-- (#592). A flag usa-wa does not state takes PM's own default, TRUE, here: the
-- column is NOT NULL, and the dry run should show the value the INSERT writes.
select
    pm_id,
    producer_id,
    coalesce(active, true) as active
from {{ ref('int_org_identity') }}
where
    not is_tombstone
    and (resolution is null or resolution in ('live', 'merged'))

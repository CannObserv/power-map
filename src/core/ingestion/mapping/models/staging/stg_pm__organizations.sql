-- PM's own organizations.active (#592): the applier sets it when it creates an org
-- (#1099) and never updates it. Read only by
-- tests/org_active_divergence.sql, which names an org usa-wa's flag disagrees on.
select
    id,
    active,
    archived_at
from {{ source('pm', 'organizations') }}

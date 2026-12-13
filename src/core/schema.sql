-- Power Map — canonical DDL
-- All PKs are ULIDs (TEXT). All timestamps are TIMESTAMPTZ.
-- Requires PostgreSQL 15+ (NULLS NOT DISTINCT on unique indexes).
-- Apply with: psql -f schema.sql

-- Enable trigram similarity for duplicate detection
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- =============================================================================
-- Seed reconciliation (#458)
-- =============================================================================
-- Every seeded lookup below pairs a ULID `id` PK with a UNIQUE `slug`, and
-- every seed block conflicts on the PK alone. The admin Settings screen mints
-- identifier types and link types with an operator-supplied slug and a *fresh*
-- ULID, so a release that later seeds that slug collides on the slug, not on
-- the id: `ON CONFLICT (id)` never fires and the INSERT raises unique_violation.
--
-- That abort is not survivable. apply-schema.sh is ExecStartPre= on the API
-- unit, so a failed apply means the service does not start — mid-deploy, on a
-- release CI called green, triggered by state that exists only in production.
--
-- Called with the seed rows staged in a temp table, ahead of each seed INSERT.
-- Two outcomes per colliding slug:
--
--   the seeded id is free    re-id the operator's row onto it, re-pointing FK
--                            children first. Deleting the row instead would
--                            take the identifier values hanging off it.
--   the seeded id is taken   the release is *renaming* a slug onto one an
--                            operator already holds. The re-id has nowhere to
--                            land, so the occupant keeps its id, its children
--                            and its payload and only its slug moves aside, to
--                            `<slug>_superseded_<id>`. An operator merges the
--                            two afterwards; the apply does not abort.
--
-- The re-id is one statement on purpose. FK checks on a plain (NO ACTION)
-- reference fire at end of statement, so the child UPDATEs and the parent's new
-- id land together — as separate statements either half violates the FK.
--
-- Staging copies the target INCLUDING ALL, so a malformed seed row (a repeated
-- id, a value failing a CHECK) fails on the staging INSERT naming the real
-- constraint, rather than surfacing downstream as ON CONFLICT arbitration
-- ("cannot affect row a second time"). The DROP … IF EXISTS ahead of each
-- CREATE keeps a re-run working in the one non-transactional apply path
-- (a manual `psql -f`), where a mid-file abort leaves the staging
-- table alive in the session.
CREATE OR REPLACE FUNCTION reconcile_seeded_slugs(p_target regclass, p_seed regclass)
RETURNS integer
LANGUAGE plpgsql
AS $$
DECLARE
    v_seed     record;
    v_holder   text;
    v_taken    boolean;
    v_children text;
    v_moved    integer := 0;
BEGIN
    FOR v_seed IN EXECUTE format('SELECT id, slug FROM %s ORDER BY id', p_seed)
    LOOP
        EXECUTE format('SELECT id FROM %s WHERE slug = $1', p_target)
            INTO v_holder USING v_seed.slug;
        CONTINUE WHEN v_holder IS NULL OR v_holder = v_seed.id;

        EXECUTE format('SELECT EXISTS (SELECT 1 FROM %s WHERE id = $1)', p_target)
            INTO v_taken USING v_seed.id;

        IF v_taken THEN
            -- Assumes the parked name is free. It is derived from a slug the
            -- occupant does not hold and a ULID nothing else carries, so a
            -- collision needs a row literally named after another row's id.
            EXECUTE format('UPDATE %s SET slug = $1 WHERE id = $2', p_target)
                USING v_seed.slug || '_superseded_' || lower(v_holder), v_holder;
            RAISE WARNING
                '% row % holds seeded slug % and the seeded id % is taken — slug parked aside',
                p_target, v_holder, v_seed.slug, v_seed.id;
        ELSE
            SELECT string_agg(
                       format('c%s AS (UPDATE %s SET %I = $2 WHERE %I = $1)',
                              fk.ord, fk.child, fk.col, fk.col),
                       ', ')
              INTO v_children
              FROM (
                    SELECT row_number() OVER (ORDER BY c.oid) AS ord,
                           c.conrelid::regclass                AS child,
                           a.attname                           AS col
                      FROM pg_constraint c
                      JOIN pg_attribute a
                        ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
                     WHERE c.contype = 'f'
                       AND c.confrelid = p_target
                       AND cardinality(c.confkey) = 1
                       AND (SELECT attname FROM pg_attribute
                             WHERE attrelid = c.confrelid AND attnum = c.confkey[1]) = 'id'
                   ) fk;

            EXECUTE CASE WHEN v_children IS NULL THEN '' ELSE 'WITH ' || v_children || ' ' END
                    || format('UPDATE %s SET id = $2 WHERE id = $1', p_target)
                USING v_holder, v_seed.id;
            RAISE NOTICE '% row % re-idd onto seeded id % (slug %)',
                p_target, v_holder, v_seed.id, v_seed.slug;
        END IF;

        v_moved := v_moved + 1;
    END LOOP;

    RETURN v_moved;
END;
$$;

-- =============================================================================
-- Lookup / Reference Tables
-- =============================================================================

CREATE TABLE IF NOT EXISTS link_types (
    id           TEXT        PRIMARY KEY,
    slug         TEXT        NOT NULL UNIQUE,
    display_name TEXT        NOT NULL,
    is_social    BOOLEAN     NOT NULL DEFAULT FALSE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Each row is a (entity_type × identifier_type) pairing.
-- slug is globally unique; 'org_wa_pdc' and 'person_wa_pdc' are distinct entries.
-- Role definitions carry identifiers too since #808 (role_cannabis_observer).
CREATE TABLE IF NOT EXISTS entity_identifier_types (
    id           TEXT        PRIMARY KEY,
    entity_type  TEXT        NOT NULL
                             CHECK (entity_type IN ('organization', 'person', 'role', 'role_assignment', 'jurisdiction')),
    slug         TEXT        NOT NULL UNIQUE,
    display_name TEXT        NOT NULL,           -- short: "UBI", "SSN", "WA PDC"
    full_name    TEXT        NOT NULL,           -- long:  "Washington Unified Business Identifier"
    is_internal  BOOLEAN     NOT NULL DEFAULT FALSE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS entity_event_types (
    id                      TEXT PRIMARY KEY,
    slug                    TEXT UNIQUE NOT NULL,
    display_name            TEXT NOT NULL,
    applies_to              TEXT NOT NULL
                            CHECK (applies_to IN ('person', 'organization', 'both')),
    requires_year           BOOLEAN NOT NULL DEFAULT FALSE,
    requires_linked_entity  BOOLEAN NOT NULL DEFAULT FALSE,
    constraints             JSONB,   -- reserved: per-type validation rules (future use)
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- =============================================================================
-- Jurisdiction Lookup Tables
-- =============================================================================

CREATE TABLE IF NOT EXISTS jurisdiction_types (
    id           TEXT        PRIMARY KEY,
    slug         TEXT        NOT NULL UNIQUE,
    display_name TEXT        NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Relationship types for the jurisdiction graph.
-- category: spatial | governance | functional | lineage
-- symmetric: TRUE means querying (from_id=$id OR to_id=$id) is correct at
--   application level — the edge exists once in the DB, reads both ways.
CREATE TABLE IF NOT EXISTS jurisdiction_relationship_types (
    id           TEXT        PRIMARY KEY,
    slug         TEXT        NOT NULL UNIQUE,
    display_name TEXT        NOT NULL,
    category     TEXT        NOT NULL
                             CHECK (category IN ('spatial', 'governance', 'functional', 'lineage')),
    is_symmetric BOOLEAN     NOT NULL DEFAULT FALSE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- =============================================================================
-- BCP 47 / ISO 15924 lookup tables (issue #123, Phase 2-prep)
-- Seeded by scripts/seed_locales_scripts.py from langcodes + pycountry.
-- Validation source for person_names.locale and person_names.script.
-- pg_trgm GIN indexes power the typeahead's substring search.
-- =============================================================================

CREATE TABLE IF NOT EXISTS bcp47_locales (
    code         TEXT        PRIMARY KEY,
    language     TEXT        NOT NULL,
    script       TEXT,
    region       TEXT,
    display_name TEXT        NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_bcp47_locales_code_trgm
    ON bcp47_locales USING GIN (code gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_bcp47_locales_display_name_trgm
    ON bcp47_locales USING GIN (display_name gin_trgm_ops);

CREATE TABLE IF NOT EXISTS iso15924_scripts (
    code         TEXT        PRIMARY KEY,
    numeric_code SMALLINT    NOT NULL UNIQUE,
    name         TEXT        NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_iso15924_scripts_code_trgm
    ON iso15924_scripts USING GIN (code gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_iso15924_scripts_name_trgm
    ON iso15924_scripts USING GIN (name gin_trgm_ops);

-- =============================================================================
-- Addresses
-- =============================================================================

CREATE TABLE IF NOT EXISTS addresses (
    id             TEXT             PRIMARY KEY,
    raw_input      TEXT,                         -- original string before standardization
    standardized   TEXT,                         -- single-line form returned by API
    address_line_1 TEXT,
    address_line_2 TEXT,
    city           TEXT,
    region         TEXT,                         -- state / province
    postal_code    TEXT,
    country        TEXT             NOT NULL DEFAULT 'US',
    latitude       DOUBLE PRECISION,
    longitude      DOUBLE PRECISION,
    components     JSONB,
    -- #595: why the row has, or lacks, a standardized form; NULL = unknown
    -- (pre-#595). Reconciled and backfilled by the #595 block at the end.
    standardization_status     TEXT CHECK (standardization_status IN (
        'standardized', 'declined', 'unavailable', 'rejected', 'unsupported',
        'no_result', 'local')),
    standardization_checked_at TIMESTAMPTZ,
    created_at     TIMESTAMPTZ      NOT NULL DEFAULT NOW(),
    updated_at     TIMESTAMPTZ      NOT NULL DEFAULT NOW()
);

-- Polymorphic join: links any entity to one or more addresses with a typed relationship.
-- valid_from/valid_until (#181): valid-time window; NULL = open-ended on that side.
-- Overlapping windows are legitimate (mailing + physical simultaneously; two offices).
CREATE TABLE IF NOT EXISTS entity_addresses (
    id           TEXT        PRIMARY KEY,
    entity_type  TEXT        NOT NULL CHECK (entity_type IN ('organization', 'person', 'role', 'jurisdiction')),
    entity_id    TEXT        NOT NULL,
    address_id   TEXT        NOT NULL REFERENCES addresses(id),
    address_type TEXT        NOT NULL CHECK (address_type IN ('mailing', 'physical', 'other')),
    display_name TEXT,                           -- optional label, e.g. "Seattle Office"
    valid_from   DATE,
    valid_until  DATE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_ea_validity
        CHECK (valid_from IS NULL OR valid_until IS NULL OR valid_from <= valid_until)
);

CREATE INDEX IF NOT EXISTS idx_entity_addresses_entity
    ON entity_addresses(entity_type, entity_id);

-- Typed association between an organization and a jurisdiction.
-- display_name is a verb phrase for SVO rendering:
--   "{org} {display_name} {jurisdiction}" → "WA Legislature is governed by Washington State"
CREATE TABLE IF NOT EXISTS organization_jurisdiction_affiliation_types (
    id           TEXT        PRIMARY KEY,
    slug         TEXT        NOT NULL UNIQUE,
    display_name TEXT        NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Typed office/kind classifier for roles (#261). Lets "all Representatives",
-- "all Senators" aggregate reliably across districts/chambers/states without
-- matching free-text titles. FK'd from roles.role_type_id (added by migration).
CREATE TABLE IF NOT EXISTS role_types (
    id           TEXT        PRIMARY KEY,
    slug         TEXT        NOT NULL UNIQUE,
    display_name TEXT        NOT NULL,
    -- Advisory intent (#268): a producer should attach this office with a
    -- jurisdiction (structural-tuple match). A hint for producers, not enforced
    -- by resolve_role.
    expects_jurisdiction BOOLEAN NOT NULL DEFAULT FALSE,
    -- Enforced (#273): a districted seat of this office needs a qualifier
    -- (e.g. a per-position House seat). resolve_role REJECTS a jurisdictional
    -- observation of this office with a NULL qualifier — kills the #267
    -- positionless-seat mint. Unlike expects_jurisdiction, this IS enforced.
    requires_qualifier BOOLEAN NOT NULL DEFAULT FALSE,
    -- Enforced (#302): the symmetric guard. requires_qualifier=FALSE only
    -- *permits* a NULL qualifier; it does not forbid a value. A positionless
    -- office (an at-large seat, whose seats were fungible and undesignated) must
    -- also REJECT a qualifier, or a stray one mints a second, self-contradictory
    -- role for the district — the same spurious-seat failure #267/#273 close from
    -- the other direction. Mutually exclusive with requires_qualifier.
    forbids_qualifier BOOLEAN NOT NULL DEFAULT FALSE,
    CONSTRAINT chk_role_type_qualifier_policy
        CHECK (NOT (requires_qualifier AND forbids_qualifier)),
    -- Audited, not enforced (#506): how many people may hold one role of this
    -- type at a time. `single` = one seat, one holder (a senator, a positioned
    -- House seat); `shared` = no claim (at-large seats are N concurrent holders
    -- on one role, #302). scripts/audit_seat_occupancy.py reads it. Never a
    -- constraint: an exclusion would refuse the data, an audit reports it.
    occupancy    TEXT        NOT NULL DEFAULT 'shared',
    CONSTRAINT chk_role_type_occupancy CHECK (occupancy IN ('single', 'shared')),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- =============================================================================
-- Core Entities
-- =============================================================================

CREATE TABLE IF NOT EXISTS organizations (
    id          TEXT        PRIMARY KEY,
    active      BOOLEAN     NOT NULL DEFAULT TRUE,
    parent_id   TEXT        REFERENCES organizations(id),
    CONSTRAINT chk_no_self_parent CHECK (id <> parent_id),
    notes       TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    archived_at TIMESTAMPTZ
);

-- One row per name variant (legal, dba, former only); exactly one may have is_canonical = TRUE
CREATE TABLE IF NOT EXISTS organization_names (
    id              TEXT        PRIMARY KEY,
    organization_id TEXT        NOT NULL REFERENCES organizations(id),
    name            TEXT        NOT NULL,
    name_type       TEXT        NOT NULL DEFAULT 'legal'
                                CHECK (name_type IN ('legal', 'dba', 'former')),
    is_canonical    BOOLEAN     NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- One canonical name per org (regardless of type)
CREATE UNIQUE INDEX IF NOT EXISTS uq_org_canonical_name
    ON organization_names(organization_id)
    WHERE is_canonical = TRUE;

-- Acronyms are a separate concept from names; one canonical acronym per org
CREATE TABLE IF NOT EXISTS organization_acronyms (
    id              TEXT        PRIMARY KEY,
    organization_id TEXT        NOT NULL REFERENCES organizations(id),
    acronym         TEXT        NOT NULL,
    is_canonical    BOOLEAN     NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_org_canonical_acronym
    ON organization_acronyms(organization_id)
    WHERE is_canonical = TRUE;

-- Display name view: "Name (Acronym)" when both exist, else whichever is present.
-- Clean two-table join; no LATERAL, no name_type filters.
-- Used by all admin queries that show an org name for display (not editing).
CREATE OR REPLACE VIEW v_org_display_names AS
SELECT o.id AS organization_id,
       COALESCE(n.name || ' (' || a.acronym || ')', n.name, a.acronym) AS display_name
FROM organizations o
LEFT JOIN organization_names n
    ON n.organization_id = o.id AND n.is_canonical = TRUE
LEFT JOIN organization_acronyms a
    ON a.organization_id = o.id AND a.is_canonical = TRUE
;

CREATE TABLE IF NOT EXISTS people (
    id                TEXT        PRIMARY KEY,
    personal_pronouns TEXT,
    notes             TEXT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    archived_at       TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS person_names (
    id           TEXT        PRIMARY KEY,
    person_id    TEXT        NOT NULL REFERENCES people(id),
    name         TEXT        NOT NULL,
    name_type    TEXT        NOT NULL DEFAULT 'legal'
                             CHECK (name_type IN (
                                 'legal','preferred','alias','former','initials',
                                 'maiden','religious','stage',
                                 'deadname',
                                 'reading','romanization','mrz',
                                 -- Issue #135: a form of the person's own name
                                 -- they use or are known by (#857 narrowed it).
                                 'variant',
                                 -- Issue #857: a spelling the person does not
                                 -- use, kept only so search finds them.
                                 'misspelling'
                             )),
    is_canonical BOOLEAN     NOT NULL DEFAULT FALSE,

    -- i18n / cultural-awareness metadata (issue #121, Phase 1)
    locale              TEXT,                       -- BCP 47, e.g. 'en-US','zh-Hant-TW'
    script              TEXT,                       -- ISO 15924, e.g. 'Latn','Hant','Hans','Kana'
    sort_as             TEXT,                       -- explicit collation key; NULL → use `name`
    visibility          TEXT NOT NULL DEFAULT 'public'
                        CHECK (visibility IN ('public','legal_only','hidden')),
    -- Name-family edge (#121). Points a `reading` (furigana) or `romanization`
    -- (pinyin, romaji) row at the name row it renders. This is how PM models
    -- "these two rows are the same name written differently" — an explicit FK
    -- between rows, NOT an implied grouping of rows that happen to share
    -- (name_type, locale, script).
    --
    -- Load-bearing for #308: because families are edges, narrowing
    -- uq_person_canonical_name to (person_id) costs nothing. A Japanese legal
    -- name and its romaji rendering are two rows joined by reading_of_id, of
    -- two different name_types, of which exactly one is the display pointer —
    -- which is the correct answer and was never expressible by "one canonical
    -- per (name_type, locale, script)".
    --
    -- ON DELETE CASCADE: a reading cannot outlive the name it reads.
    reading_of_id       TEXT REFERENCES person_names(id) ON DELETE CASCADE,

    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Bootstrap form of the canonical-name index. The migration section drops this
-- and recreates it keyed on (person_id) alone — the display-pointer shape
-- (#308). Kept here so fresh DBs and pre-#121 DBs both parse this file
-- successfully; the migration block converges either starting state in a single
-- apply_schema run, since this two-column form also fails its "already
-- re-keyed?" guard.
CREATE UNIQUE INDEX IF NOT EXISTS uq_person_canonical_name
    ON person_names(person_id, name_type)
    WHERE is_canonical = TRUE;

-- Structured name parts, sidecar to person_names (issue #121).
-- 1:0..1 with person_names — each name row optionally has its own decomposition.
-- Multiple decompositions per person are intentional: a Hant `legal` row and a
-- Latn `romanization` row each carry their own parts, not a shared set.
-- Never auto-parsed; populated only when an upstream source provides structure.
CREATE TABLE IF NOT EXISTS person_name_parts (
    person_name_id      TEXT        PRIMARY KEY
                                    REFERENCES person_names(id) ON DELETE CASCADE,
    given_names         TEXT[],
    family_names        TEXT[],
    additional_names    TEXT[],
    honorific_prefix    TEXT,
    honorific_suffix    TEXT,
    primary_identifier  TEXT
                        CHECK (primary_identifier IS NULL
                               OR primary_identifier IN ('family','given','patronymic','mononym')),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Display name view: canonical name for a person.
-- Used by all admin queries that show a person name for display (not editing).
-- Bootstrap form (no visibility filter, sort_key = name). The migration
-- section CREATE OR REPLACEs this with the visibility-aware + sort_as-aware
-- form after the per-column ADD COLUMN blocks add `visibility` and
-- `sort_as`. Column count + types must match the post-migration form so
-- CREATE OR REPLACE VIEW succeeds on already-migrated DBs.
CREATE OR REPLACE VIEW v_person_display_names AS
SELECT p.id AS person_id,
       n.name AS display_name,
       n.name AS sort_key
FROM people p
LEFT JOIN person_names n
    ON n.person_id = p.id
   AND n.is_canonical = TRUE
;

-- Role = position definition at an organization (independent of who holds it or when)
CREATE TABLE IF NOT EXISTS roles (
    id              TEXT        PRIMARY KEY,
    organization_id TEXT        NOT NULL REFERENCES organizations(id),
    title           TEXT        NOT NULL,
    notes           TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    archived_at     TIMESTAMPTZ
);

-- Role assignment = person occupying a role during a time window
CREATE TABLE IF NOT EXISTS role_assignments (
    id         TEXT        PRIMARY KEY,
    person_id  TEXT        NOT NULL REFERENCES people(id),
    role_id    TEXT        NOT NULL REFERENCES roles(id),

    is_current BOOLEAN     NOT NULL DEFAULT FALSE,
    start_date DATE,                             -- nullable: unknown start is valid
    end_date   DATE,                             -- nullable: NULL + is_current = ongoing

    -- Cannot be current AND have an end date
    CONSTRAINT chk_current_no_end_date CHECK (NOT is_current OR end_date IS NULL),

    -- Email, phone → contact_methods; profile URL → urls (url_type = 'profile')

    notes       TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    archived_at TIMESTAMPTZ,

    -- #671: the role's own holder, or someone serving under that holder. Only
    -- `principal` counts toward a seat's capacity (the D7 occupancy audit).
    membership_type TEXT NOT NULL DEFAULT 'principal',
    CONSTRAINT chk_ra_membership_type
        CHECK (membership_type IN ('principal', 'substitute', 'ex_officio', 'acting'))
);

-- Migration (#671): `CREATE TABLE IF NOT EXISTS` no-ops on an existing table,
-- so the column arrives here (every existing row is its role's own holder) and
-- its CHECK is reconciled by name.
ALTER TABLE role_assignments
    ADD COLUMN IF NOT EXISTS membership_type TEXT NOT NULL DEFAULT 'principal';

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'role_assignments'::regclass AND conname = 'chk_ra_membership_type'
    ) THEN
        ALTER TABLE role_assignments ADD CONSTRAINT chk_ra_membership_type
            CHECK (membership_type IN ('principal', 'substitute', 'ex_officio', 'acting'));
    END IF;
END $$;

-- Prevent duplicate role definitions per org (case-insensitive title).
-- Archived roles are excluded so a re-created role is never blocked.
-- NOTE: index creation is skipped (with a warning) if duplicate rows exist.
-- If the index fails to create, merge the duplicate roles (admin role merge,
-- which re-homes their assignments and ancillary), then re-run apply_schema.
--
-- SUPERSEDED by the #261 role-uniqueness split further below (search
-- "Role structural fields"): that migration DROPs this pre-#261 form and
-- recreates uq_role_org_title with an added `jurisdiction_id IS NULL` predicate
-- (plus the structural index uq_role_structural). This block still creates the old form on
-- a fresh DB; the migration replaces it in the same apply. Kept here because the
-- predicate below can't reference jurisdiction_id, which doesn't exist yet at
-- this point in the file.
DO $$ BEGIN
    CREATE UNIQUE INDEX IF NOT EXISTS uq_role_org_title
        ON roles (organization_id, lower(title))
        WHERE archived_at IS NULL;
EXCEPTION WHEN unique_violation THEN
    RAISE WARNING
        'uq_role_org_title not created: duplicate (organization_id, title) rows exist. '
        'Merge the duplicate roles (admin role merge) then re-apply schema.';
END $$;

-- Prevent duplicate assignments: same person+role+start_date is always a duplicate.
-- NULLS NOT DISTINCT treats NULL start_date as a known value (unknown-start is unique).
-- Archived assignments are excluded so re-creating an archived record is allowed.
-- Replaces uq_role_assignment_current (strictly stronger).
DROP INDEX IF EXISTS uq_role_assignment_current;

DO $$ BEGIN
    CREATE UNIQUE INDEX IF NOT EXISTS uq_role_assignment_person_role_start
        ON role_assignments (person_id, role_id, start_date) NULLS NOT DISTINCT
        WHERE archived_at IS NULL;
EXCEPTION WHEN unique_violation THEN
    RAISE WARNING
        'uq_role_assignment_person_role_start not created: duplicate (person_id, role_id, '
        'start_date) rows exist. Archive the redundant assignment then re-apply schema.';
END $$;

-- =============================================================================
-- Role-Assignment relationships (#301)
--
-- A directional, temporal edge between two role_assignments: the staffer's
-- assignment (from) serves a principal legislator's seat assignment (to). The
-- flat role model cannot hold a person->person staff relationship; this edge
-- does, while preserving the object assignment context (org, role, window) on
-- both sides. Biennium turnover = new assignments on both sides = a new edge.
-- =============================================================================

-- Governed vocabulary of assignment-relationship kinds (mirrors
-- jurisdiction_relationship_types). is_symmetric kept for catalog parity; the
-- seeded staff_of type is strictly directional (from = staffer, to = principal).
CREATE TABLE IF NOT EXISTS role_assignment_relationship_types (
    id           TEXT        PRIMARY KEY,
    slug         TEXT        NOT NULL UNIQUE,
    display_name TEXT        NOT NULL,
    description  TEXT,
    is_symmetric BOOLEAN     NOT NULL DEFAULT FALSE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

DROP TABLE IF EXISTS pg_temp._seed_role_assignment_relationship_types;
CREATE TEMP TABLE _seed_role_assignment_relationship_types (LIKE role_assignment_relationship_types INCLUDING ALL);

INSERT INTO _seed_role_assignment_relationship_types (id, slug, display_name, description, is_symmetric) VALUES
    ('01KYZC3AJM0G638CTPS4QAEJF0', 'staff_of', 'Staff Of',
     'from = staffer''s assignment serves to = principal legislator''s seat assignment', FALSE);

SELECT reconcile_seeded_slugs('role_assignment_relationship_types', '_seed_role_assignment_relationship_types');

INSERT INTO role_assignment_relationship_types (id, slug, display_name, description, is_symmetric)
SELECT id, slug, display_name, description, is_symmetric
FROM _seed_role_assignment_relationship_types
ON CONFLICT (id) DO UPDATE SET
    slug         = EXCLUDED.slug,
    display_name = EXCLUDED.display_name,
    description  = EXCLUDED.description,
    is_symmetric = EXCLUDED.is_symmetric;

DROP TABLE _seed_role_assignment_relationship_types;

-- Directional temporal edge. valid_from/valid_until is the edge's OWN window,
-- independent of but bounded by both endpoint assignment windows. Enforced by the
-- app guard (check_edge_within_assignments) on admin/direct writes only — the
-- observation path records freely (mirrors #307); the daily audit reconciles drift.
-- There is deliberately NO blanket DB invariant trigger (it would block that
-- record-freely contract). The window IS cascade-clamped by
-- trg_cascade_assignment_relationships when an endpoint window shrinks/archives.
-- ON DELETE CASCADE is only a hard-delete backstop; merges re-home edges onto the
-- survivor before the losing assignment's DELETE (src/core/ancillary_migrate.py).
-- source_key_id's FK to api_keys is added by a reconciliation ALTER after the
-- api_keys table is defined (forward references fail in the batched apply).
CREATE TABLE IF NOT EXISTS role_assignment_relationships (
    id                 TEXT        PRIMARY KEY,
    from_assignment_id TEXT        NOT NULL REFERENCES role_assignments(id) ON DELETE CASCADE,
    to_assignment_id   TEXT        NOT NULL REFERENCES role_assignments(id) ON DELETE CASCADE,
    rel_type_id        TEXT        NOT NULL REFERENCES role_assignment_relationship_types(id),
    valid_from         DATE,
    valid_until        DATE,
    source_key_id      TEXT,
    notes              TEXT,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    archived_at        TIMESTAMPTZ,
    CONSTRAINT chk_no_self_rel_assignment CHECK (from_assignment_id <> to_assignment_id),
    CONSTRAINT chk_edge_valid_range
        CHECK (valid_from IS NULL OR valid_until IS NULL OR valid_from <= valid_until)
);

-- Identity / refine-in-place key: one active edge per (from, to, rel_type).
CREATE UNIQUE INDEX IF NOT EXISTS uq_assignment_relationship_identity
    ON role_assignment_relationships (from_assignment_id, to_assignment_id, rel_type_id)
    WHERE archived_at IS NULL;

CREATE INDEX IF NOT EXISTS idx_assignment_relationships_from
    ON role_assignment_relationships (from_assignment_id);
CREATE INDEX IF NOT EXISTS idx_assignment_relationships_to
    ON role_assignment_relationships (to_assignment_id);
CREATE INDEX IF NOT EXISTS idx_assignment_relationships_type
    ON role_assignment_relationships (rel_type_id);

-- =============================================================================
-- Role capacity periods (#671)
--
-- How many principals a role seats at once, per period: a property of the seat
-- over time (the 1889 Senate's LD-19 seated five, then one), not of its type and
-- not of one tenure. Landed from usa-wa's `role_periods` by the applier, which
-- owns every row under an in-scope role. Read only by the seat-occupancy audit;
-- a role with no covering period falls back to `role_types.occupancy`.
--
-- Two date conventions, on purpose: a period's `valid_to` is its last day,
-- INCLUSIVE (periods tile next.valid_from = prev.valid_to + 1 day), while an
-- assignment's `end_date` is a handoff date read as exclusive. A period never
-- writes or derives `roles.established_on` / `abolished_on`.
-- =============================================================================

CREATE TABLE IF NOT EXISTS role_capacity_periods (
    id          TEXT        PRIMARY KEY,
    role_id     TEXT        NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
    valid_from  DATE        NOT NULL,
    valid_to    DATE,                        -- last day, INCLUSIVE; NULL = open
    max_holders INTEGER,                     -- NULL = no limit
    archived_at TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_capacity_period_range
        CHECK (valid_to IS NULL OR valid_from <= valid_to),
    CONSTRAINT chk_capacity_period_max
        CHECK (max_holders IS NULL OR max_holders > 0)
);

COMMENT ON COLUMN role_capacity_periods.valid_to IS
    'Last day of the period, inclusive; NULL = open. Unlike role_assignments.end_date, a handoff date read as exclusive.';
COMMENT ON COLUMN role_capacity_periods.max_holders IS
    'Most principals the role seats at once in this period; NULL = no limit.';

-- One live period per role and start: the applier's key (#671).
CREATE UNIQUE INDEX IF NOT EXISTS uq_role_capacity_period_start
    ON role_capacity_periods (role_id, valid_from) WHERE archived_at IS NULL;

-- =============================================================================
-- Jurisdiction Entities (#168)
-- =============================================================================

CREATE TABLE IF NOT EXISTS jurisdictions (
    id            TEXT        PRIMARY KEY,
    slug          TEXT        NOT NULL UNIQUE,
    name          TEXT        NOT NULL,
    type_id       TEXT        NOT NULL REFERENCES jurisdiction_types(id),
    valid_from    DATE,
    valid_until   DATE,
    recorded_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    superseded_at TIMESTAMPTZ,
    notes         TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    archived_at   TIMESTAMPTZ,
    CONSTRAINT chk_jurisdiction_valid_range
        CHECK (valid_from IS NULL OR valid_until IS NULL OR valid_from <= valid_until)
);

CREATE INDEX IF NOT EXISTS idx_jurisdictions_type_id
    ON jurisdictions(type_id);

-- Typed, bitemporal edges in the jurisdiction graph.
-- For symmetric rel_types (is_symmetric=TRUE on jurisdiction_relationship_types),
-- query both directions: WHERE (from_id = $id OR to_id = $id).
CREATE TABLE IF NOT EXISTS jurisdiction_relationships (
    id            TEXT        PRIMARY KEY,
    from_id       TEXT        NOT NULL REFERENCES jurisdictions(id),
    to_id         TEXT        NOT NULL REFERENCES jurisdictions(id),
    rel_type_id   TEXT        NOT NULL REFERENCES jurisdiction_relationship_types(id),
    valid_from    DATE,
    valid_until   DATE,
    recorded_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    superseded_at TIMESTAMPTZ,
    notes         TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_no_self_rel CHECK (from_id <> to_id),
    CONSTRAINT chk_rel_valid_range
        CHECK (valid_from IS NULL OR valid_until IS NULL OR valid_from <= valid_until)
);

CREATE INDEX IF NOT EXISTS idx_jurisdiction_rels_from
    ON jurisdiction_relationships(from_id);
CREATE INDEX IF NOT EXISTS idx_jurisdiction_rels_to
    ON jurisdiction_relationships(to_id);
CREATE INDEX IF NOT EXISTS idx_jurisdiction_rels_type
    ON jurisdiction_relationships(rel_type_id);

CREATE OR REPLACE VIEW v_jurisdiction_display_names AS
SELECT j.id   AS jurisdiction_id,
       j.name AS display_name,
       j.slug
FROM jurisdictions j;

-- Placed here (after jurisdictions) because of the FK to jurisdictions(id).
CREATE TABLE IF NOT EXISTS organization_jurisdiction_affiliations (
    id                   TEXT        PRIMARY KEY,
    organization_id      TEXT        NOT NULL REFERENCES organizations(id),
    jurisdiction_id      TEXT        NOT NULL REFERENCES jurisdictions(id),
    affiliation_type_id  TEXT        NOT NULL
                                     REFERENCES organization_jurisdiction_affiliation_types(id),
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_org_jur_affiliation
    ON organization_jurisdiction_affiliations(organization_id, jurisdiction_id, affiliation_type_id);

CREATE INDEX IF NOT EXISTS idx_org_jur_affiliations_org
    ON organization_jurisdiction_affiliations(organization_id);

CREATE INDEX IF NOT EXISTS idx_org_jur_affiliations_jur
    ON organization_jurisdiction_affiliations(jurisdiction_id);

-- =============================================================================
-- Polymorphic Tables
-- =============================================================================

-- Phone numbers and email addresses for any entity
CREATE TABLE IF NOT EXISTS contact_methods (
    id            TEXT        PRIMARY KEY,
    entity_type   TEXT        NOT NULL
                              CHECK (entity_type IN ('organization', 'person', 'role', 'role_assignment', 'jurisdiction')),
    entity_id     TEXT        NOT NULL,
    contact_type  TEXT        NOT NULL CHECK (contact_type IN ('email', 'phone')),
    value         TEXT        NOT NULL,          -- E.164 for phone; validated addr for email
    display_label TEXT,                          -- 'Work', 'Mobile', 'Direct', …
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_contact_methods_entity
    ON contact_methods(entity_type, entity_id);

-- Person email lookup (#875): POST /people/lookup-by-email matches lower(value)
-- among Person emails, repeating this predicate word for word. Non-unique: one
-- address may sit on two Persons until a merge resolves them.
CREATE INDEX IF NOT EXISTS idx_contact_methods_person_email_lower
    ON contact_methods (lower(value))
    WHERE entity_type = 'person' AND contact_type = 'email';

-- Web URLs and social links for any entity; link_type_id references link_types
CREATE TABLE IF NOT EXISTS links (
    id            TEXT        PRIMARY KEY,
    entity_type   TEXT        NOT NULL
                              CHECK (entity_type IN ('organization', 'person', 'role', 'role_assignment', 'jurisdiction')),
    entity_id     TEXT        NOT NULL,
    url           TEXT        NOT NULL,
    link_type_id  TEXT        NOT NULL REFERENCES link_types(id),
    is_active     BOOLEAN     NOT NULL DEFAULT TRUE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_links_entity
    ON links(entity_type, entity_id);

-- Natural-key uniqueness (issue #142): an entity must not carry the same URL
-- twice for the same link_type. Without this, the ON CONFLICT DO NOTHING
-- clauses in src/core/ingestion/pipeline.py are silent no-ops.
-- is_active is intentionally excluded — keeping both an active and an
-- archived copy of the same URL is not a supported state.
--
-- Self-healing migration: collapse any pre-existing duplicate rows (active
-- wins ties, then oldest by created_at/id) before creating the index. The
-- DELETE is gated on the index not yet existing so it only runs once per
-- DB; matches the project's other migration-block style (see urls→links
-- migration below). A standalone dry-run / audit entry point lives at
-- scripts/dedup_links.py.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_indexes
        WHERE schemaname = 'public' AND indexname = 'uq_links_entity_url'
    ) THEN
        DELETE FROM links
        WHERE id IN (
            SELECT id FROM (
                SELECT id, ROW_NUMBER() OVER (
                    PARTITION BY entity_type, entity_id, url, link_type_id
                    ORDER BY is_active DESC, created_at, id
                ) AS rn
                FROM links
            ) ranked
            WHERE ranked.rn > 1
        );
    END IF;
END $$;

CREATE UNIQUE INDEX IF NOT EXISTS uq_links_entity_url
    ON links(entity_type, entity_id, url, link_type_id);

-- Remove is_canonical column and index (no display query uses them; concept retired).
-- Application-level callers removed in c71270a (orgs_merge.py pre-demote block).
DROP INDEX IF EXISTS uq_link_canonical;
ALTER TABLE links DROP COLUMN IF EXISTS is_canonical;

-- entity_type is encoded in entity_identifier_types; no need to duplicate here
CREATE TABLE IF NOT EXISTS identifiers (
    id                        TEXT        PRIMARY KEY,
    entity_id                 TEXT        NOT NULL,
    entity_identifier_type_id TEXT        NOT NULL REFERENCES entity_identifier_types(id),
    value                     TEXT        NOT NULL,
    created_at                TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_identifiers_entity
    ON identifiers(entity_identifier_type_id, entity_id);

CREATE INDEX IF NOT EXISTS idx_identifiers_lookup
    ON identifiers(entity_identifier_type_id, value);

-- #812: one cannabis.observer site record maps to one Power Map entity. A value
-- of a *_cannabis_observer type may appear once in the table: on one entity, in
-- one row, archived holders included (archiving keeps identifiers, #481). #879
-- puts the producer-minted *_co_operator types under the same rule, keeping the
-- index's name. The predicate names the six seeded type ids as literals -- a
-- partial index can't read entity_identifier_types -- so it depends on those
-- seed ids (see the seed rows; src/core/identifier_taken.py holds the same set).
-- Other types are left out on purpose: role_wa_pdc and person_wa_pdc_filer hold
-- legitimate cross-entity repeats. CREATE ... IF NOT EXISTS never changes an
-- existing predicate, so an index missing any of the six ids is dropped and
-- rebuilt; on a duplicate the EXCEPTION clause rolls the DROP back too, and the
-- older, narrower index stays. A unique index runs in apply_schema's phase 1, inside
-- the schema transaction (never CONCURRENTLY), and the restart applies the
-- schema, so existing duplicates warn and skip rather than abort the start
-- (#398/#748), as uq_role_org_title does. A skip is drift to the daily
-- schema-parity audit's unique_index kind (#816) when its reference DB carries
-- the index and runs prod's PG major.
DO $$ BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_indexes
        WHERE schemaname = 'public' AND indexname = 'uq_identifiers_cannabis_observer'
          AND NOT indexdef LIKE ALL (ARRAY[
              '%01M7DPQMCVA815DZ2M8PXS198H%', '%01M7DPQMH6CXKNTY183BXDMN1V%',
              '%01M7DPQMPBJEQ52A6TN3GGTGDA%', '%01M7DPQMVS8Y6PX1KB5CES7SGQ%',
              '%01M8ARJWFZJMP5XDQECCMSRXZB%', '%01M8ARJWG12ZK4V10BA5PM0N7J%'])
    ) THEN
        DROP INDEX uq_identifiers_cannabis_observer;
    END IF;
    CREATE UNIQUE INDEX IF NOT EXISTS uq_identifiers_cannabis_observer
        ON identifiers (entity_identifier_type_id, value)
        WHERE entity_identifier_type_id IN (
            '01M7DPQMCVA815DZ2M8PXS198H',  -- org_cannabis_observer
            '01M7DPQMH6CXKNTY183BXDMN1V',  -- person_cannabis_observer
            '01M7DPQMPBJEQ52A6TN3GGTGDA',  -- role_cannabis_observer
            '01M7DPQMVS8Y6PX1KB5CES7SGQ',  -- role_assignment_cannabis_observer
            '01M8ARJWFZJMP5XDQECCMSRXZB',  -- org_co_operator (#879)
            '01M8ARJWG12ZK4V10BA5PM0N7J'   -- person_co_operator (#879)
        );
EXCEPTION WHEN unique_violation THEN
    RAISE WARNING
        'uq_identifiers_cannabis_observer not created: a *_cannabis_observer or '
        '*_co_operator value is held more than once. Find them with SELECT '
        'entity_identifier_type_id, value FROM identifiers GROUP BY 1, 2 HAVING '
        'count(*) > 1, keep one holder per value (merge or unlink the others), then '
        're-apply schema.';
END $$;

-- Citations (#319): human-checkable source provenance for a fact — a URL/title/
-- excerpt/accessed-date attached to an entity or one of its fields. Polymorphic
-- with NO FK (ancillary convention, like links/contact_methods); the daily
-- ancillary-orphans audit guards dangling rows. Distinct from the four existing
-- provenance axes: source_key_id (actor), import_provenance (ingestion batch),
-- field_confidence (automated reliability). Curated, observable, retractable.
--
-- field_name NULL = whole-entity citation; non-NULL = a field-level citation
-- (validated against a per-entity-type allowlist in src/core/citations.py).
-- url nullable for offline sources (a book, a records request); a URL-less
-- citation must still carry a title (the CHECK) and dedups on its NULL url slot.
CREATE TABLE IF NOT EXISTS citations (
    id            TEXT        PRIMARY KEY,
    entity_type   TEXT        NOT NULL
                              CHECK (entity_type IN ('organization', 'person', 'role',
                                     'role_assignment', 'jurisdiction', 'person_name',
                                     'entity_event')),
    entity_id     TEXT        NOT NULL,
    field_name    TEXT,
    url           TEXT,
    title         TEXT,
    excerpt       TEXT,
    accessed_at   TIMESTAMPTZ,
    source_key_id TEXT        REFERENCES api_keys(id) ON DELETE SET NULL,
    archived_at   TIMESTAMPTZ,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_citation_url_or_title CHECK (url IS NOT NULL OR title IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS idx_citations_entity
    ON citations(entity_type, entity_id);

-- Identity — active rows only. NULLS NOT DISTINCT so a NULL url (and a NULL
-- field_name) is one distinct slot: at most one URL-less citation per
-- (entity, field), and re-observing the same (entity, field, url) refines that
-- single row in place rather than duplicating. Same trick role_assignments uses
-- for a NULL start_date. title/excerpt/accessed_at are mutable payload, never
-- identity.
CREATE UNIQUE INDEX IF NOT EXISTS uq_citation_identity
    ON citations(entity_type, entity_id, field_name, url) NULLS NOT DISTINCT
    WHERE archived_at IS NULL;

-- =============================================================================
-- Schema evolution: archived_at columns
-- =============================================================================

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name='organizations' AND column_name='archived_at'
    ) THEN
        ALTER TABLE organizations ADD COLUMN archived_at TIMESTAMPTZ;
    END IF;
END $$;

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name='people' AND column_name='archived_at'
    ) THEN
        ALTER TABLE people ADD COLUMN archived_at TIMESTAMPTZ;
    END IF;
END $$;

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name='roles' AND column_name='archived_at'
    ) THEN
        ALTER TABLE roles ADD COLUMN archived_at TIMESTAMPTZ;
    END IF;
END $$;

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.table_constraints
        WHERE table_name='roles' AND constraint_name='chk_roles_title_nonempty'
    ) THEN
        ALTER TABLE roles ADD CONSTRAINT chk_roles_title_nonempty CHECK (trim(title) <> '');
    END IF;
END $$;

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name='role_assignments' AND column_name='archived_at'
    ) THEN
        ALTER TABLE role_assignments ADD COLUMN archived_at TIMESTAMPTZ;
    END IF;
END $$;

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name='roles' AND column_name='established_on'
    ) THEN
        ALTER TABLE roles ADD COLUMN established_on DATE;
    END IF;
END $$;

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name='roles' AND column_name='abolished_on'
    ) THEN
        ALTER TABLE roles ADD COLUMN abolished_on DATE;
    END IF;
END $$;

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.table_constraints
        WHERE table_name='roles' AND constraint_name='chk_role_date_order'
    ) THEN
        ALTER TABLE roles ADD CONSTRAINT chk_role_date_order
            CHECK (established_on IS NULL OR abolished_on IS NULL
                   OR established_on <= abolished_on);
    END IF;
END $$;

-- =============================================================================
-- Role structural fields (#261): role_type_id + jurisdiction_id + qualifier make
-- a role a durable role tied to a district (role type + district + position).
-- Occupant/tenure stays in role_assignments. See
-- docs/plans/2026-07-03-legislator-*-design.md.
-- =============================================================================

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name='roles' AND column_name='role_type_id'
    ) THEN
        ALTER TABLE roles ADD COLUMN role_type_id TEXT REFERENCES role_types(id);
    END IF;
END $$;

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name='roles' AND column_name='jurisdiction_id'
    ) THEN
        ALTER TABLE roles ADD COLUMN jurisdiction_id TEXT REFERENCES jurisdictions(id);
    END IF;
END $$;

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name='roles' AND column_name='qualifier'
    ) THEN
        ALTER TABLE roles ADD COLUMN qualifier TEXT;
    END IF;
END $$;

-- A role with a jurisdiction must name its role type. Rename the legacy
-- constraint if present (#271), else create it fresh.
DO $$ BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.table_constraints
        WHERE table_name='roles' AND constraint_name='chk_role_districted_needs_type'
    ) THEN
        ALTER TABLE roles RENAME CONSTRAINT chk_role_districted_needs_type
            TO chk_role_jurisdiction_needs_role_type;
    END IF;
END $$;
DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.table_constraints
        WHERE table_name='roles' AND constraint_name='chk_role_jurisdiction_needs_role_type'
    ) THEN
        ALTER TABLE roles ADD CONSTRAINT chk_role_jurisdiction_needs_role_type
            CHECK (jurisdiction_id IS NULL OR role_type_id IS NOT NULL);
    END IF;
END $$;

-- A qualifier only disambiguates roles with a jurisdiction — it must not appear
-- on a role without one (backstops any insert path; resolve_role also drops it).
DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.table_constraints
        WHERE table_name='roles' AND constraint_name='chk_role_qualifier_needs_jurisdiction'
    ) THEN
        ALTER TABLE roles ADD CONSTRAINT chk_role_qualifier_needs_jurisdiction
            CHECK (qualifier IS NULL OR jurisdiction_id IS NOT NULL);
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_roles_role_type ON roles(role_type_id);
CREATE INDEX IF NOT EXISTS idx_roles_jurisdiction ON roles(jurisdiction_id);

-- Split role uniqueness (supersedes the (organization_id, lower(title)) form
-- created above):
--   * roles with a jurisdiction: identity = chamber + role type + district + position;
--     NULLS NOT DISTINCT makes a NULL qualifier unique per district (one senator).
--   * roles without a jurisdiction (leadership, generic): keep title-based identity.
-- Drop the pre-#261 index only if present in its old (no jurisdiction predicate)
-- form, so re-applies don't churn.
DO $$
DECLARE d TEXT;
BEGIN
    SELECT indexdef INTO d FROM pg_indexes
    WHERE schemaname='public' AND indexname='uq_role_org_title';
    IF d IS NOT NULL AND position('jurisdiction_id' IN d) = 0 THEN
        DROP INDEX uq_role_org_title;
    END IF;
END $$;

-- Rename the legacy seat index if present (#271).
ALTER INDEX IF EXISTS uq_role_seat RENAME TO uq_role_structural;

DO $$ BEGIN
    CREATE UNIQUE INDEX IF NOT EXISTS uq_role_structural
        ON roles (organization_id, role_type_id, jurisdiction_id, qualifier)
        NULLS NOT DISTINCT
        WHERE jurisdiction_id IS NOT NULL AND archived_at IS NULL;
EXCEPTION WHEN unique_violation THEN
    RAISE WARNING
        'uq_role_structural not created: duplicate (org, role_type, jurisdiction, '
        'qualifier) rows exist. Resolve duplicates then re-apply schema.';
END $$;

DO $$ BEGIN
    CREATE UNIQUE INDEX IF NOT EXISTS uq_role_org_title
        ON roles (organization_id, lower(title))
        WHERE jurisdiction_id IS NULL AND archived_at IS NULL;
EXCEPTION WHEN unique_violation THEN
    RAISE WARNING
        'uq_role_org_title not created: duplicate (organization_id, title) rows '
        'exist. Merge the duplicate roles (admin role merge) then re-apply schema.';
END $$;

-- organization_names real-world effective-date timeline (#239). Lets PM answer
-- "which name was in effect when". NULL effective_start = unknown lower bound
-- (treat as -infinity); NULL effective_end = still in effect (treat as +infinity).
-- Orthogonal to is_canonical (display pointer) and name_type (kind of name).
DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name='organization_names' AND column_name='effective_start'
    ) THEN
        ALTER TABLE organization_names ADD COLUMN effective_start DATE;
    END IF;
END $$;

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name='organization_names' AND column_name='effective_end'
    ) THEN
        ALTER TABLE organization_names ADD COLUMN effective_end DATE;
    END IF;
END $$;

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.table_constraints
        WHERE table_name='organization_names'
          AND constraint_name='chk_org_name_effective_date_order'
    ) THEN
        ALTER TABLE organization_names ADD CONSTRAINT chk_org_name_effective_date_order
            CHECK (effective_start IS NULL OR effective_end IS NULL
                   OR effective_start <= effective_end);
    END IF;
END $$;

-- =============================================================================
-- Schema evolution: person_names i18n columns (issue #121, Phase 1)
-- One DO block per column, matching the archived_at migration pattern.
-- All columns nullable except `visibility` (constant default 'public').
-- =============================================================================

DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_name='person_names' AND column_name='locale') THEN
        ALTER TABLE person_names ADD COLUMN locale TEXT;
    END IF;
END $$;

DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_name='person_names' AND column_name='script') THEN
        ALTER TABLE person_names ADD COLUMN script TEXT;
    END IF;
END $$;

DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_name='person_names' AND column_name='sort_as') THEN
        ALTER TABLE person_names ADD COLUMN sort_as TEXT;
    END IF;
END $$;

DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_name='person_names' AND column_name='visibility') THEN
        ALTER TABLE person_names ADD COLUMN visibility TEXT NOT NULL DEFAULT 'public'
            CHECK (visibility IN ('public','legal_only','hidden'));
    END IF;
END $$;

DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_name='person_names' AND column_name='reading_of_id') THEN
        ALTER TABLE person_names ADD COLUMN reading_of_id TEXT
            REFERENCES person_names(id) ON DELETE CASCADE;
    END IF;
END $$;

-- Tighten visibility CHECK: drop ALL CHECK constraints whose conkey list
-- includes the visibility column (handles auto-named, explicitly-named, and
-- any vestigial duplicates), then add a single canonical one. Filters via
-- conkey @> ARRAY[<attnum>] — strict referential check, not text matching.
-- Idempotent — drops/re-adds on every apply_schema().
DO $$
DECLARE
    visibility_attnum SMALLINT;
    constraint_rec    RECORD;
BEGIN
    SELECT attnum INTO visibility_attnum
    FROM pg_attribute
    WHERE attrelid = 'person_names'::regclass
      AND attname = 'visibility'
      AND NOT attisdropped;

    IF visibility_attnum IS NULL THEN
        -- visibility column not yet added (per-column DO block runs earlier;
        -- this should never happen on a complete apply_schema run).
        RETURN;
    END IF;

    FOR constraint_rec IN
        SELECT c.conname
        FROM pg_constraint c
        JOIN pg_class t ON t.oid = c.conrelid
        WHERE t.relname = 'person_names'
          AND c.contype = 'c'
          AND c.conkey @> ARRAY[visibility_attnum]
    LOOP
        EXECUTE format('ALTER TABLE person_names DROP CONSTRAINT %I',
                       constraint_rec.conname);
    END LOOP;
    ALTER TABLE person_names ADD CONSTRAINT person_names_visibility_check
        CHECK (visibility IN ('public','legal_only','hidden'));
END $$;

-- Tighten reading_of_id FK to ON DELETE CASCADE if the constraint was created
-- with the default NO ACTION semantics by a prior draft.
DO $$
DECLARE
    fk_name TEXT;
BEGIN
    SELECT c.conname INTO fk_name
    FROM pg_constraint c
    JOIN pg_class t ON t.oid = c.conrelid
    WHERE t.relname  = 'person_names'
      AND c.contype  = 'f'
      AND c.confdeltype = 'a'  -- 'a' = NO ACTION
      AND c.conname  LIKE '%reading_of_id%'
    LIMIT 1;

    IF fk_name IS NOT NULL THEN
        EXECUTE format('ALTER TABLE person_names DROP CONSTRAINT %I', fk_name);
        ALTER TABLE person_names
            ADD CONSTRAINT person_names_reading_of_id_fkey
            FOREIGN KEY (reading_of_id) REFERENCES person_names(id) ON DELETE CASCADE;
    END IF;
END $$;

-- Expand person_names.name_type to include i18n / cultural-awareness values.
-- Drop + add: PostgreSQL's auto-generated inline CHECK is named
-- 'person_names_name_type_check'. Existing rows are pre-validated to be in the
-- new set (see issue #121 pre-flight).
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.check_constraints
               WHERE constraint_name='person_names_name_type_check') THEN
        ALTER TABLE person_names DROP CONSTRAINT person_names_name_type_check;
    END IF;
    ALTER TABLE person_names ADD CONSTRAINT person_names_name_type_check CHECK (
        name_type IN (
            'legal','preferred','alias','former','initials',
            'maiden','religious','stage',
            'deadname',
            'reading','romanization','mrz',
            -- Issue #135: a form of the person's own name they use or are
            -- known by (#857 narrowed it). Sits next to its legal row.
            'variant',
            -- Issue #857: a spelling the person does not use, kept only so
            -- search finds them. Never canonical (chk_person_canonical_name_type).
            'misspelling'
        )
    );
END $$;

-- Re-key uq_person_canonical_name on (person_id) alone (issue #308).
--
-- `is_canonical` is the **display pointer**: the one name PM shows for a person.
-- Keying it per (name_type, locale, script) — the #121 shape — let one person
-- hold several canonical rows at once, so `v_person_display_names` had to pick
-- among them, and a canonical row in one slot could block promotion in another.
-- Nothing consumed the per-family meaning: every read in the codebase is either
-- `ORDER BY is_canonical DESC` (show the main name first) or a wholesale demote
-- on merge, and the admin promote path has always demoted person-wide.
--
-- This mirrors uq_org_canonical_name, which was narrowed from
-- (organization_id, name_type) to (organization_id) for exactly this reason.
--
-- Name *families* are unaffected: a reading/romanization is linked to its source
-- row by the reading_of_id FK, not by sharing a canonical slot. See the
-- reading_of_id column comment on person_names.
--
-- Surplus canonicals are demoted deterministically before the index is built:
-- keep a public row over a non-public one, then the best display name_type, then
-- the lowest id. Production held zero such rows at 2026-07-19; this is a
-- safety net for dev/test databases.
DO $$
DECLARE
    demoted INTEGER;
BEGIN
    IF EXISTS (
        -- Scoped to the index on person_names in the current search_path, not
        -- to the bare name: pg_indexes spans every schema (CR5 #50).
        SELECT 1 FROM pg_indexes
        WHERE indexname = 'uq_person_canonical_name'
          AND schemaname = current_schema()
          AND tablename = 'person_names'
          AND indexdef NOT LIKE '%(person_id)%WHERE%'
    ) THEN
        WITH ranked AS (
            SELECT id,
                   row_number() OVER (
                       PARTITION BY person_id
                       ORDER BY (visibility = 'public') DESC,
                                CASE name_type
                                    WHEN 'preferred' THEN 1 WHEN 'legal'    THEN 2
                                    WHEN 'alias'     THEN 3 WHEN 'stage'    THEN 4
                                    WHEN 'religious' THEN 5 WHEN 'maiden'   THEN 6
                                    WHEN 'variant'   THEN 7 WHEN 'former'   THEN 8
                                    WHEN 'initials'  THEN 9 ELSE 99
                                END,
                                id
                   ) AS rn
            FROM person_names
            WHERE is_canonical = TRUE
        )
        UPDATE person_names SET is_canonical = FALSE
        WHERE id IN (SELECT id FROM ranked WHERE rn > 1);
        GET DIAGNOSTICS demoted = ROW_COUNT;
        IF demoted > 0 THEN
            RAISE NOTICE 'uq_person_canonical_name re-key: demoted % surplus canonical person_names row(s)', demoted;
        END IF;
        DROP INDEX uq_person_canonical_name;
    END IF;
END $$;

CREATE UNIQUE INDEX IF NOT EXISTS uq_person_canonical_name
    ON person_names(person_id)
    WHERE is_canonical = TRUE;

-- The display pointer must be displayable (issue #308).
--
-- v_person_display_names filters to visibility='public', so a canonical row that
-- is legal_only or hidden renders the person blank *and* occupies the only
-- canonical slot — unreachable state, silently. The CHECK makes it an error at
-- write time instead. It also closes the deadname path structurally:
-- trg_deadname_visibility rewrites a deadname row to legal_only BEFORE INSERT,
-- so `is_canonical = TRUE` on a deadname now fails loudly rather than sealing
-- the person's display slot with an invisible row.
DO $$
DECLARE
    demoted INTEGER;
BEGIN
    IF NOT EXISTS (
        -- conrelid, not conname alone: constraint names are unique per table,
        -- not per database, so a same-named constraint elsewhere would make
        -- this block skip and leave person_names silently unconstrained.
        -- The regclass cast resolves via search_path, so this is schema-correct
        -- as well as table-correct (CR5 #50).
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_person_canonical_is_public'
          AND conrelid = 'person_names'::regclass
    ) THEN
        UPDATE person_names SET is_canonical = FALSE
        WHERE is_canonical = TRUE AND visibility <> 'public';
        GET DIAGNOSTICS demoted = ROW_COUNT;
        IF demoted > 0 THEN
            RAISE NOTICE 'chk_person_canonical_is_public: demoted % non-public canonical row(s)', demoted;
        END IF;
        ALTER TABLE person_names ADD CONSTRAINT chk_person_canonical_is_public
            CHECK (NOT is_canonical OR visibility = 'public');
    END IF;
END $$;

-- Never-canonical name types (#857): `misspelling` and `deadname` are never the
-- display pointer. A deadname is already stopped indirectly (the trigger makes
-- it legal_only, which chk_person_canonical_is_public rejects), but a misspelling
-- lands public, so without this a merge carry or a hand UPDATE could display one.
-- The list is `NEVER_CANONICAL_NAME_TYPES` in src/core/name_types.py;
-- tests/core/test_name_types.py holds the two together. Add-when-absent, with
-- any violating row demoted first (expected zero).
DO $$
DECLARE
    demoted INTEGER;
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_person_canonical_name_type'
          AND conrelid = 'person_names'::regclass
    ) THEN
        -- The negation of the CHECK below, spelled the same way, so the two
        -- lists cannot drift. Not a positive IN-list: tests/core/test_types.py
        -- reads every positive name_type list near person_names as a copy of
        -- the type CHECK.
        UPDATE person_names SET is_canonical = FALSE
        WHERE NOT (NOT is_canonical OR name_type NOT IN ('deadname','misspelling'));
        GET DIAGNOSTICS demoted = ROW_COUNT;
        IF demoted > 0 THEN
            RAISE NOTICE 'chk_person_canonical_name_type: demoted % never-canonical row(s)', demoted;
        END IF;
        ALTER TABLE person_names ADD CONSTRAINT chk_person_canonical_name_type
            CHECK (NOT is_canonical OR name_type NOT IN ('deadname','misspelling'));
    END IF;
END $$;

-- Recreate v_person_display_names with the visibility-aware filter, now that
-- the per-column DO blocks above have added `visibility` to person_names.
-- sort_key (Phase 2b, #123) is the value to ORDER BY when sorting people:
-- COALESCE(sort_as, name). Combine with `COLLATE "und-x-icu"` at query
-- time so locale-aware diacritic ordering applies (ICU "und" puts Å near A,
-- not after Z as ASCII does).
--
-- One row per person by construction (issue #308): uq_person_canonical_name is
-- keyed on (person_id) alone and chk_person_canonical_is_public guarantees the
-- canonical row is visible, so there is nothing to disambiguate. The earlier
-- form needed DISTINCT ON plus a name_type priority ladder to pick among the
-- several canonical rows the per-family key allowed; both are gone.
--
-- The visibility filter is retained as belt-and-braces. It is redundant against
-- the CHECK, but keeps the view correct if that constraint is ever relaxed.
CREATE OR REPLACE VIEW v_person_display_names AS
SELECT p.id AS person_id,
       n.name AS display_name,
       COALESCE(n.sort_as, n.name) AS sort_key
FROM people p
LEFT JOIN person_names n
    ON n.person_id = p.id
   AND n.is_canonical = TRUE
   AND n.visibility = 'public'
;

-- Phase 2-prep (#123): bind person_names.locale → bcp47_locales(code)
-- and person_names.script → iso15924_scripts(code). Idempotent — only
-- adds the constraint when absent. ON UPDATE CASCADE so registry-driven
-- code renames propagate to existing person_names rows.
DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint c
        JOIN pg_class t ON t.oid = c.conrelid
        WHERE t.relname = 'person_names'
          AND c.conname = 'person_names_locale_fkey'
    ) THEN
        ALTER TABLE person_names
            ADD CONSTRAINT person_names_locale_fkey
            FOREIGN KEY (locale) REFERENCES bcp47_locales(code) ON UPDATE CASCADE;
    END IF;
END $$;

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint c
        JOIN pg_class t ON t.oid = c.conrelid
        WHERE t.relname = 'person_names'
          AND c.conname = 'person_names_script_fkey'
    ) THEN
        ALTER TABLE person_names
            ADD CONSTRAINT person_names_script_fkey
            FOREIGN KEY (script) REFERENCES iso15924_scripts(code) ON UPDATE CASCADE;
    END IF;
END $$;

-- Symmetric FK: bcp47_locales.script → iso15924_scripts(code). Without
-- this, langcodes-driven seeding could store a script tag absent from
-- pycountry's ISO 15924 list (registry skew), breaking any future join
-- that enriches locale rows with their script's display name.
DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint c
        JOIN pg_class t ON t.oid = c.conrelid
        WHERE t.relname = 'bcp47_locales'
          AND c.conname = 'bcp47_locales_script_fkey'
    ) THEN
        ALTER TABLE bcp47_locales
            ADD CONSTRAINT bcp47_locales_script_fkey
            FOREIGN KEY (script) REFERENCES iso15924_scripts(code) ON UPDATE CASCADE;
    END IF;
END $$;

-- =============================================================================
-- Organization names/acronyms schema migration
-- Moves acronym rows from organization_names to organization_acronyms,
-- updates the CHECK constraint, and replaces the per-(org, name_type) unique
-- index with a per-org index. Idempotent: safe to re-run.
-- =============================================================================

-- Step 1: Migrate existing acronym rows to organization_acronyms (idempotent)
DO $$ BEGIN
    INSERT INTO organization_acronyms (id, organization_id, acronym, is_canonical, created_at)
    SELECT id, organization_id, name, is_canonical, created_at
    FROM organization_names
    WHERE name_type = 'acronym'
    ON CONFLICT (id) DO NOTHING;

    DELETE FROM organization_names WHERE name_type = 'acronym';
END $$;

-- Step 2: Update CHECK constraint to exclude 'acronym' (only if still on old definition)
DO $$ BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.check_constraints
        WHERE constraint_schema = 'public'
          AND constraint_name = 'organization_names_name_type_check'
          AND check_clause LIKE '%acronym%'
    ) THEN
        ALTER TABLE organization_names
            DROP CONSTRAINT organization_names_name_type_check;
        ALTER TABLE organization_names
            ADD CONSTRAINT organization_names_name_type_check
            CHECK (name_type IN ('legal', 'dba', 'former'));
    END IF;
EXCEPTION WHEN undefined_table THEN NULL;
END $$;

-- Step 3: Replace per-(org, name_type) index with per-org index.
-- Drop old index (if still the old per-(org, name_type) form); the IF NOT EXISTS
-- on the CREATE above handles the fresh-DB case; here we handle existing DBs.
DO $$ BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_indexes
        WHERE indexname = 'uq_org_canonical_name'
          AND indexdef LIKE '%organization_id, name_type%'
    ) THEN
        DROP INDEX uq_org_canonical_name;
        CREATE UNIQUE INDEX uq_org_canonical_name
            ON organization_names(organization_id)
            WHERE is_canonical = TRUE;
    END IF;
END $$;

-- =============================================================================
-- Organization Hierarchy Cycle Prevention
-- Fires BEFORE INSERT OR UPDATE; raises if setting parent_id would create
-- an ancestor cycle (A → B → A, or longer chains).
-- =============================================================================

CREATE OR REPLACE FUNCTION chk_no_org_cycle()
RETURNS TRIGGER
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.parent_id IS NULL THEN
        RETURN NEW;
    END IF;

    IF EXISTS (
        WITH RECURSIVE ancestors AS (
            SELECT id, parent_id
              FROM organizations
             WHERE id = NEW.parent_id
            UNION ALL
            SELECT o.id, o.parent_id
              FROM organizations o
              JOIN ancestors a ON o.id = a.parent_id
        )
        SELECT 1 FROM ancestors WHERE id = NEW.id
    ) THEN
        RAISE EXCEPTION
            'org hierarchy cycle detected: % would become an ancestor of itself',
            NEW.id;
    END IF;

    RETURN NEW;
END;
$$;

CREATE OR REPLACE TRIGGER trg_no_org_cycle
    BEFORE INSERT OR UPDATE ON organizations
    FOR EACH ROW EXECUTE FUNCTION chk_no_org_cycle();

-- =============================================================================
-- Deadname → visibility consistency (issue #121)
-- A 'deadname' row can never be 'public'; coerce to 'legal_only' if so.
-- Explicit 'hidden' is preserved (more restrictive, intentional).
-- =============================================================================

CREATE OR REPLACE FUNCTION enforce_deadname_visibility()
RETURNS TRIGGER
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.name_type = 'deadname' AND NEW.visibility = 'public' THEN
        NEW.visibility := 'legal_only';
    END IF;
    RETURN NEW;
END;
$$;

-- Surgical: only fires when name_type or visibility actually changes (or on INSERT).
CREATE OR REPLACE TRIGGER trg_deadname_visibility
    BEFORE INSERT OR UPDATE OF name_type, visibility ON person_names
    FOR EACH ROW EXECUTE FUNCTION enforce_deadname_visibility();

-- =============================================================================
-- updated_at Trigger
-- Automatically sets updated_at = NOW() on every UPDATE, for all tables
-- that carry an updated_at column.
-- =============================================================================

CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS TRIGGER
LANGUAGE plpgsql AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$;

CREATE OR REPLACE TRIGGER trg_updated_at_addresses
    BEFORE UPDATE ON addresses
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE OR REPLACE TRIGGER trg_updated_at_organizations
    BEFORE UPDATE ON organizations
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE OR REPLACE TRIGGER trg_updated_at_people
    BEFORE UPDATE ON people
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE OR REPLACE TRIGGER trg_updated_at_roles
    BEFORE UPDATE ON roles
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE OR REPLACE TRIGGER trg_updated_at_role_assignments
    BEFORE UPDATE ON role_assignments
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE OR REPLACE TRIGGER trg_updated_at_person_name_parts
    BEFORE UPDATE ON person_name_parts
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE OR REPLACE TRIGGER trg_updated_at_bcp47_locales
    BEFORE UPDATE ON bcp47_locales
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE OR REPLACE TRIGGER trg_updated_at_iso15924_scripts
    BEFORE UPDATE ON iso15924_scripts
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE OR REPLACE TRIGGER trg_updated_at_jurisdictions
    BEFORE UPDATE ON jurisdictions
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- #301: maintain updated_at on the relationship edge so a refine / retract /
-- cascade-clamp advances it (the public read exposes updated_at; without this it
-- would stay frozen at created_at). CREATE OR REPLACE → picks up on existing DBs.
CREATE OR REPLACE TRIGGER trg_updated_at_role_assignment_relationships
    BEFORE UPDATE ON role_assignment_relationships
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE OR REPLACE TRIGGER trg_updated_at_role_capacity_periods
    BEFORE UPDATE ON role_capacity_periods
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Migration (#392): jurisdiction_relationships.updated_at — the watermark a
-- conditional GET keys on. `CREATE TABLE IF NOT EXISTS` no-ops on an existing
-- table, so the inline column in the CREATE TABLE never reaches a DB whose
-- table predates it (#307/#312/#315 drift class). Added nullable, backfilled,
-- then constrained — a straight `ADD COLUMN ... NOT NULL DEFAULT NOW()` would
-- stamp every historical row with the deploy time, inventing a modification
-- that never happened. Backfill prefers superseded_at (the last real mutation)
-- over created_at.
--
-- ORDER IS LOAD-BEARING (CR #392/11): this block MUST run before the trigger
-- below. apply_schema executes this file top-to-bottom in one transaction, and
-- set_updated_at() overwrites NEW.updated_at with NOW() unconditionally — so a
-- trigger created first silently clobbers the backfill, giving every historical
-- row the deploy timestamp (the exact outcome the block exists to avoid).
-- Guarded by tests/core/test_schema_jurisdiction_rel_updated_at.py.
ALTER TABLE jurisdiction_relationships ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ;
UPDATE jurisdiction_relationships
    SET updated_at = COALESCE(superseded_at, created_at)
    WHERE updated_at IS NULL;
ALTER TABLE jurisdiction_relationships ALTER COLUMN updated_at SET DEFAULT NOW();
ALTER TABLE jurisdiction_relationships ALTER COLUMN updated_at SET NOT NULL;

-- #392: same trigger treatment as the #301 edge above. The table shipped
-- mutable but watermark-less (created_at only), so an admin edit was invisible
-- to any validator.
CREATE OR REPLACE TRIGGER trg_updated_at_jurisdiction_relationships
    BEFORE UPDATE ON jurisdiction_relationships
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- =============================================================================
-- Touch-parent triggers
-- Propagate child INSERT/UPDATE/DELETE to the parent entity's updated_at so
-- that ETag-based conditional GETs reflect any change to the full detail payload.
-- =============================================================================

CREATE OR REPLACE FUNCTION touch_parent_org()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    UPDATE organizations SET updated_at = NOW()
    WHERE id = COALESCE(NEW.organization_id, OLD.organization_id);
    RETURN NULL;
END;
$$;

CREATE OR REPLACE TRIGGER trg_touch_org_on_name_change
    AFTER INSERT OR UPDATE OR DELETE ON organization_names
    FOR EACH ROW EXECUTE FUNCTION touch_parent_org();

CREATE OR REPLACE TRIGGER trg_touch_org_on_acronym_change
    AFTER INSERT OR UPDATE OR DELETE ON organization_acronyms
    FOR EACH ROW EXECUTE FUNCTION touch_parent_org();

CREATE OR REPLACE TRIGGER trg_touch_org_on_affiliation_change
    AFTER INSERT OR UPDATE OR DELETE ON organization_jurisdiction_affiliations
    FOR EACH ROW EXECUTE FUNCTION touch_parent_org();

-- Affiliation changes also touch the jurisdiction side so a jurisdiction's
-- ETag reflects org-affiliation edits (symmetry with the relationship-edge
-- touch below; #275 Phase 3).
CREATE OR REPLACE FUNCTION touch_jurisdiction_on_affiliation_change()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    UPDATE jurisdictions SET updated_at = NOW()
    WHERE id = COALESCE(NEW.jurisdiction_id, OLD.jurisdiction_id);
    RETURN NULL;
END;
$$;

CREATE OR REPLACE TRIGGER trg_touch_jurisdiction_on_affiliation_change
    AFTER INSERT OR UPDATE OR DELETE ON organization_jurisdiction_affiliations
    FOR EACH ROW EXECUTE FUNCTION touch_jurisdiction_on_affiliation_change();

-- Touch both endpoints of a relationship edge so a graph edit surfaces on the
-- jurisdiction's updated_at, hence its ETag (mirrors touch_parent_org for org
-- affiliations; #275 Phase 3).
CREATE OR REPLACE FUNCTION touch_parent_jurisdiction()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    UPDATE jurisdictions SET updated_at = NOW()
    WHERE id IN (COALESCE(NEW.from_id, OLD.from_id), COALESCE(NEW.to_id, OLD.to_id));
    RETURN NULL;
END;
$$;

CREATE OR REPLACE TRIGGER trg_touch_jurisdiction_on_relationship_change
    AFTER INSERT OR UPDATE OR DELETE ON jurisdiction_relationships
    FOR EACH ROW EXECUTE FUNCTION touch_parent_jurisdiction();

CREATE OR REPLACE FUNCTION touch_parent_person()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    UPDATE people SET updated_at = NOW()
    WHERE id = COALESCE(NEW.person_id, OLD.person_id);
    RETURN NULL;
END;
$$;

CREATE OR REPLACE TRIGGER trg_touch_person_on_name_change
    AFTER INSERT OR UPDATE OR DELETE ON person_names
    FOR EACH ROW EXECUTE FUNCTION touch_parent_person();

-- identifiers is polymorphic: look up entity_type from entity_identifier_types
-- to dispatch the touch to the correct parent table.
CREATE OR REPLACE FUNCTION touch_parent_on_identifier_change()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE
    v_entity_id   TEXT;
    v_type_id     TEXT;
    v_entity_type TEXT;
BEGIN
    IF TG_OP = 'DELETE' THEN
        v_entity_id := OLD.entity_id;
        v_type_id   := OLD.entity_identifier_type_id;
    ELSE
        v_entity_id := NEW.entity_id;
        v_type_id   := NEW.entity_identifier_type_id;
    END IF;

    SELECT entity_type INTO v_entity_type
    FROM entity_identifier_types
    WHERE id = v_type_id;

    IF v_entity_type = 'organization' THEN
        UPDATE organizations SET updated_at = NOW() WHERE id = v_entity_id;
    ELSIF v_entity_type = 'person' THEN
        UPDATE people SET updated_at = NOW() WHERE id = v_entity_id;
    ELSIF v_entity_type = 'jurisdiction' THEN
        UPDATE jurisdictions SET updated_at = NOW() WHERE id = v_entity_id;
    ELSIF v_entity_type = 'role' THEN
        -- #808: the role detail's ETag keys on roles.updated_at.
        UPDATE roles SET updated_at = NOW() WHERE id = v_entity_id;
    ELSIF v_entity_type = 'role_assignment' THEN
        -- role_assignment identifiers (role_wa_pdc, pm_assignment_id) were the
        -- one identifier scope this dispatch missed until #327 — admin/merge/
        -- direct writes now signal the parent like the other three types.
        UPDATE role_assignments SET updated_at = NOW() WHERE id = v_entity_id;
    END IF;

    -- #469: an UPDATE that MOVES the identifier also changes the losing
    -- parent's payload — touch it too, or its ETag stays valid for a stale
    -- body and the feed says nothing (the succession restore moves 3532 off
    -- the winner exactly this way).
    IF TG_OP = 'UPDATE' AND OLD.entity_id IS DISTINCT FROM NEW.entity_id THEN
        SELECT entity_type INTO v_entity_type
        FROM entity_identifier_types
        WHERE id = OLD.entity_identifier_type_id;
        IF v_entity_type = 'organization' THEN
            UPDATE organizations SET updated_at = NOW() WHERE id = OLD.entity_id;
        ELSIF v_entity_type = 'person' THEN
            UPDATE people SET updated_at = NOW() WHERE id = OLD.entity_id;
        ELSIF v_entity_type = 'jurisdiction' THEN
            UPDATE jurisdictions SET updated_at = NOW() WHERE id = OLD.entity_id;
        ELSIF v_entity_type = 'role' THEN
            UPDATE roles SET updated_at = NOW() WHERE id = OLD.entity_id;
        ELSIF v_entity_type = 'role_assignment' THEN
            UPDATE role_assignments SET updated_at = NOW() WHERE id = OLD.entity_id;
        END IF;
    END IF;

    RETURN NULL;
END;
$$;

CREATE OR REPLACE TRIGGER trg_touch_entity_on_identifier_change
    AFTER INSERT OR UPDATE OR DELETE ON identifiers
    FOR EACH ROW EXECUTE FUNCTION touch_parent_on_identifier_change();

-- #622: identifiers.entity_id is polymorphic — its table is the one its type's
-- entity_type names — so no real FK can hold it; this stands in, as
-- lock_event_linked_entity does for event links (#608). A new row, or one whose
-- entity or type changes, takes FOR KEY SHARE on its entity (archived included)
-- and raises foreign_key_violation when the type's table has no such row: a
-- missing entity, or another type's. A plain read would pass a row an
-- uncommitted delete still holds; the lock waits for that delete and then sees
-- the row gone. An unknown type id is left to the column's real FK.
-- An unchanged reference is not rechecked. The reference is (the type's
-- entity_type, entity_id): a retype within one entity_type leaves it alone, and
-- so does reconcile_seeded_slugs' re-id, whose old type row is renamed in the
-- same statement and so may not be found here. Rechecking those would let one
-- orphaned identifier abort apply_schema — and with it the service start.
CREATE OR REPLACE FUNCTION lock_identifier_entity()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE
    v_entity_type TEXT;
    v_old_type    TEXT;
BEGIN
    IF TG_OP = 'UPDATE'
       AND NEW.entity_id IS NOT DISTINCT FROM OLD.entity_id
       AND NEW.entity_identifier_type_id IS NOT DISTINCT FROM OLD.entity_identifier_type_id THEN
        RETURN NEW;
    END IF;
    SELECT entity_type INTO v_entity_type
    FROM entity_identifier_types
    WHERE id = NEW.entity_identifier_type_id;
    IF NOT FOUND THEN
        RETURN NEW;
    END IF;
    IF TG_OP = 'UPDATE' AND NEW.entity_id IS NOT DISTINCT FROM OLD.entity_id THEN
        SELECT entity_type INTO v_old_type
        FROM entity_identifier_types
        WHERE id = OLD.entity_identifier_type_id;
        IF NOT FOUND OR v_old_type = v_entity_type THEN
            RETURN NEW;
        END IF;
    END IF;
    IF v_entity_type = 'organization' THEN
        PERFORM 1 FROM organizations WHERE id = NEW.entity_id FOR KEY SHARE;
    ELSIF v_entity_type = 'person' THEN
        PERFORM 1 FROM people WHERE id = NEW.entity_id FOR KEY SHARE;
    ELSIF v_entity_type = 'role' THEN
        PERFORM 1 FROM roles WHERE id = NEW.entity_id FOR KEY SHARE;
    ELSIF v_entity_type = 'role_assignment' THEN
        PERFORM 1 FROM role_assignments WHERE id = NEW.entity_id FOR KEY SHARE;
    ELSIF v_entity_type = 'jurisdiction' THEN
        PERFORM 1 FROM jurisdictions WHERE id = NEW.entity_id FOR KEY SHARE;
    ELSE
        -- Unreachable under the catalog's CHECK; a type admitted there later
        -- needs its own branch here, not a silent lookup in people.
        RAISE EXCEPTION 'unsupported entity_type % for identifier type %',
            v_entity_type, NEW.entity_identifier_type_id
            USING ERRCODE = 'check_violation';
    END IF;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'identifiers.entity_id % names no %', NEW.entity_id, v_entity_type
            USING ERRCODE = 'foreign_key_violation',
                  CONSTRAINT = 'trg_identifiers_entity';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE TRIGGER trg_identifiers_entity
    BEFORE INSERT OR UPDATE OF entity_id, entity_identifier_type_id ON identifiers
    FOR EACH ROW EXECUTE FUNCTION lock_identifier_entity();

-- entity_addresses is polymorphic: dispatch the touch on entity_type (#181).
-- The bumped updated_at is what the parent's detail ETag keys on (#392).
CREATE OR REPLACE FUNCTION touch_parent_on_entity_address_change()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE
    v_entity_type TEXT;
    v_entity_id   TEXT;
BEGIN
    IF TG_OP = 'DELETE' THEN
        v_entity_type := OLD.entity_type;
        v_entity_id   := OLD.entity_id;
    ELSE
        v_entity_type := NEW.entity_type;
        v_entity_id   := NEW.entity_id;
    END IF;

    IF v_entity_type = 'organization' THEN
        UPDATE organizations SET updated_at = NOW() WHERE id = v_entity_id;
    ELSIF v_entity_type = 'person' THEN
        UPDATE people SET updated_at = NOW() WHERE id = v_entity_id;
    ELSIF v_entity_type = 'jurisdiction' THEN
        UPDATE jurisdictions SET updated_at = NOW() WHERE id = v_entity_id;
    ELSIF v_entity_type = 'role' THEN
        UPDATE roles SET updated_at = NOW() WHERE id = v_entity_id;
    ELSIF v_entity_type = 'role_assignment' THEN
        UPDATE role_assignments SET updated_at = NOW() WHERE id = v_entity_id;
    END IF;

    RETURN NULL;
END;
$$;

CREATE OR REPLACE TRIGGER trg_touch_entity_on_address_change
    AFTER INSERT OR UPDATE OR DELETE ON entity_addresses
    FOR EACH ROW EXECUTE FUNCTION touch_parent_on_entity_address_change();

-- contact_methods is polymorphic: dispatch the touch on entity_type (#327).
-- Mirrors touch_parent_on_entity_address_change — user-facing ancillary state,
-- so any write (admin CRUD, public observation, merge re-homing) bumps the
-- parent's updated_at, hence its detail ETag (#392). Before #327
-- this table had NO trigger and each write path emitted manually (public +
-- merge) while admin CRUD emitted nothing; the trigger is now the single source
-- for all paths, so the manual emits were removed. Contrast import_provenance /
-- field_confidence (written per-ingestion): those stay trigger-less on purpose.
CREATE OR REPLACE FUNCTION touch_parent_on_contact_change()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE
    v_entity_type TEXT;
    v_entity_id   TEXT;
BEGIN
    IF TG_OP = 'DELETE' THEN
        v_entity_type := OLD.entity_type;
        v_entity_id   := OLD.entity_id;
    ELSE
        v_entity_type := NEW.entity_type;
        v_entity_id   := NEW.entity_id;
    END IF;

    IF v_entity_type = 'organization' THEN
        UPDATE organizations SET updated_at = NOW() WHERE id = v_entity_id;
    ELSIF v_entity_type = 'person' THEN
        UPDATE people SET updated_at = NOW() WHERE id = v_entity_id;
    ELSIF v_entity_type = 'jurisdiction' THEN
        UPDATE jurisdictions SET updated_at = NOW() WHERE id = v_entity_id;
    ELSIF v_entity_type = 'role' THEN
        UPDATE roles SET updated_at = NOW() WHERE id = v_entity_id;
    ELSIF v_entity_type = 'role_assignment' THEN
        UPDATE role_assignments SET updated_at = NOW() WHERE id = v_entity_id;
    END IF;

    RETURN NULL;
END;
$$;

CREATE OR REPLACE TRIGGER trg_touch_entity_on_contact_change
    AFTER INSERT OR UPDATE OR DELETE ON contact_methods
    FOR EACH ROW EXECUTE FUNCTION touch_parent_on_contact_change();

-- links is polymorphic: dispatch the touch on entity_type (#327). Same rationale
-- and shape as touch_parent_on_contact_change above.
CREATE OR REPLACE FUNCTION touch_parent_on_link_change()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE
    v_entity_type TEXT;
    v_entity_id   TEXT;
BEGIN
    IF TG_OP = 'DELETE' THEN
        v_entity_type := OLD.entity_type;
        v_entity_id   := OLD.entity_id;
    ELSE
        v_entity_type := NEW.entity_type;
        v_entity_id   := NEW.entity_id;
    END IF;

    IF v_entity_type = 'organization' THEN
        UPDATE organizations SET updated_at = NOW() WHERE id = v_entity_id;
    ELSIF v_entity_type = 'person' THEN
        UPDATE people SET updated_at = NOW() WHERE id = v_entity_id;
    ELSIF v_entity_type = 'jurisdiction' THEN
        UPDATE jurisdictions SET updated_at = NOW() WHERE id = v_entity_id;
    ELSIF v_entity_type = 'role' THEN
        UPDATE roles SET updated_at = NOW() WHERE id = v_entity_id;
    ELSIF v_entity_type = 'role_assignment' THEN
        UPDATE role_assignments SET updated_at = NOW() WHERE id = v_entity_id;
    END IF;

    RETURN NULL;
END;
$$;

CREATE OR REPLACE TRIGGER trg_touch_entity_on_link_change
    AFTER INSERT OR UPDATE OR DELETE ON links
    FOR EACH ROW EXECUTE FUNCTION touch_parent_on_link_change();

-- Citations (#319) touch-cascade: any citation write (admin CRUD, public
-- observation, merge re-homing, direct SQL) bumps the parent's updated_at →
-- its detail ETag, single source for all paths (#327 model). Two of the
-- seven citable types are sub-entities whose change surfaces under a
-- top-level entity, so the touch indirects: a person_name citation touches the
-- owning person; an entity_event citation touches the event's owning entity.
CREATE OR REPLACE FUNCTION touch_parent_on_citation_change()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE
    v_entity_type TEXT;
    v_entity_id   TEXT;
    v_owner_type  TEXT;
    v_owner_id    TEXT;
BEGIN
    IF TG_OP = 'DELETE' THEN
        v_entity_type := OLD.entity_type;
        v_entity_id   := OLD.entity_id;
    ELSE
        v_entity_type := NEW.entity_type;
        v_entity_id   := NEW.entity_id;
    END IF;

    -- Resolve a sub-entity citation up to the top-level entity the feed tracks.
    IF v_entity_type = 'person_name' THEN
        SELECT 'person', person_id INTO v_owner_type, v_owner_id
        FROM person_names WHERE id = v_entity_id;
    ELSIF v_entity_type = 'entity_event' THEN
        SELECT entity_type, entity_id INTO v_owner_type, v_owner_id
        FROM entity_events WHERE id = v_entity_id;
    ELSE
        v_owner_type := v_entity_type;
        v_owner_id   := v_entity_id;
    END IF;

    IF v_owner_id IS NULL THEN
        RETURN NULL;  -- parent already gone (e.g. cascade delete); nothing to touch
    END IF;

    IF v_owner_type = 'organization' THEN
        UPDATE organizations SET updated_at = NOW() WHERE id = v_owner_id;
    ELSIF v_owner_type = 'person' THEN
        UPDATE people SET updated_at = NOW() WHERE id = v_owner_id;
    ELSIF v_owner_type = 'jurisdiction' THEN
        UPDATE jurisdictions SET updated_at = NOW() WHERE id = v_owner_id;
    ELSIF v_owner_type = 'role' THEN
        UPDATE roles SET updated_at = NOW() WHERE id = v_owner_id;
    ELSIF v_owner_type = 'role_assignment' THEN
        UPDATE role_assignments SET updated_at = NOW() WHERE id = v_owner_id;
    END IF;

    RETURN NULL;
END;
$$;

CREATE OR REPLACE TRIGGER trg_touch_entity_on_citation_change
    AFTER INSERT OR UPDATE OR DELETE ON citations
    FOR EACH ROW EXECUTE FUNCTION touch_parent_on_citation_change();

CREATE OR REPLACE TRIGGER trg_updated_at_citations
    BEFORE UPDATE ON citations
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- =============================================================================
-- Migration: urls/social_links/url_types/platforms → link_types/links
-- Idempotent: checks table existence before operating. Safe to re-run.
-- =============================================================================
DO $$
BEGIN
    -- Migrate url_types → link_types (is_social = FALSE)
    IF EXISTS (
        SELECT 1 FROM information_schema.tables WHERE table_name = 'url_types' AND table_schema = 'public'
    ) THEN
        INSERT INTO link_types (id, slug, display_name, is_social)
        SELECT id, slug, display_name, FALSE FROM url_types
        ON CONFLICT (slug) DO NOTHING;
    END IF;

    -- Migrate platforms → link_types (is_social = TRUE)
    IF EXISTS (
        SELECT 1 FROM information_schema.tables WHERE table_name = 'platforms' AND table_schema = 'public'
    ) THEN
        INSERT INTO link_types (id, slug, display_name, is_social)
        SELECT id, slug, display_name, TRUE FROM platforms
        ON CONFLICT (slug) DO NOTHING;
    END IF;

    -- Migrate urls → links
    IF EXISTS (
        SELECT 1 FROM information_schema.tables WHERE table_name = 'urls' AND table_schema = 'public'
    ) THEN
        INSERT INTO links (id, entity_type, entity_id, url, link_type_id,
                           is_active, created_at)
        SELECT u.id, u.entity_type, u.entity_id, u.url,
               lt.id, TRUE, u.created_at
        FROM urls u
        JOIN url_types ut ON ut.id = u.url_type_id
        JOIN link_types lt ON lt.slug = ut.slug
        ON CONFLICT (id) DO NOTHING;

        DROP TABLE urls;
    END IF;

    -- Migrate social_links → links
    IF EXISTS (
        SELECT 1 FROM information_schema.tables WHERE table_name = 'social_links' AND table_schema = 'public'
    ) THEN
        INSERT INTO links (id, entity_type, entity_id, url, link_type_id,
                           is_active, created_at)
        SELECT sl.id, sl.entity_type, sl.entity_id, sl.url,
               lt.id, TRUE, sl.created_at
        FROM social_links sl
        JOIN platforms p ON p.id = sl.platform_id
        JOIN link_types lt ON lt.slug = p.slug
        ON CONFLICT (id) DO NOTHING;

        DROP TABLE social_links;
    END IF;

    -- Drop old lookup tables (no longer referenced)
    DROP TABLE IF EXISTS url_types;
    DROP TABLE IF EXISTS platforms;
END $$;

-- =============================================================================
-- Seed Data
-- =============================================================================

DROP TABLE IF EXISTS pg_temp._seed_link_types;
CREATE TEMP TABLE _seed_link_types (LIKE link_types INCLUDING ALL);

INSERT INTO _seed_link_types (id, slug, display_name, is_social) VALUES
    ('01KKZ3WGJRPV2TDZV672NWFE8G', 'twitter',      'Twitter / X',                      TRUE),
    ('01KKZ3WGJRPV2TDZV672NWFE8H', 'bluesky',      'Bluesky',                          TRUE),
    ('01KKZ3WGJSZF0F96SMYC000AVA', 'linkedin',     'LinkedIn',                         TRUE),
    ('01KKZ3WGJSZF0F96SMYC000AVB', 'mastodon',     'Mastodon',                         TRUE),
    ('01KKZ3WGJSZF0F96SMYC000AVC', 'instagram',    'Instagram',                        TRUE),
    ('01KKZ3WGJSZF0F96SMYC000AVD', 'facebook',     'Facebook',                         TRUE),
    ('01KKZ3WGJSZF0F96SMYC000AVE', 'youtube',      'YouTube',                          TRUE),
    ('01KKZ3WGJSZF0F96SMYC000AVF', 'flickr',       'Flickr',                           TRUE),
    ('01KKZ3WGJSZF0F96SMYC000AVG', 'website',      'Official Website',                 FALSE),
    ('01KKZ3WGJSZF0F96SMYC000AVH', 'profile',      'Profile',                          FALSE),
    ('01KKZ3WGJSZF0F96SMYC000AVJ', 'wa_pdc',       'WA Public Disclosure Commission',  FALSE),
    ('01KKZ3WGJSZF0F96SMYC000AVK', 'sec_form_d',   'SEC Form D',                       FALSE),
    ('01KKZ3WGJSZF0F96SMYC000AVM', 'wikipedia',    'Wikipedia',                        FALSE),
    ('01KKZ3WGJSZF0F96SMYC000AVN', 'other',        'Other',                            FALSE),
    ('01KM0YSNEMMPY35FSS3CX49SFJ', 'google_drive', 'Google Drive',                     FALSE);

SELECT reconcile_seeded_slugs('link_types', '_seed_link_types');

INSERT INTO link_types (id, slug, display_name, is_social)
SELECT id, slug, display_name, is_social
FROM _seed_link_types
ON CONFLICT (id) DO UPDATE SET
    slug         = EXCLUDED.slug,
    display_name = EXCLUDED.display_name,
    is_social    = EXCLUDED.is_social;

DROP TABLE _seed_link_types;

-- Reconcile entity_identifier_types.entity_type CHECK before seeding the rows
-- that need it (jurisdiction #168, role #808); CREATE TABLE IF NOT EXISTS carries
-- the current shape only for fresh DBs. Absent → add, stale → replace, current →
-- untouched (same pg_constraint row). Keyed on pg_constraint, which does not
-- depend on the applying role owning the table as information_schema does. The
-- marker is the rendered literal 'role'::text: a bare %role% always matches
-- 'role_assignment'.
DO $$
DECLARE
    v_def TEXT;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO v_def
    FROM pg_constraint
    WHERE conrelid = 'entity_identifier_types'::regclass
      AND conname = 'entity_identifier_types_entity_type_check';
    IF v_def IS NOT NULL AND v_def LIKE '%''role''::text%' THEN
        RETURN;
    END IF;
    IF v_def IS NOT NULL THEN
        ALTER TABLE entity_identifier_types DROP CONSTRAINT entity_identifier_types_entity_type_check;
    END IF;
    ALTER TABLE entity_identifier_types ADD CONSTRAINT entity_identifier_types_entity_type_check
        CHECK (entity_type IN ('organization', 'person', 'role', 'role_assignment', 'jurisdiction'));
END $$;

-- Add is_internal column to existing DBs (#198).
-- Fresh DBs already have it from the CREATE TABLE above.
DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name   = 'entity_identifier_types'
          AND column_name  = 'is_internal'
    ) THEN
        ALTER TABLE entity_identifier_types
            ADD COLUMN is_internal BOOLEAN NOT NULL DEFAULT FALSE;
    END IF;
END $$;

-- The WA scheme rows below (*_wa_*, #490/#502) are HISTORY, not contract: they
-- hold identifiers recorded before the dataset-subscription cutover, and stay
-- seeded only so a rebuilt DB can hold the rows that reference them. usa-wa's
-- published crosswalk owns the WA scheme graph; the applier writes none of them.
-- docs/IDENTIFIERS.md § Identifier types.
DROP TABLE IF EXISTS pg_temp._seed_entity_identifier_types;
CREATE TEMP TABLE _seed_entity_identifier_types (LIKE entity_identifier_types INCLUDING ALL);

INSERT INTO _seed_entity_identifier_types (id, entity_type, slug, display_name, full_name, is_internal) VALUES
    ('01KKZ3WGJSZF0F96SMYC000AVP', 'organization',    'org_ubi',       'UBI',    'Washington Unified Business Identifier',                   FALSE),
    ('01KKZ3WGJSZF0F96SMYC000AVQ', 'organization',    'org_wslcb',     'WSLCB',  'WA State Liquor and Cannabis Board License',               FALSE),
    ('01KKZ3WGJSZF0F96SMYC000AVR', 'organization',    'org_wa_pdc',    'WA PDC', 'Washington State Public Disclosure Commission',            FALSE),
    ('01KKZ3WGJSZF0F96SMYC000AVS', 'person',          'person_wa_pdc', 'WA PDC', 'Washington State Public Disclosure Commission',            FALSE),
    ('01KKZ3WGJSZF0F96SMYC000AVT', 'person',          'person_ssn',    'SSN',    'United States Social Security Number',                     FALSE),
    ('01KKZ3WGJSZF0F96SMYC000AVV', 'role_assignment', 'role_wa_pdc',   'WA PDC', 'Washington State Public Disclosure Commission',            FALSE),
    ('01KKZ3WGJSZF0F96SMYC000AVW', 'person',          'person_wa_legislature_member_id',  'WA Legislature', 'Washington State Legislature Member ID',        FALSE),
    ('01KKZ3WGJSZF0F96SMYC000AVX', 'organization',    'org_wa_legislature_committee_id',  'WA Legislature', 'Washington State Legislature Committee ID',     FALSE),
    -- Jurisdiction identifiers (#168)
    ('01KT0HK3452TNDD2WM8E50ZTBM', 'jurisdiction',    'jur_ocd',       'OCD',        'Open Civic Data Identifier',       FALSE),
    ('01KT0HK3452TNDD2WM8E50ZTBN', 'jurisdiction',    'jur_fips',      'FIPS',       'Census FIPS Code',                 FALSE),
    ('01KT0HK3452TNDD2WM8E50ZTBP', 'jurisdiction',    'jur_iso3166_2', 'ISO 3166-2', 'ISO 3166-2 Subdivision Code',      FALSE),
    -- Jurisdiction slug identifier (#183)
    ('01KT0HK3452TNDD2WM8E50ZTBQ', 'jurisdiction',    'jur_slug',      'Slug',       'Jurisdiction Slug',                FALSE),
    -- WA legislature org identifier types (#225)
    ('01KVJWW7YCKYMY4ZEEZWPKZT5H', 'organization',    'org_wa_legislature_chamber', 'WA Chamber',     'Washington State Legislature Chamber', FALSE),
    ('01KVJWW7YCKYMY4ZEEZWPKZT5J', 'organization',    'org_wa_legislature',         'WA Legislature', 'Washington State Legislature',        FALSE),
    -- WA political-party org identifier (#270): deterministic attach of a party
    -- Org by stable key (value convention: bare lowercase slug — democratic,
    -- republican). Existing party Orgs backfilled via a one-off script.
    ('01KWW0ZAM6C540AD40V48QBYJM', 'organization',    'org_wa_party',               'WA Party',       'Washington State Political Party',     FALSE),
    -- PM-native internal identifiers (#198): resolve directly by PM ULID, never NEW
    ('01KTVHGATRG3WEN9NXATTA2RA9', 'organization',    'pm_org_id',        'PM Org',        'Power Map Organization ID',             TRUE),
    ('01KTVHGATRG3WEN9NXATTA2RAA', 'person',          'pm_person_id',     'PM Person',     'Power Map Person ID',                   TRUE),
    ('01KTVHGATRG3WEN9NXATTA2RAB', 'jurisdiction',    'pm_jur_id',        'PM Jur',        'Power Map Jurisdiction ID',             TRUE),
    ('01KTVHGATRG3WEN9NXATTA2RAC', 'role_assignment', 'pm_assignment_id', 'PM Assignment', 'Power Map Role Assignment ID',          TRUE),
    -- Observo manual speaker labeling (#279): operator-created Person from voice
    -- diarization. Value is an Observo-generated ULID (opaque, stable per manual
    -- create). is_internal=FALSE so observations can create a new Person; cross-
    -- real-person dedupe happens via voice /identify, not this identifier.
    ('01KWZ3FM3H7M35RFEJWVBRBNZ1', 'person',          'observo_speaker',  'Observo Speaker', 'Observo Manual Speaker Label',       FALSE),
    -- WA PDC filer registration key (#293): person_wa_pdc holds PDC's numeric
    -- person_id (person-stable key); the per-filer registration key extracted
    -- from the legacy URL-form values lives here. Backfilled by
    -- scripts/migrate_person_wa_pdc_identifiers.py.
    ('01KXK8AYH1MTCEZ9E5G2VR28KE', 'person',          'person_wa_pdc_filer', 'WA PDC Filer', 'Washington State Public Disclosure Commission Filer ID', FALSE),
    -- WA PDC lobbyist agent key (#295): person-stable agent_id from PDC's
    -- Lobbyist Agents SODA dataset (bp5b-jrti). A person may carry multiple
    -- values (PDC keeps duplicate agent rows for name variants). Replaces the
    -- legacy accesshub node URLs, which keyed the lobbyist FIRM's directory
    -- page, not the person. Backfilled by
    -- scripts/migrate_person_wa_pdc_accesshub.py.
    ('01KXKPV2N8WK22EAQ0Q1NZG7RJ', 'person',          'person_wa_pdc_lobbyist_agent', 'WA PDC Lobbyist Agent', 'Washington State Public Disclosure Commission Lobbyist Agent ID', FALSE),
    -- WA PDC campaign-finance committee key (#296): org_wa_pdc holds the numeric
    -- LOBBYIST firm filer_id; a PAC/committee's CAMPAIGN-FINANCE filer_id is a
    -- distinct PDC subsystem and lives here (value convention: the bare
    -- space-padded committee filer_id, e.g. 'LABORG 503', mirroring
    -- person_wa_pdc_filer). Backfilled from legacy campaign-explorer committee
    -- URLs by scripts/cleanup_org_wa_pdc_remnants.py.
    ('01KXKZY20D3FT8VN9310XKJQX0', 'organization',    'org_wa_pdc_committee', 'WA PDC Committee', 'Washington State Public Disclosure Commission Campaign-Finance Committee Filer ID', FALSE),
    -- WA Legislature archival roster identity (#456): person_wa_legislature_member_id
    -- only reaches back to 1991, the floor of the WSL sponsor wire. The
    -- Legislature's official 1889-2025 roster PDF (usa-wa#228) mints ~2,494
    -- earlier legislators, which need an anchor of their own. Value convention:
    -- '<name fold>:<first session year>' (e.g. 'aeolson:1923') -- the fold strips
    -- position suffixes, parentheticals, nicknames and honorifics, and the pair is
    -- deterministic: re-deriving it from the archived PDF plus the checked-in
    -- adjudication tables reproduces the same key, so it is stable rather than
    -- run-scoped. is_internal=FALSE so a roster observation can create a Person.
    ('01M0JJV06B4658AKYH3MTSXFNF', 'person',          'person_wa_legislature_roster', 'WA Legislature Roster', 'Washington State Legislature Roster Identity', FALSE),
    -- PM-native role id (#808): addresses a role definition, never creates one.
    -- The role observation route keeps its own pm_role_id branch; seeding it puts
    -- the type in the catalog and refuses it in additional_identifiers as internal.
    ('01M7DPQM7DCK3GW6EPCFA59J06', 'role',            'pm_role_id',       'PM Role',       'Power Map Role ID',                     TRUE),
    -- Cannabis Observer site records (#808, CannObserv/cli#1295): the value is the
    -- site record's ulid. The CLI addresses an entity by pm_* and attaches these via
    -- additional_identifiers -- addressing BY one of them creates on an unknown value.
    -- 'role_' + 'assignment_' spells the assignment type in full here, unlike the
    -- older role_wa_pdc, which names an assignment type with the bare 'role_' prefix.
    -- uq_identifiers_cannabis_observer (#812) names these four ids as literals in
    -- its predicate: never re-id them, or the index silently stops covering a type.
    ('01M7DPQMCVA815DZ2M8PXS198H', 'organization',    'org_cannabis_observer',             'Cannabis Observer', 'Cannabis Observer Organization ULID',    FALSE),
    ('01M7DPQMH6CXKNTY183BXDMN1V', 'person',          'person_cannabis_observer',          'Cannabis Observer', 'Cannabis Observer Person ULID',          FALSE),
    ('01M7DPQMPBJEQ52A6TN3GGTGDA', 'role',            'role_cannabis_observer',            'Cannabis Observer', 'Cannabis Observer Role ULID',            FALSE),
    ('01M7DPQMVS8Y6PX1KB5CES7SGQ', 'role_assignment', 'role_assignment_cannabis_observer', 'Cannabis Observer', 'Cannabis Observer Role Assignment ULID', FALSE),
    -- Producer-minted ids (#879, CannObserv/cli#1386): a deliberate create of a
    -- person or organization that holds no external identifier. The value is a
    -- ULID the cli mints: an unknown value creates the record, a re-send attaches
    -- to it, and a search on the value recovers it after a timeout. People carry
    -- no source_key_id, so the slug also records which producer minted the
    -- record. uq_identifiers_cannabis_observer covers both ids as literals, like
    -- the four above: never re-id them.
    ('01M8ARJWFZJMP5XDQECCMSRXZB', 'organization',    'org_co_operator',    'CO Operator', 'Cannabis Observer Operator-Minted Organization ULID', FALSE),
    ('01M8ARJWG12ZK4V10BA5PM0N7J', 'person',          'person_co_operator', 'CO Operator', 'Cannabis Observer Operator-Minted Person ULID',       FALSE);

SELECT reconcile_seeded_slugs('entity_identifier_types', '_seed_entity_identifier_types');

INSERT INTO entity_identifier_types (id, entity_type, slug, display_name, full_name, is_internal)
SELECT id, entity_type, slug, display_name, full_name, is_internal
FROM _seed_entity_identifier_types
ON CONFLICT (id) DO UPDATE SET
    entity_type  = EXCLUDED.entity_type,
    slug         = EXCLUDED.slug,
    display_name = EXCLUDED.display_name,
    full_name    = EXCLUDED.full_name,
    is_internal  = EXCLUDED.is_internal;

DROP TABLE _seed_entity_identifier_types;

-- =============================================================================
-- Jurisdiction Seed Data (#168)
-- =============================================================================

DROP TABLE IF EXISTS pg_temp._seed_jurisdiction_types;
CREATE TEMP TABLE _seed_jurisdiction_types (LIKE jurisdiction_types INCLUDING ALL);

INSERT INTO _seed_jurisdiction_types (id, slug, display_name) VALUES
    ('01KT0HK3452TNDD2WM8E50ZTAS', 'country',                    'Country'),
    ('01KT0HK3452TNDD2WM8E50ZTAT', 'state',                      'State'),
    ('01KT0HK3452TNDD2WM8E50ZTAV', 'county',                     'County'),
    ('01KT0HK3452TNDD2WM8E50ZTAW', 'city',                       'City'),
    ('01KT0HK3452TNDD2WM8E50ZTAX', 'legislative_district_upper', 'Legislative District (Upper)'),
    ('01KT0HK3452TNDD2WM8E50ZTAY', 'legislative_district_lower', 'Legislative District (Lower)'),
    ('01KTG6F35E4PW9PJXJ88MHY0QB', 'legislative_district',       'Legislative District'),
    ('01KT0HK3452TNDD2WM8E50ZTAZ', 'congressional_district',     'Congressional District'),
    ('01KT0HK3452TNDD2WM8E50ZTB0', 'tribal',                     'Tribal'),
    ('01KT0HK3452TNDD2WM8E50ZTB1', 'territory',                  'Territory'),
    ('01KT0HK3452TNDD2WM8E50ZTB2', 'special_district',           'Special District'),
    ('01KT0HK3452TNDD2WM8E50ZTB3', 'school_district',            'School District'),
    ('01KT0HK3452TNDD2WM8E50ZTB4', 'judicial_district',          'Judicial District'),
    ('01KT0HK3452TNDD2WM8E50ZTB5', 'metropolitan',               'Metropolitan'),
    ('01KT0HK3452TNDD2WM8E50ZTB6', 'borough',                    'Borough'),
    ('01KT0HK3452TNDD2WM8E50ZTB7', 'township',                   'Township'),
    ('01KT0HK3452TNDD2WM8E50ZTB8', 'village',                    'Village');

SELECT reconcile_seeded_slugs('jurisdiction_types', '_seed_jurisdiction_types');

INSERT INTO jurisdiction_types (id, slug, display_name)
SELECT id, slug, display_name
FROM _seed_jurisdiction_types
ON CONFLICT (id) DO UPDATE SET
    slug         = EXCLUDED.slug,
    display_name = EXCLUDED.display_name;

DROP TABLE _seed_jurisdiction_types;

DROP TABLE IF EXISTS pg_temp._seed_jurisdiction_relationship_types;
CREATE TEMP TABLE _seed_jurisdiction_relationship_types (LIKE jurisdiction_relationship_types INCLUDING ALL);

INSERT INTO _seed_jurisdiction_relationship_types (id, slug, display_name, category, is_symmetric) VALUES
    ('01KT0HK3452TNDD2WM8E50ZTB9', 'is_fully_contained_by', 'Is Fully Contained By', 'spatial', FALSE),
    ('01KT0HK3452TNDD2WM8E50ZTBA', 'borders',          'Borders',           'spatial',    TRUE),
    ('01KT0HK3452TNDD2WM8E50ZTBB', 'overlaps',         'Overlaps',          'spatial',    TRUE),
    ('01KT0HK3452TNDD2WM8E50ZTBC', 'governs',          'Governs',           'governance', FALSE),
    ('01KT0HK3452TNDD2WM8E50ZTBD', 'delegates_to',     'Delegates To',      'governance', FALSE),
    ('01KT0HK3452TNDD2WM8E50ZTBE', 'administers',      'Administers',       'governance', FALSE),
    ('01KT0HK3452TNDD2WM8E50ZTBF', 'represents',       'Represents',        'functional', FALSE),
    ('01KT0HK3452TNDD2WM8E50ZTBG', 'coextensive_with', 'Coextensive With',  'functional', TRUE),
    ('01KT0HK3452TNDD2WM8E50ZTBH', 'supersedes',       'Supersedes',        'lineage',    FALSE),
    ('01KT0HK3452TNDD2WM8E50ZTBJ', 'evolved_from',     'Evolved From',      'lineage',    FALSE),
    ('01KT0HK3452TNDD2WM8E50ZTBK', 'merged_into',      'Merged Into',       'lineage',    FALSE);

SELECT reconcile_seeded_slugs('jurisdiction_relationship_types', '_seed_jurisdiction_relationship_types');

INSERT INTO jurisdiction_relationship_types (id, slug, display_name, category, is_symmetric)
SELECT id, slug, display_name, category, is_symmetric
FROM _seed_jurisdiction_relationship_types
ON CONFLICT (id) DO UPDATE SET
    slug         = EXCLUDED.slug,
    display_name = EXCLUDED.display_name,
    category     = EXCLUDED.category,
    is_symmetric = EXCLUDED.is_symmetric;

DROP TABLE _seed_jurisdiction_relationship_types;

-- Rename is_seat → expects_jurisdiction on existing DBs (#271); add it on DBs
-- predating both (#268). Fresh DBs already have expects_jurisdiction from the
-- CREATE TABLE above.
DO $$ BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema='public' AND table_name='role_types' AND column_name='is_seat'
    ) THEN
        ALTER TABLE role_types RENAME COLUMN is_seat TO expects_jurisdiction;
    ELSIF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema='public' AND table_name='role_types'
          AND column_name='expects_jurisdiction'
    ) THEN
        ALTER TABLE role_types ADD COLUMN expects_jurisdiction BOOLEAN NOT NULL DEFAULT FALSE;
    END IF;
END $$;

-- Add requires_qualifier on existing DBs (#273). Fresh DBs already have it from
-- the CREATE TABLE above.
DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema='public' AND table_name='role_types'
          AND column_name='requires_qualifier'
    ) THEN
        ALTER TABLE role_types ADD COLUMN requires_qualifier BOOLEAN NOT NULL DEFAULT FALSE;
    END IF;
END $$;

-- Add forbids_qualifier + its exclusivity CHECK on existing DBs (#302). Fresh
-- DBs already have both from the CREATE TABLE above.
DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema='public' AND table_name='role_types'
          AND column_name='forbids_qualifier'
    ) THEN
        ALTER TABLE role_types ADD COLUMN forbids_qualifier BOOLEAN NOT NULL DEFAULT FALSE;
    END IF;
END $$;

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.table_constraints
        WHERE table_schema='public' AND table_name='role_types'
          AND constraint_name='chk_role_type_qualifier_policy'
    ) THEN
        ALTER TABLE role_types ADD CONSTRAINT chk_role_type_qualifier_policy
            CHECK (NOT (requires_qualifier AND forbids_qualifier));
    END IF;
END $$;

-- Add occupancy + its CHECK on existing DBs (#506). Fresh DBs already have both
-- from the CREATE TABLE above.
DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema='public' AND table_name='role_types'
          AND column_name='occupancy'
    ) THEN
        ALTER TABLE role_types ADD COLUMN occupancy TEXT NOT NULL DEFAULT 'shared';
    END IF;
END $$;

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.table_constraints
        WHERE table_schema='public' AND table_name='role_types'
          AND constraint_name='chk_role_type_occupancy'
    ) THEN
        ALTER TABLE role_types ADD CONSTRAINT chk_role_type_occupancy
            CHECK (occupancy IN ('single', 'shared'));
    END IF;
END $$;

-- Role-type classifier seed (#261, #266). Governance rubric — the aggregation
-- test, the domain-prefix convention, concept-vs-label, and coarse-vs-specific —
-- lives in docs/SCHEMA.md §"Role-type vocabulary — governance". In short:
-- a slug earns a row only if you'd query "all of them" across orgs; every
-- non-jurisdictional slug is prefixed by the org-kind it attaches to
-- (committee_/chamber_/legislature_/party_). expects_jurisdiction marks an
-- office normally attached with a jurisdiction (#268/#271) — only the
-- jurisdictional seat rows are; the upsert backfills it on existing rows.
-- requires_qualifier (#273) is TRUE only for per-position districted offices:
-- a WA House seat is positioned (Position 1/2), a state senator is
-- one-per-district (NULL qualifier is valid),
-- and state_representative_at_large (#302 — the pre-1965 WA House, before Ch. 52
-- Laws of 1965 introduced Position 1/2) is deliberately positionless: its seats
-- were fungible, so the qualifier stays NULL and multiplicity is expressed as N
-- concurrent role_assignments on the one role. occupancy (#506) is `single` for
-- the districted seats only; every other type makes no claim (`shared`).
-- state_representative_elect / state_senator_elect (#883, usa-wa#600) are the
-- member-elect's seat: a 2026 winner from the race call to the day before the
-- term opens, on a `seat-elect:` role of its own. Each mirrors its seat's flags
-- (tests/core/test_role_type_seed.py), and a re-elected incumbent holds both
-- roles at once — two roles, so never a seat-occupancy pair.
-- committee_chair_elect … committee_assistant_ranking_member_elect (#1011,
-- usa-wa#676) are a caucus's projected committee officer, named before the
-- chamber votes on day one: a dated window, never active, on a role of its own.
-- Each mirrors its officer's flags; all four are seeded though only Democratic
-- caucuses publish today, so a Republican slate needs no deploy. New fixed ids
-- skip …3 and …G: the retire blocks below delete those by id.
-- Seeded ahead of the data, unlike
-- the reserved peers below, because role_types has NO remote write path —
-- resolve_role rejects an unknown slug, so an unseeded type would bounce every
-- pre-1965 observation as `role_type_not_found`.
-- #266 vocab (all non-jurisdictional, expects_jurisdiction/requires_qualifier
-- FALSE): coarse chamber_leader/chamber_officer/legislature_staff/party_member
-- (specific office carried by the free-text title) + the committee positions.
-- The prefix convention reaches non-jurisdictional slugs only, so the
-- jurisdictional seat types stay unprefixed by scope; state_representative and
-- state_senator are additionally grandfathered against renaming (renaming a
-- public-API slug is breaking). Reserved-but-not-seeded
-- peers (chamber_majority_leader, ...) are seeded only on first observation.
-- The pre-#266 coarse `member` was split into committee_member + party_member.
-- #303 vocab (all non-jurisdictional, every flag FALSE, occupancy `shared`): the
-- coarse organization functions org_owner/org_founder/org_officer/
-- org_board_member/org_lobbyist/org_member/org_staff, for any org, public or
-- private, without a more specific prefix. The org's own label (CEO, President,
-- Executive Director, Chairman, Co-Owner) stays in the title. Seeded ahead of the
-- data for the same reason as the at-large seat: no remote write path.
-- org_executive was folded into org_officer (2026-11-29 revision; retired below).
-- Reserved-not-seeded: org_board_chair. tests/core/test_role_type_prefix_sweep.py
-- enforces the prefixes.
DROP TABLE IF EXISTS pg_temp._seed_role_types;
CREATE TEMP TABLE _seed_role_types (LIKE role_types INCLUDING ALL);

INSERT INTO _seed_role_types (id, slug, display_name, expects_jurisdiction, requires_qualifier, forbids_qualifier, occupancy) VALUES
    ('01KX0000000000000000000001', 'state_representative',                'State Representative',                TRUE,  TRUE,  FALSE, 'single'),
    ('01KX0000000000000000000002', 'state_senator',                      'State Senator',                      TRUE,  FALSE, FALSE, 'single'),
    ('01KX000000000000000000000D', 'state_representative_at_large',      'State Representative (At-Large)',    TRUE,  FALSE, TRUE,  'shared'),
    ('01KX000000000000000000000N', 'state_representative_elect',         'State Representative-elect',         TRUE,  TRUE,  FALSE, 'single'),
    ('01KX000000000000000000000P', 'state_senator_elect',                'State Senator-elect',                TRUE,  FALSE, FALSE, 'single'),
    ('01KX0000000000000000000004', 'chamber_leader',                     'Chamber Leader',                     FALSE, FALSE, FALSE, 'shared'),
    ('01KX0000000000000000000005', 'chamber_officer',                    'Chamber Officer',                    FALSE, FALSE, FALSE, 'shared'),
    ('01KX0000000000000000000006', 'committee_chair',                    'Committee Chair',                    FALSE, FALSE, FALSE, 'shared'),
    ('01KX0000000000000000000007', 'committee_vice_chair',               'Committee Vice Chair',               FALSE, FALSE, FALSE, 'shared'),
    ('01KX0000000000000000000008', 'committee_ranking_member',           'Committee Ranking Member',           FALSE, FALSE, FALSE, 'shared'),
    ('01KX0000000000000000000009', 'committee_assistant_ranking_member', 'Committee Assistant Ranking Member', FALSE, FALSE, FALSE, 'shared'),
    ('01KX000000000000000000000R', 'committee_chair_elect',              'Committee Chair-elect',              FALSE, FALSE, FALSE, 'shared'),
    ('01KX000000000000000000000S', 'committee_vice_chair_elect',         'Committee Vice Chair-elect',         FALSE, FALSE, FALSE, 'shared'),
    ('01KX000000000000000000000T', 'committee_ranking_member_elect',     'Committee Ranking Member-elect',     FALSE, FALSE, FALSE, 'shared'),
    ('01KX000000000000000000000V', 'committee_assistant_ranking_member_elect', 'Committee Assistant Ranking Member-elect', FALSE, FALSE, FALSE, 'shared'),
    ('01KX000000000000000000000A', 'committee_member',                   'Committee Member',                   FALSE, FALSE, FALSE, 'shared'),
    ('01KX000000000000000000000B', 'legislature_staff',                  'Legislative Staff',                  FALSE, FALSE, FALSE, 'shared'),
    ('01KX000000000000000000000C', 'party_member',                       'Party Member',                       FALSE, FALSE, FALSE, 'shared'),
    ('01KX000000000000000000000E', 'org_owner',                          'Organization Owner',                 FALSE, FALSE, FALSE, 'shared'),
    ('01KX000000000000000000000F', 'org_founder',                        'Organization Founder',               FALSE, FALSE, FALSE, 'shared'),
    ('01KX000000000000000000000H', 'org_officer',                        'Organization Officer',               FALSE, FALSE, FALSE, 'shared'),
    ('01KX000000000000000000000J', 'org_board_member',                   'Organization Board Member',          FALSE, FALSE, FALSE, 'shared'),
    ('01KX000000000000000000000K', 'org_lobbyist',                       'Organization Lobbyist',              FALSE, FALSE, FALSE, 'shared'),
    ('01KX000000000000000000000M', 'org_member',                         'Organization Member',                FALSE, FALSE, FALSE, 'shared'),
    ('01KX000000000000000000000Q', 'org_staff',                          'Organization Staff',                 FALSE, FALSE, FALSE, 'shared');

SELECT reconcile_seeded_slugs('role_types', '_seed_role_types');

INSERT INTO role_types (id, slug, display_name, expects_jurisdiction, requires_qualifier, forbids_qualifier, occupancy)
SELECT id, slug, display_name, expects_jurisdiction, requires_qualifier, forbids_qualifier, occupancy
FROM _seed_role_types
ON CONFLICT (id) DO UPDATE SET
    slug                 = EXCLUDED.slug,
    display_name         = EXCLUDED.display_name,
    expects_jurisdiction = EXCLUDED.expects_jurisdiction,
    requires_qualifier   = EXCLUDED.requires_qualifier,
    forbids_qualifier    = EXCLUDED.forbids_qualifier,
    occupancy            = EXCLUDED.occupancy;

DROP TABLE _seed_role_types;

-- Retire the coarse `member` classifier (#266). It conflated committee and party
-- membership, so "all members" mixed the two; scripts/migrate_member_role_type.py
-- splits it into committee_member + party_member by structural org identifier.
-- Guarded: a DB whose migration hasn't run keeps the row (deleting it would break
-- the roles.role_type_id FK) and gets a WARNING telling the operator what to run.
DO $$
DECLARE remaining INT;
BEGIN
    SELECT count(*) INTO remaining FROM roles WHERE role_type_id = '01KX0000000000000000000003';
    IF remaining = 0 THEN
        DELETE FROM role_types WHERE id = '01KX0000000000000000000003';
    ELSE
        RAISE WARNING
            'role_type `member` still referenced by % role(s) — run '
            'scripts/migrate_member_role_type.py --execute, then re-apply schema', remaining;
    END IF;
END $$;

-- Retire `org_executive` into `org_officer` (#303, 2026-11-29 revision: the line
-- between the chief executive and the other officers bought no query). Its id
-- stays out of the seed, so it is never reused. Guarded the same way: a role
-- still typed `org_executive` keeps the row, and the WARNING says what to do.
DO $$
DECLARE remaining INT;
BEGIN
    SELECT count(*) INTO remaining FROM roles WHERE role_type_id = '01KX000000000000000000000G';
    IF remaining = 0 THEN
        DELETE FROM role_types WHERE id = '01KX000000000000000000000G';
    ELSE
        RAISE WARNING
            'role_type `org_executive` still referenced by % role(s) — retype them '
            '`org_officer`, then re-apply schema', remaining;
    END IF;
END $$;

-- requires_qualifier DB backstop (#273): resolve_role rejects a positionless
-- districted seat at the app layer, but the admin dashboard and direct INSERTs
-- bypass it — enforce the same rule here so no code path can mint one. Cannot be
-- a CHECK (it references another table); a BEFORE trigger is the tool. Defined
-- after the seed so role_types.requires_qualifier is guaranteed to exist.
CREATE OR REPLACE FUNCTION enforce_role_requires_qualifier()
RETURNS TRIGGER
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.jurisdiction_id IS NOT NULL
       AND NEW.qualifier IS NULL
       AND NEW.role_type_id IS NOT NULL
       AND EXISTS (
           SELECT 1 FROM role_types
           WHERE id = NEW.role_type_id AND requires_qualifier
       ) THEN
        RAISE EXCEPTION
            'role_type % requires a qualifier for a districted seat', NEW.role_type_id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

-- Only fires when the columns that decide the outcome change (or on INSERT).
CREATE OR REPLACE TRIGGER trg_role_requires_qualifier
    BEFORE INSERT OR UPDATE OF role_type_id, jurisdiction_id, qualifier ON roles
    FOR EACH ROW EXECUTE FUNCTION enforce_role_requires_qualifier();

-- forbids_qualifier backstop (#302): the mirror of the above. A positionless
-- office (at-large seats — fungible, never individually designated) must reject a
-- qualifier, not merely tolerate its absence; otherwise a stray value mints a
-- second role per district whose synthesized title contradicts itself
-- ("… (At-Large), LD-N, Position 1"). Same reasoning as #273 for why this is a
-- trigger and not a CHECK: it references role_types.
CREATE OR REPLACE FUNCTION enforce_role_forbids_qualifier()
RETURNS TRIGGER
LANGUAGE plpgsql AS $$
BEGIN
    -- Blank/whitespace is absence, not a value — matches resolve_role, so a
    -- direct caller's "" behaves the same as an omitted qualifier.
    IF NEW.qualifier IS NOT NULL
       AND btrim(NEW.qualifier) <> ''
       AND NEW.role_type_id IS NOT NULL
       AND EXISTS (
           SELECT 1 FROM role_types
           WHERE id = NEW.role_type_id AND forbids_qualifier
       ) THEN
        RAISE EXCEPTION
            'role_type % is positionless and forbids a qualifier', NEW.role_type_id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE TRIGGER trg_role_forbids_qualifier
    BEFORE INSERT OR UPDATE OF role_type_id, jurisdiction_id, qualifier ON roles
    FOR EACH ROW EXECUTE FUNCTION enforce_role_forbids_qualifier();

-- =============================================================================
-- Entity Event Types Seed Data (#170)
-- =============================================================================

DROP TABLE IF EXISTS pg_temp._seed_entity_event_types;
CREATE TEMP TABLE _seed_entity_event_types (LIKE entity_event_types INCLUDING ALL);

INSERT INTO _seed_entity_event_types (id, slug, display_name, applies_to, requires_year, requires_linked_entity) VALUES
    -- #947: a birth may carry a month and day without the year.
    ('01KV0000000000000000000001', 'birth',           'Birth',        'person',       FALSE, FALSE),
    ('01KV0000000000000000000002', 'death',           'Death',        'person',       TRUE,  FALSE),
    ('01KV0000000000000000000003', 'marriage',        'Marriage',     'person',       FALSE, TRUE),
    ('01KV0000000000000000000004', 'divorce',         'Divorce',      'person',       FALSE, TRUE),
    ('01KV0000000000000000000005', 'naturalization',  'Naturalization','person',      FALSE, FALSE),
    ('01KV0000000000000000000006', 'founded',         'Founded',      'organization', TRUE,  FALSE),
    ('01KV0000000000000000000007', 'dissolved',       'Dissolved',    'organization', TRUE,  FALSE),
    ('01KV0000000000000000000008', 'merged_with',     'Merged With',  'organization', FALSE, TRUE),
    ('01KV0000000000000000000009', 'split_from',      'Split From',   'organization', FALSE, TRUE),
    ('01KV000000000000000000000A', 'renamed',         'Renamed',      'organization', FALSE, FALSE),
    -- #321: renamed-continuity link — event lives on the PREDECESSOR, linked_entity → successor
    ('01KV000000000000000000000C', 'succeeded_by',    'Succeeded By', 'organization', FALSE, TRUE),
    ('01KV000000000000000000000B', 'other',           'Other',        'both',         FALSE, FALSE);

SELECT reconcile_seeded_slugs('entity_event_types', '_seed_entity_event_types');

INSERT INTO entity_event_types (id, slug, display_name, applies_to, requires_year, requires_linked_entity)
SELECT id, slug, display_name, applies_to, requires_year, requires_linked_entity
FROM _seed_entity_event_types
ON CONFLICT (id) DO UPDATE SET
    slug                   = EXCLUDED.slug,
    display_name           = EXCLUDED.display_name,
    applies_to             = EXCLUDED.applies_to,
    requires_year          = EXCLUDED.requires_year,
    requires_linked_entity = EXCLUDED.requires_linked_entity;

DROP TABLE _seed_entity_event_types;

-- =============================================================================
-- Duplicate Management
-- =============================================================================

CREATE TABLE IF NOT EXISTS duplicate_dismissals (
    id            TEXT        PRIMARY KEY,
    entity_type   TEXT        NOT NULL,
    entity_a_id   TEXT        NOT NULL,
    entity_b_id   TEXT        NOT NULL,
    dismissed_by  TEXT        NOT NULL,
    dismissed_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_dismissal UNIQUE (entity_type, entity_a_id, entity_b_id)
);

-- =============================================================================
-- Application Users & API Keys
-- =============================================================================

-- One row per exe.dev user; keyed by X-ExeDev-UserID. Upserted on each admin login.
CREATE TABLE IF NOT EXISTS app_users (
    id         TEXT        PRIMARY KEY,  -- X-ExeDev-UserID value
    email      TEXT        NOT NULL,     -- X-ExeDev-Email, updated on each login
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE OR REPLACE TRIGGER trg_updated_at_app_users
    BEFORE UPDATE ON app_users
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Hashed static API keys for programmatic access. Direct hard delete (no archive).
CREATE TABLE IF NOT EXISTS api_keys (
    id           TEXT        PRIMARY KEY,         -- ULID
    user_id      TEXT        NOT NULL REFERENCES app_users(id),
    label        TEXT        NOT NULL,
    key_prefix   TEXT        NOT NULL,            -- first 8 chars of raw key, for display
    key_hash     TEXT        NOT NULL UNIQUE,     -- SHA-256 hex of raw key
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_used_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_api_keys_user_id ON api_keys(user_id);

-- =============================================================================
-- API Key Scopes
-- =============================================================================

-- Defines valid scope identifiers for API key access control.
CREATE TABLE IF NOT EXISTS api_key_scope_types (
    id           TEXT PRIMARY KEY,   -- e.g. 'observations:write'
    display_name TEXT NOT NULL,
    description  TEXT NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS api_key_scopes (
    api_key_id   TEXT        NOT NULL REFERENCES api_keys(id) ON DELETE CASCADE,
    scope_id     TEXT        NOT NULL REFERENCES api_key_scope_types(id) ON DELETE RESTRICT,
    granted_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    granted_by   TEXT        REFERENCES app_users(id) ON DELETE SET NULL,
    PRIMARY KEY (api_key_id, scope_id)
);

CREATE INDEX IF NOT EXISTS idx_api_key_scopes_scope
    ON api_key_scopes(scope_id);

-- Seed built-in scope types.
INSERT INTO api_key_scope_types (id, display_name, description) VALUES
    ('observations:write',
     'Observations: Write',
     'Submit identity observations via POST /api/v1/observations')
ON CONFLICT (id) DO NOTHING;

-- Citation provenance scopes (#319).
INSERT INTO api_key_scope_types (id, display_name, description) VALUES
    ('citations:write',
     'Citations: Write',
     'Observe/retract source citations via POST /api/v1/citations/{entity_type}/{id}/observations'),
    ('citations:read',
     'Citations: Read',
     'Read source citations via GET /api/v1/citations/{entity_type}/{id}')
ON CONFLICT (id) DO NOTHING;

-- Assignment-relationship scopes (#301).
INSERT INTO api_key_scope_types (id, display_name, description) VALUES
    ('assignment_relationships:write',
     'Assignment Relationships: Write',
     'Observe/retract role-assignment relationships via POST /api/v1/assignment-relationships/observations'),
    ('assignment_relationships:read',
     'Assignment Relationships: Read',
     'Read role-assignment relationships via GET /api/v1/assignments/{pm_assignment_id}/relationships')
ON CONFLICT (id) DO NOTHING;

-- Person email lookup scope (#875). Its own grant, not any read key: the lookup
-- confirms whether an address belongs to a Person, and a Person's addresses are
-- never served. Granted per key in Settings -> API keys.
INSERT INTO api_key_scope_types (id, display_name, description) VALUES
    ('email_lookup:read',
     'Email Lookup: Read',
     'Find the Person(s) holding an email contact method via POST /api/v1/people/lookup-by-email (returns ids and displayed names, never the address)')
ON CONFLICT (id) DO NOTHING;

-- =============================================================================
-- API Request Log (#260)
-- =============================================================================

-- Append-only observability log of public API traffic. One row per /api/v1/*
-- request, written by the pure-ASGI capture middleware (src/api/public/
-- middleware.py). Structured metadata columns support filtering/aggregation;
-- raw request/response bodies support debug drill-down. Rows older than 90 days
-- are pruned by scripts/prune.py (daily power-map-prune.timer, issue #204).
--
-- result_entity_id intentionally has NO foreign key: the referenced entity may
-- be hard-deleted or merged, and the historical log record must survive. The
-- admin UI resolves it to a link and shows "(removed)" on a 404.
CREATE TABLE IF NOT EXISTS api_request_log (
    id               BIGSERIAL   PRIMARY KEY,
    occurred_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    api_key_id       TEXT        REFERENCES api_keys(id) ON DELETE SET NULL,  -- NULL = unauthenticated/invalid
    method           TEXT        NOT NULL,
    path             TEXT        NOT NULL,
    route_group      TEXT        NOT NULL,          -- 'observations' | 'other' ('changes' until the feed retired, #502)
    entity_type      TEXT,                          -- observations: people|organizations|jurisdictions
    status_code      INT         NOT NULL,
    latency_ms       INT         NOT NULL,
    disposition      TEXT,                          -- observations: new|auto-attached|rejected
    result_entity_id TEXT,                          -- observations: matched/created entity (no FK — may be deleted/merged)
    reason           TEXT,                          -- rejection/error reason code
    item_count       INT,                           -- retired feed (#502): rows delivered; unwritten, drop tracked on #651
    is_empty         BOOLEAN     NOT NULL DEFAULT FALSE,  -- retired feed (#502): empty-poll flag; unwritten, drop tracked on #651
    client_ip        TEXT,
    user_agent       TEXT,
    request_body     JSONB,                         -- raw; NULL for GET/changes
    response_body    JSONB                          -- raw
);

CREATE INDEX IF NOT EXISTS idx_arl_occurred
    ON api_request_log (occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_arl_key_occurred
    ON api_request_log (api_key_id, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_arl_group_occurred
    ON api_request_log (route_group, occurred_at DESC);
-- Partial index for the "problems" view (rejections + 4xx/5xx).
CREATE INDEX IF NOT EXISTS idx_arl_problems
    ON api_request_log (occurred_at DESC)
    WHERE status_code >= 400 OR disposition = 'rejected';

-- =============================================================================
-- Entity Events (#170)
-- =============================================================================

CREATE TABLE IF NOT EXISTS entity_events (
    id                      TEXT PRIMARY KEY,
    entity_type             TEXT NOT NULL CHECK (entity_type IN ('person', 'organization')),
    entity_id               TEXT NOT NULL,
    event_type_id           TEXT NOT NULL REFERENCES entity_event_types(id),

    event_year              INTEGER CHECK (event_year BETWEEN -9999 AND 9999
                                           AND event_year <> 0),
    event_month             INTEGER CHECK (event_month BETWEEN 1 AND 12),
    event_day               INTEGER CHECK (event_day BETWEEN 1 AND 31),
    event_hour              INTEGER CHECK (event_hour BETWEEN 0 AND 23),
    event_minute            INTEGER CHECK (event_minute BETWEEN 0 AND 59),
    event_second            INTEGER CHECK (event_second BETWEEN 0 AND 59),
    event_at                TIMESTAMPTZ,

    event_place_text        TEXT,
    event_place_address_id  TEXT REFERENCES addresses(id) ON DELETE SET NULL,

    linked_entity_type      TEXT CHECK (linked_entity_type IN ('person', 'organization')),
    linked_entity_id        TEXT,

    notes                   TEXT,
    visibility              TEXT NOT NULL DEFAULT 'public'
                            CHECK (visibility IN ('public', 'legal_only', 'hidden')),
    source_key_id           TEXT REFERENCES api_keys(id) ON DELETE SET NULL,
    verified_at             TIMESTAMPTZ,
    archived_at             TIMESTAMPTZ,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    -- No month-requires-year link (#947): a birthday may be known without the
    -- year. A type's own requires_year flag still demands one.
    CONSTRAINT chk_day_requires_month     CHECK (event_day    IS NULL OR event_month  IS NOT NULL),
    CONSTRAINT chk_hour_requires_day      CHECK (event_hour   IS NULL OR event_day    IS NOT NULL),
    CONSTRAINT chk_minute_requires_hour   CHECK (event_minute IS NULL OR event_hour   IS NOT NULL),
    CONSTRAINT chk_second_requires_minute CHECK (event_second IS NULL OR event_minute IS NOT NULL),
    CONSTRAINT chk_linked_entity_pair     CHECK (
        (linked_entity_type IS NULL) = (linked_entity_id IS NULL)
    ),
    CONSTRAINT chk_at_requires_year      CHECK (event_at IS NULL OR event_year IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS idx_entity_events_entity
    ON entity_events(entity_type, entity_id);

CREATE INDEX IF NOT EXISTS idx_entity_events_type
    ON entity_events(event_type_id);

CREATE INDEX IF NOT EXISTS idx_entity_events_entity_active
    ON entity_events(entity_type, entity_id)
    WHERE archived_at IS NULL;

-- #469: reverse-succession lookups ("which org's event links HERE") — the
-- `succeeds` annotation and the chain closure both probe by linked_entity_id.
CREATE INDEX IF NOT EXISTS idx_entity_events_linked_entity
    ON entity_events(linked_entity_id)
    WHERE linked_entity_id IS NOT NULL AND archived_at IS NULL;

-- #469 CR: at most one ACTIVE succeeded_by edge per (predecessor, successor) —
-- closes the concurrent double-link race the app-level chain check cannot.
-- The predicate pins the seeded succeeded_by type id (a fixed constant from
-- the entity_event_types seed above; index predicates cannot join). Duplicates
-- are archived first (keep the earliest row) so the index builds on a DB that
-- already carries them; idempotent — a second run matches nothing.
DO $$ BEGIN
    UPDATE entity_events ev SET archived_at = NOW()
    WHERE ev.event_type_id = '01KV000000000000000000000C'
      AND ev.archived_at IS NULL
      AND EXISTS (
          SELECT 1 FROM entity_events dup
          WHERE dup.event_type_id = ev.event_type_id
            AND dup.entity_id = ev.entity_id
            AND dup.linked_entity_id IS NOT DISTINCT FROM ev.linked_entity_id
            AND dup.archived_at IS NULL
            AND (dup.created_at, dup.id) < (ev.created_at, ev.id)
      );
END $$;

CREATE UNIQUE INDEX IF NOT EXISTS uq_entity_events_succession_edge
    ON entity_events (entity_id, linked_entity_id)
    WHERE event_type_id = '01KV000000000000000000000C'
      AND archived_at IS NULL;

CREATE OR REPLACE TRIGGER trg_updated_at_entity_events
    BEFORE UPDATE ON entity_events
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE OR REPLACE FUNCTION touch_parent_on_entity_event_change()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE
    v_entity_type TEXT;
    v_entity_id   TEXT;
BEGIN
    IF TG_OP = 'DELETE' THEN
        v_entity_type := OLD.entity_type;
        v_entity_id   := OLD.entity_id;
    ELSE
        v_entity_type := NEW.entity_type;
        v_entity_id   := NEW.entity_id;
    END IF;

    IF v_entity_type = 'person' THEN
        UPDATE people SET updated_at = NOW() WHERE id = v_entity_id;
    ELSIF v_entity_type = 'organization' THEN
        UPDATE organizations SET updated_at = NOW() WHERE id = v_entity_id;
    END IF;

    -- #469: a linked ORGANIZATION's public payload derives from this event
    -- (`succeeds` on the successor comes from the predecessor's succeeded_by
    -- row), so touch it too — keeps its ETag and change-feed signal honest.
    -- Both sides of an UPDATE re-link are touched; dedup vs. the owning entity
    -- avoids a double bump when an event links an org to itself.
    IF TG_OP IN ('UPDATE', 'DELETE')
       AND OLD.linked_entity_type = 'organization'
       AND OLD.linked_entity_id IS NOT NULL
       AND OLD.linked_entity_id IS DISTINCT FROM v_entity_id THEN
        UPDATE organizations SET updated_at = NOW() WHERE id = OLD.linked_entity_id;
    END IF;
    IF TG_OP IN ('INSERT', 'UPDATE')
       AND NEW.linked_entity_type = 'organization'
       AND NEW.linked_entity_id IS NOT NULL
       AND NEW.linked_entity_id IS DISTINCT FROM v_entity_id
       AND (TG_OP = 'INSERT'
            OR NEW.linked_entity_id IS DISTINCT FROM OLD.linked_entity_id) THEN
        UPDATE organizations SET updated_at = NOW() WHERE id = NEW.linked_entity_id;
    END IF;

    RETURN NULL;
END;
$$;

CREATE OR REPLACE TRIGGER trg_touch_entity_on_event_change
    AFTER INSERT OR UPDATE OR DELETE ON entity_events
    FOR EACH ROW EXECUTE FUNCTION touch_parent_on_entity_event_change();

-- #608: linked_entity_id is polymorphic, so no real FK can hold it; this is
-- the referencing half of one. A new or changed link takes FOR KEY SHARE on
-- the linked row — an admin hard delete locks that row FOR UPDATE before
-- checking for inbound links, so it waits for this write to commit and then
-- sees it — and a link to a missing row raises foreign_key_violation, as a
-- real FK would, naming the trigger as its constraint so callers can tell it
-- from the event's other FKs. An unchanged link is not rechecked: editing another field
-- of an event must not force a repoint first.
CREATE OR REPLACE FUNCTION lock_event_linked_entity()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.linked_entity_id IS NULL
       OR (TG_OP = 'UPDATE'
           AND NEW.linked_entity_id IS NOT DISTINCT FROM OLD.linked_entity_id
           AND NEW.linked_entity_type IS NOT DISTINCT FROM OLD.linked_entity_type) THEN
        RETURN NEW;
    END IF;
    IF NEW.linked_entity_type = 'organization' THEN
        PERFORM 1 FROM organizations WHERE id = NEW.linked_entity_id FOR KEY SHARE;
    ELSIF NEW.linked_entity_type = 'person' THEN
        PERFORM 1 FROM people WHERE id = NEW.linked_entity_id FOR KEY SHARE;
    ELSE
        -- Unreachable under the column CHECK; a type admitted there later needs
        -- its own branch here, not a silent lookup in people.
        RAISE EXCEPTION 'unsupported linked_entity_type %', NEW.linked_entity_type
            USING ERRCODE = 'check_violation';
    END IF;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'entity_events.linked_entity_id % names no %',
            NEW.linked_entity_id, NEW.linked_entity_type
            USING ERRCODE = 'foreign_key_violation',
                  CONSTRAINT = 'trg_entity_events_linked_entity';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE TRIGGER trg_entity_events_linked_entity
    BEFORE INSERT OR UPDATE OF linked_entity_type, linked_entity_id ON entity_events
    FOR EACH ROW EXECUTE FUNCTION lock_event_linked_entity();

-- #615: the referenced half of #608's FK. Deleting a person or organization
-- that another entity's event links to — archived events included, since
-- unarchiving would restore the link — raises foreign_key_violation, naming
-- the trigger as its constraint. The entity's own events, a self-link included,
-- are not inbound (inbound_link_conflict's rule): hard delete drops them and
-- merge re-homes them. A BEFORE ROW trigger fires once the row is locked, so a
-- link that committed while the delete waited on its FOR KEY SHARE is seen.
-- The admin hard delete refuses first with a named 409, and merges re-point
-- every link first (#611); this is the backstop for every other path.
CREATE OR REPLACE FUNCTION refuse_delete_while_linked()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE
    v_type TEXT := TG_ARGV[0];
BEGIN
    IF EXISTS (
        SELECT 1 FROM entity_events
        WHERE linked_entity_type = v_type
          AND linked_entity_id = OLD.id
          AND NOT (entity_type = v_type AND entity_id = OLD.id)
    ) THEN
        RAISE EXCEPTION '% % is still linked from entity_events', v_type, OLD.id
            USING ERRCODE = 'foreign_key_violation',
                  CONSTRAINT = TG_NAME;
    END IF;
    RETURN OLD;
END;
$$;

CREATE OR REPLACE TRIGGER trg_people_inbound_event_links
    BEFORE DELETE ON people
    FOR EACH ROW EXECUTE FUNCTION refuse_delete_while_linked('person');

CREATE OR REPLACE TRIGGER trg_organizations_inbound_event_links
    BEFORE DELETE ON organizations
    FOR EACH ROW EXECUTE FUNCTION refuse_delete_while_linked('organization');

-- #630: the referenced half of #622's FK. Deleting an entity an identifier
-- still names — through its type's entity_type, so another type's identifier on
-- the same id is no reference — raises foreign_key_violation, naming the
-- trigger as its constraint (restrict, as #608/#615). A stranded identifier
-- would answer <type>_archived for its value for good (#481). The admin hard
-- delete drops identifiers first (delete_entity_ancillary, #605) and merges
-- re-home them; this is the backstop for every other path. A BEFORE ROW
-- trigger fires once the row is locked, so an identifier that committed while
-- the delete waited on the writer's row locks (#622's FOR KEY SHARE, the touch
-- trigger's UPDATE) is seen. Seed reconciliation re-ids
-- identifier types and never deletes an entity, so it never reaches here.
-- idx_identifiers_entity serves the lookup per type id of the entity_type.
CREATE OR REPLACE FUNCTION refuse_delete_while_identified()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE
    v_type TEXT := TG_ARGV[0];
BEGIN
    IF EXISTS (
        SELECT 1 FROM identifiers i
        JOIN entity_identifier_types t ON t.id = i.entity_identifier_type_id
        WHERE t.entity_type = v_type
          AND i.entity_id = OLD.id
    ) THEN
        RAISE EXCEPTION '% % is still named by identifiers', v_type, OLD.id
            USING ERRCODE = 'foreign_key_violation',
                  CONSTRAINT = TG_NAME;
    END IF;
    RETURN OLD;
END;
$$;

CREATE OR REPLACE TRIGGER trg_people_identifiers
    BEFORE DELETE ON people
    FOR EACH ROW EXECUTE FUNCTION refuse_delete_while_identified('person');

CREATE OR REPLACE TRIGGER trg_organizations_identifiers
    BEFORE DELETE ON organizations
    FOR EACH ROW EXECUTE FUNCTION refuse_delete_while_identified('organization');

CREATE OR REPLACE TRIGGER trg_roles_identifiers
    BEFORE DELETE ON roles
    FOR EACH ROW EXECUTE FUNCTION refuse_delete_while_identified('role');

CREATE OR REPLACE TRIGGER trg_role_assignments_identifiers
    BEFORE DELETE ON role_assignments
    FOR EACH ROW EXECUTE FUNCTION refuse_delete_while_identified('role_assignment');

CREATE OR REPLACE TRIGGER trg_jurisdictions_identifiers
    BEFORE DELETE ON jurisdictions
    FOR EACH ROW EXECUTE FUNCTION refuse_delete_while_identified('jurisdiction');

-- #307 CR rounds 1–2: reconcile entity_events CHECKs on pre-existing DBs.
-- CREATE TABLE IF NOT EXISTS no-ops on an existing table, so constraints added
-- inline to the CREATE never reach a DB whose table predates them — prod was
-- missing both constraints below entirely (CR round 2 finding). Each branch is
-- idempotent: replace a pre-#307 event_year clause that still allows year 0
-- (no Gregorian year 0; make_date() errors on it, so a single year-0 row would
-- break every v_org_lifespan join), then ADD either constraint when absent.
-- Per-constraint sub-blocks: a violating row for one constraint must not
-- abort the other's reconciliation, and each WARNING names its constraint.
DO $$ BEGIN
    BEGIN
        IF EXISTS (
            SELECT 1 FROM information_schema.check_constraints
            WHERE constraint_schema = 'public'
              AND constraint_name = 'entity_events_event_year_check'
              AND check_clause NOT LIKE '%<> 0%'
        ) THEN
            ALTER TABLE entity_events
                DROP CONSTRAINT entity_events_event_year_check;
        END IF;
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid = 'entity_events'::regclass
              AND conname = 'entity_events_event_year_check'
        ) THEN
            ALTER TABLE entity_events
                ADD CONSTRAINT entity_events_event_year_check
                CHECK (event_year BETWEEN -9999 AND 9999 AND event_year <> 0);
        END IF;
    EXCEPTION WHEN check_violation THEN
        RAISE WARNING
            'entity_events_event_year_check not added: rows with year-0 (or '
            'out-of-range) event_year exist. Fix them, then re-apply schema.';
    END;
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid = 'entity_events'::regclass
              AND conname = 'chk_at_requires_year'
        ) THEN
            ALTER TABLE entity_events
                ADD CONSTRAINT chk_at_requires_year
                CHECK (event_at IS NULL OR event_year IS NOT NULL);
        END IF;
    EXCEPTION WHEN check_violation THEN
        RAISE WARNING
            'chk_at_requires_year not added: rows with event_at but no '
            'event_year exist. Fix them, then re-apply schema.';
    END;
    -- #947: retire the month-requires-year link on a DB that predates its
    -- removal from the CREATE. A DROP backfills no rows, so this block's place
    -- after trg_updated_at_entity_events is fine (docs/SCHEMA.md: inline drift).
    ALTER TABLE entity_events DROP CONSTRAINT IF EXISTS chk_month_requires_year;
END $$;

-- Repair entity_events.event_place_address_id FK ON DELETE action (#315).
-- The inline `REFERENCES addresses(id) ON DELETE SET NULL` was added after the
-- table already existed in prod, so `CREATE TABLE IF NOT EXISTS` no-op'd it and
-- prod kept the default NO ACTION (confdeltype 'a'): hard-deleting an address
-- referenced by an event errored in prod but nulled the ref on fresh DBs. This
-- is the *modifier* variant of the #307/#312 drift class — the constraint is
-- present, only its action is wrong — so absence-only reconciliation no-ops.
-- Key on confdeltype <> 'n' (idempotent: a correct SET NULL FK is untouched).
DO $$
DECLARE
    fk_name TEXT;
BEGIN
    SELECT c.conname INTO fk_name
    FROM pg_constraint c
    WHERE c.conrelid = 'entity_events'::regclass
      AND c.contype  = 'f'
      AND c.confdeltype <> 'n'  -- 'n' = SET NULL; anything else is drift
      AND c.conname  LIKE '%event_place_address_id%'
    LIMIT 1;

    IF fk_name IS NOT NULL THEN
        EXECUTE format('ALTER TABLE entity_events DROP CONSTRAINT %I', fk_name);
        ALTER TABLE entity_events
            ADD CONSTRAINT entity_events_event_place_address_id_fkey
            FOREIGN KEY (event_place_address_id) REFERENCES addresses(id)
            ON DELETE SET NULL;
    END IF;
END $$;

-- Org lifespan end (#307): earliest non-archived dissolved/merged_with event,
-- resolved to the LATEST date within the event's known precision (year-only
-- 2023 → 2023-12-31; month-only → last day of month) so closing an assignment
-- at ended_on never claims an earlier end than the source supports.
-- renamed/split_from imply continuity elsewhere, not an end; events without a
-- year (merged_with does not require one) derive no bound.
-- #469: a DATED succeeded_by also ends the predecessor — the row is one
-- source-keyed manifestation and the successor row carries on; the event lives
-- on the predecessor, so entity_id grouping needs no special case. An undated
-- succeeded_by (the common producer emit) derives no bound, like merged_with.
CREATE OR REPLACE VIEW v_org_lifespan AS
SELECT ev.entity_id AS organization_id,
       min(
           CASE
               WHEN ev.event_day IS NOT NULL
                   THEN make_date(ev.event_year, ev.event_month, ev.event_day)
               WHEN ev.event_month IS NOT NULL
                   THEN (make_date(ev.event_year, ev.event_month, 1)
                         + INTERVAL '1 month' - INTERVAL '1 day')::date
               ELSE make_date(ev.event_year, 12, 31)
           END
       ) AS ended_on
FROM entity_events ev
JOIN entity_event_types t ON t.id = ev.event_type_id
WHERE ev.entity_type = 'organization'
  AND t.slug IN ('dissolved', 'merged_with', 'succeeded_by')
  AND ev.archived_at IS NULL
  AND ev.event_year IS NOT NULL
GROUP BY ev.entity_id;

-- Succession chains (#469): the symmetric transitive closure of active
-- succeeded_by edges — every ordered pair of orgs sharing one chain (a
-- connected component of the undirected edge graph, so siblings that share a
-- successor pair up too). Consumed by duplicate detection: chain members are
-- one institution across source re-keys and must never present as merge
-- candidates. Visibility is deliberately not filtered — the chain is curation
-- state, not public event exposure.
CREATE OR REPLACE VIEW v_org_succession_pairs AS
WITH RECURSIVE edges AS (
    SELECT ev.entity_id AS a, ev.linked_entity_id AS b
    FROM entity_events ev
    JOIN entity_event_types t ON t.id = ev.event_type_id
    WHERE t.slug = 'succeeded_by'
      AND ev.entity_type = 'organization'
      AND ev.archived_at IS NULL
      AND ev.linked_entity_id IS NOT NULL
),
undirected AS (
    SELECT a, b FROM edges
    UNION
    SELECT b, a FROM edges
),
reach AS (
    SELECT a AS org_a, b AS org_b FROM undirected
    UNION
    SELECT r.org_a, u.b
    FROM reach r
    JOIN undirected u ON u.a = r.org_b
)
SELECT org_a, org_b
FROM reach
WHERE org_a <> org_b;

-- =============================================================================
-- Ingestion Audit Tables
-- =============================================================================

CREATE TABLE IF NOT EXISTS import_batches (
    id           TEXT        PRIMARY KEY,
    source_file  TEXT        NOT NULL,
    file_hash    TEXT        NOT NULL,
    imported_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    imported_by  TEXT,
    row_count    INTEGER     NOT NULL CHECK (row_count >= 0),
    loaded_count INTEGER     NOT NULL CHECK (loaded_count >= 0),
    error_count  INTEGER     NOT NULL CHECK (error_count >= 0),
    notes        TEXT
);

-- Idempotent: adds unique constraint on existing tables that predate this column.
DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'import_batches_file_hash_key'
          AND conrelid = 'import_batches'::regclass
    ) THEN
        ALTER TABLE import_batches ADD CONSTRAINT import_batches_file_hash_key
            UNIQUE (file_hash);
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS import_provenance (
    id              TEXT        PRIMARY KEY,
    batch_id        TEXT        NOT NULL REFERENCES import_batches(id),
    source_row      INTEGER     NOT NULL,
    entity_type     TEXT        NOT NULL CHECK (entity_type IN ('organization', 'person', 'role_assignment', 'jurisdiction')),
    entity_id       TEXT        NOT NULL,
    action          TEXT        NOT NULL CHECK (action IN ('created','matched','skipped','error')),
    error_detail    JSONB,
    raw_data        JSONB       NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_import_provenance_batch
    ON import_provenance(batch_id);

CREATE INDEX IF NOT EXISTS idx_import_provenance_entity
    ON import_provenance(entity_type, entity_id);

-- Append-only: never UPDATE, always INSERT to preserve history.
-- Latest assessment: ORDER BY assessed_at DESC LIMIT 1.
CREATE TABLE IF NOT EXISTS field_confidence (
    id                  TEXT        PRIMARY KEY,
    entity_type         TEXT        NOT NULL CHECK (entity_type IN ('organization', 'person', 'role_assignment', 'jurisdiction')),
    entity_id           TEXT        NOT NULL,
    field_name          TEXT        NOT NULL,
    value_hash          TEXT        NOT NULL,
    source_reliability  REAL        NOT NULL CHECK (source_reliability BETWEEN 0.0 AND 1.0),
    validation_status   TEXT        NOT NULL CHECK (validation_status IN (
                            'confirmed', 'unconfirmed', 'failed', 'not_attempted')),
    validation_detail   JSONB,
    assessed_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    assessed_by         TEXT
);

CREATE INDEX IF NOT EXISTS idx_field_confidence_entity
    ON field_confidence(entity_type, entity_id, field_name);

-- Migration: add normalizer enrichment columns to addresses
ALTER TABLE addresses ADD COLUMN IF NOT EXISTS latitude   DOUBLE PRECISION;
ALTER TABLE addresses ADD COLUMN IF NOT EXISTS longitude  DOUBLE PRECISION;
ALTER TABLE addresses ADD COLUMN IF NOT EXISTS components JSONB;

-- Migration: drop DEFAULT 'US' from addresses.country
-- Existing rows keep their 'US' value; application layer now always provides country explicitly.
ALTER TABLE addresses ALTER COLUMN country DROP DEFAULT;

-- Migration (#162): per-name provenance — which API key sourced a name row.
-- NULL for pre-observation-API rows; populated by observation writers going forward.
ALTER TABLE person_names
    ADD COLUMN IF NOT EXISTS source_key_id TEXT REFERENCES api_keys(id) ON DELETE SET NULL;
ALTER TABLE organization_names
    ADD COLUMN IF NOT EXISTS source_key_id TEXT REFERENCES api_keys(id) ON DELETE SET NULL;

-- Migration (#301): add the source_key_id -> api_keys FK on role_assignment_relationships
-- here rather than inline (the table is defined before api_keys, so a forward FK
-- reference fails in the batched apply). Idempotent: skip when the FK already exists.
DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'role_assignment_relationships_source_key_id_fkey'
          AND conrelid = 'role_assignment_relationships'::regclass
    ) THEN
        ALTER TABLE role_assignment_relationships
            ADD CONSTRAINT role_assignment_relationships_source_key_id_fkey
            FOREIGN KEY (source_key_id) REFERENCES api_keys(id) ON DELETE SET NULL;
    END IF;
END $$;

-- Migration (#162 CR): drop redundant api_key_scopes_key index — the PK on
-- (api_key_id, scope_id) already supports lookups by api_key_id alone.
DROP INDEX IF EXISTS idx_api_key_scopes_key;

-- Migration (#163): deleted_entities tombstone + updated_at indexes. Built for the
-- change feed (retired #502); the tombstones now back the detail GETs' 410 (#607).

CREATE TABLE IF NOT EXISTS deleted_entities (
    entity_type  TEXT        NOT NULL CHECK (entity_type IN ('person', 'organization', 'jurisdiction', 'role', 'role_assignment', 'role_assignment_relationship')),
    entity_id    TEXT        NOT NULL,
    deleted_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (entity_type, entity_id)
);

-- TTL cleanup (issue #204): bare-delete rows older than 90 days are pruned by
-- scripts/prune.py (daily power-map-prune.timer); merge rows never expire (#607).

CREATE INDEX IF NOT EXISTS idx_deleted_entities_deleted_at
    ON deleted_entities (deleted_at ASC);

CREATE INDEX IF NOT EXISTS idx_people_updated_at
    ON people (updated_at ASC);

CREATE INDEX IF NOT EXISTS idx_organizations_updated_at
    ON organizations (updated_at ASC);

-- =============================================================================
-- Migration (#168): extend entity_type CHECK constraints to include 'jurisdiction'
-- Pattern: check if constraint exists and lacks 'jurisdiction', then drop + re-add.
-- The CREATE TABLE IF NOT EXISTS definitions above already carry the new shape for
-- fresh databases; these blocks handle existing databases.
-- =============================================================================

DO $$ BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.check_constraints
        WHERE constraint_schema = 'public'
          AND constraint_name = 'entity_addresses_entity_type_check'
          AND check_clause NOT LIKE '%jurisdiction%'
    ) THEN
        ALTER TABLE entity_addresses DROP CONSTRAINT entity_addresses_entity_type_check;
        ALTER TABLE entity_addresses ADD CONSTRAINT entity_addresses_entity_type_check
            CHECK (entity_type IN ('organization', 'person', 'jurisdiction'));
    END IF;
END $$;

DO $$ BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.check_constraints
        WHERE constraint_schema = 'public'
          AND constraint_name = 'contact_methods_entity_type_check'
          AND check_clause NOT LIKE '%jurisdiction%'
    ) THEN
        ALTER TABLE contact_methods DROP CONSTRAINT contact_methods_entity_type_check;
        ALTER TABLE contact_methods ADD CONSTRAINT contact_methods_entity_type_check
            CHECK (entity_type IN ('organization', 'person', 'role_assignment', 'jurisdiction'));
    END IF;
END $$;

DO $$ BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.check_constraints
        WHERE constraint_schema = 'public'
          AND constraint_name = 'links_entity_type_check'
          AND check_clause NOT LIKE '%jurisdiction%'
    ) THEN
        ALTER TABLE links DROP CONSTRAINT links_entity_type_check;
        ALTER TABLE links ADD CONSTRAINT links_entity_type_check
            CHECK (entity_type IN ('organization', 'person', 'role', 'role_assignment', 'jurisdiction'));
    END IF;
END $$;

DO $$ BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.check_constraints
        WHERE constraint_schema = 'public'
          AND constraint_name = 'import_provenance_entity_type_check'
          AND check_clause NOT LIKE '%jurisdiction%'
    ) THEN
        ALTER TABLE import_provenance DROP CONSTRAINT import_provenance_entity_type_check;
        ALTER TABLE import_provenance ADD CONSTRAINT import_provenance_entity_type_check
            CHECK (entity_type IN ('organization', 'person', 'role_assignment', 'jurisdiction'));
    END IF;
END $$;

DO $$ BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.check_constraints
        WHERE constraint_schema = 'public'
          AND constraint_name = 'field_confidence_entity_type_check'
          AND check_clause NOT LIKE '%jurisdiction%'
    ) THEN
        ALTER TABLE field_confidence DROP CONSTRAINT field_confidence_entity_type_check;
        ALTER TABLE field_confidence ADD CONSTRAINT field_confidence_entity_type_check
            CHECK (entity_type IN ('organization', 'person', 'role_assignment', 'jurisdiction'));
    END IF;
END $$;

DO $$ BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.check_constraints
        WHERE constraint_schema = 'public'
          AND constraint_name = 'deleted_entities_entity_type_check'
          AND check_clause NOT LIKE '%jurisdiction%'
    ) THEN
        ALTER TABLE deleted_entities DROP CONSTRAINT deleted_entities_entity_type_check;
        ALTER TABLE deleted_entities ADD CONSTRAINT deleted_entities_entity_type_check
            CHECK (entity_type IN ('person', 'organization', 'jurisdiction'));
    END IF;
END $$;

-- =============================================================================
-- Migration (#277): extend deleted_entities entity_type CHECK to include
-- 'role' and 'role_assignment' so hard-deletes of those admin entities can
-- write a tombstone. Same DROP + re-add idiom as #168; keyed on absence of 'role'.
-- The CREATE TABLE IF NOT EXISTS above carries the full shape for fresh DBs.
-- =============================================================================

DO $$ BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.check_constraints
        WHERE constraint_schema = 'public'
          AND constraint_name = 'deleted_entities_entity_type_check'
          AND check_clause NOT LIKE '%role%'
    ) THEN
        ALTER TABLE deleted_entities DROP CONSTRAINT deleted_entities_entity_type_check;
        ALTER TABLE deleted_entities ADD CONSTRAINT deleted_entities_entity_type_check
            CHECK (entity_type IN
                ('person', 'organization', 'jurisdiction', 'role', 'role_assignment'));
    END IF;
END $$;

-- =============================================================================
-- Migration (#301): extend the deleted_entities entity_type CHECK to include
-- 'role_assignment_relationship' on existing DBs (fresh DBs get the full shape
-- from the CREATE TABLE definition above). Keyed on absence of '_relationship'
-- in the existing clause. The other two surfaces it once covered retired: the
-- subscription allowlist in #502, the outbox in #651.
-- =============================================================================

DO $$ BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.check_constraints
        WHERE constraint_schema = 'public'
          AND constraint_name = 'deleted_entities_entity_type_check'
          AND check_clause NOT LIKE '%role_assignment_relationship%'
    ) THEN
        ALTER TABLE deleted_entities DROP CONSTRAINT deleted_entities_entity_type_check;
        ALTER TABLE deleted_entities ADD CONSTRAINT deleted_entities_entity_type_check
            CHECK (entity_type IN
                ('person', 'organization', 'jurisdiction', 'role',
                 'role_assignment', 'role_assignment_relationship'));
    END IF;
END $$;

-- =============================================================================
-- Migration (#312): reconcile inline CHECKs missing in prod (CREATE TABLE IF
-- NOT EXISTS no-op). A prod-vs-test pg_constraint sweep found five constraints
-- that never reached prod: the entity_type checks on field_confidence /
-- import_provenance (their only reconciliation was the #168 replace-if-stale
-- IF EXISTS(... NOT LIKE ...) guard, which no-ops when the constraint is
-- *entirely absent* — contrast #176's unconditional DROP-IF-EXISTS+ADD) and
-- the three import_batches count checks (no reconciliation at all). The
-- CREATE TABLE IF NOT EXISTS definitions above carry these for fresh DBs.
--
-- ADD-when-absent (not replace-if-stale) per the entity_events precedent
-- (#307 CR). Per-constraint sub-blocks: a violating row for one constraint
-- must not abort another's reconciliation, and each WARNING names its
-- constraint so apply_schema degrades (never hard-aborts a deploy) if a row
-- ever violates. Zero violating prod rows verified before adding (#312).
--
-- NOTE: the entity_type IN-list below is a *third* copy of the same value set —
-- keep it in sync with the inline CREATE TABLE definitions (field_confidence /
-- import_provenance above) and the #168 replace-if-stale re-add blocks. A future
-- vocab extension must touch all three (as #168/#277 did) or drift silently
-- returns. (This ADD-when-absent block does not upgrade a stale constraint —
-- it no-ops once present — so #168 remains responsible for value-set upgrades.)
-- =============================================================================
DO $$ BEGIN
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid = 'field_confidence'::regclass
              AND conname = 'field_confidence_entity_type_check'
        ) THEN
            ALTER TABLE field_confidence
                ADD CONSTRAINT field_confidence_entity_type_check
                CHECK (entity_type IN ('organization', 'person', 'role_assignment', 'jurisdiction'));
        END IF;
    EXCEPTION WHEN check_violation THEN
        RAISE WARNING
            'field_confidence_entity_type_check not added: rows with an '
            'unknown entity_type exist. Fix them, then re-apply schema.';
    END;
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid = 'import_provenance'::regclass
              AND conname = 'import_provenance_entity_type_check'
        ) THEN
            ALTER TABLE import_provenance
                ADD CONSTRAINT import_provenance_entity_type_check
                CHECK (entity_type IN ('organization', 'person', 'role_assignment', 'jurisdiction'));
        END IF;
    EXCEPTION WHEN check_violation THEN
        RAISE WARNING
            'import_provenance_entity_type_check not added: rows with an '
            'unknown entity_type exist. Fix them, then re-apply schema.';
    END;
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid = 'import_batches'::regclass
              AND conname = 'import_batches_row_count_check'
        ) THEN
            ALTER TABLE import_batches
                ADD CONSTRAINT import_batches_row_count_check CHECK (row_count >= 0);
        END IF;
    EXCEPTION WHEN check_violation THEN
        RAISE WARNING
            'import_batches_row_count_check not added: rows with negative '
            'row_count exist. Fix them, then re-apply schema.';
    END;
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid = 'import_batches'::regclass
              AND conname = 'import_batches_loaded_count_check'
        ) THEN
            ALTER TABLE import_batches
                ADD CONSTRAINT import_batches_loaded_count_check CHECK (loaded_count >= 0);
        END IF;
    EXCEPTION WHEN check_violation THEN
        RAISE WARNING
            'import_batches_loaded_count_check not added: rows with negative '
            'loaded_count exist. Fix them, then re-apply schema.';
    END;
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid = 'import_batches'::regclass
              AND conname = 'import_batches_error_count_check'
        ) THEN
            ALTER TABLE import_batches
                ADD CONSTRAINT import_batches_error_count_check CHECK (error_count >= 0);
        END IF;
    EXCEPTION WHEN check_violation THEN
        RAISE WARNING
            'import_batches_error_count_check not added: rows with negative '
            'error_count exist. Fix them, then re-apply schema.';
    END;
END $$;

-- Migration (#170): add precision tier to addresses for event-place and historical records.
ALTER TABLE addresses
    ADD COLUMN IF NOT EXISTS precision TEXT
        CHECK (precision IN ('country', 'region', 'city', 'postal', 'street'));

-- Migration (#176): roles as first-class public-API entities.
-- contact_methods: add 'role' so roles can carry email/phone.
-- Use DROP CONSTRAINT IF EXISTS + ADD (idempotent; only adds values, never removes).
ALTER TABLE contact_methods DROP CONSTRAINT IF EXISTS contact_methods_entity_type_check;
ALTER TABLE contact_methods ADD CONSTRAINT contact_methods_entity_type_check
    CHECK (entity_type IN ('organization', 'person', 'role', 'role_assignment', 'jurisdiction'));

-- entity_addresses: restore 'role_assignment' (dropped by prior migration); keep 'role'.
ALTER TABLE entity_addresses DROP CONSTRAINT IF EXISTS entity_addresses_entity_type_check;
ALTER TABLE entity_addresses ADD CONSTRAINT entity_addresses_entity_type_check
    CHECK (entity_type IN ('organization', 'person', 'role', 'role_assignment', 'jurisdiction'));

-- =============================================================================
-- Migration (#188): voice embeddings — pgvector, embedding model registry,
--                   pyannote-community-1-embed table, new API scopes.
-- =============================================================================

-- Requires the postgresql-*-pgvector OS package and superuser to create the
-- first time; idempotent on subsequent apply_schema runs.
CREATE EXTENSION IF NOT EXISTS vector;

-- ---------------------------------------------------------------------------
-- Embedding model registry
-- ---------------------------------------------------------------------------

DO $$ BEGIN
    CREATE TYPE vector_metric AS ENUM ('cosine', 'l2', 'inner_product');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

CREATE TABLE IF NOT EXISTS embedding_model_registry (
    model_id                  TEXT        PRIMARY KEY,
    table_name                VARCHAR(63) NOT NULL UNIQUE,
    dimension                 INT         NOT NULL,
    metric                    vector_metric NOT NULL,
    accepts_writes            BOOLEAN     NOT NULL DEFAULT true,
    is_queryable              BOOLEAN     NOT NULL DEFAULT true,
    is_default_for_enrollment BOOLEAN     NOT NULL DEFAULT false,
    created_at                TIMESTAMPTZ NOT NULL DEFAULT now(),
    deprecated_at             TIMESTAMPTZ
);

CREATE UNIQUE INDEX IF NOT EXISTS embedding_model_registry_default_enrollment_idx
    ON embedding_model_registry (is_default_for_enrollment)
    WHERE is_default_for_enrollment = true;

INSERT INTO embedding_model_registry
    (model_id, table_name, dimension, metric, is_default_for_enrollment)
VALUES
    ('pyannote-community-1-embed',
     'person_embeddings_pyannote_community_1_embed',
     192,  -- corrected to 256 by migration #197
     'cosine',
     true)
ON CONFLICT (model_id) DO NOTHING;

-- ---------------------------------------------------------------------------
-- pyannote-community-1-embed embeddings table
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS person_embeddings_pyannote_community_1_embed (
    id                   CHAR(26)    PRIMARY KEY,
    person_id            CHAR(26)    NOT NULL REFERENCES people(id) ON DELETE CASCADE,

    embedding            vector(192) NOT NULL,  -- corrected to vector(256) by migration #197
    embedding_dim        INT         NOT NULL CHECK (embedding_dim = 192),  -- check corrected to 256 by migration #197

    activity_ms          INT         NOT NULL CHECK (activity_ms >= 0),
    audio_sample_rate_hz INT         NOT NULL CHECK (audio_sample_rate_hz > 0),
    source_service       TEXT        NOT NULL,
    source_job_id        TEXT        NOT NULL,
    source_segment       INT         NOT NULL,
    source_ref           TEXT,       -- #972; NULL = the whole segment's appearance (pre-#972 shape)
    recorded_at          TIMESTAMPTZ NOT NULL,

    created_by_key_id    CHAR(26)    REFERENCES api_keys(id) ON DELETE SET NULL,  -- #543; NULL = writing key since deleted
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    archived_at          TIMESTAMPTZ,
    meta                 JSONB       NOT NULL DEFAULT '{}'::jsonb,

    -- A new model's table is hand-written here too (the registry holds names
    -- only): copy this key, the source_ref CHECK and the #972 block below.
    CONSTRAINT person_embeddings_pyannote_community_1_embed_source_unique
        UNIQUE NULLS NOT DISTINCT
        (source_service, source_job_id, source_segment, person_id, source_ref),
    CONSTRAINT pep_community1_embed_source_ref_check
        CHECK (source_ref ~ '^[A-Za-z0-9][A-Za-z0-9:_.-]{0,63}$')
);

DO $$ BEGIN
    ALTER TABLE person_embeddings_pyannote_community_1_embed
        ADD CONSTRAINT person_embeddings_pyannote_community_1_embed_sample_rate_check
        CHECK (audio_sample_rate_hz > 0);
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

-- Migration (#543): created_by_key_id shipped NOT NULL with a plain REFERENCES
-- api_keys(id) — NO ACTION, the only FK into api_keys without an ON DELETE
-- action — so a key that had ever written an embedding could not be deleted
-- (the admin delete 500'd on the FK violation). Now nullable + ON DELETE SET
-- NULL, the #311 provenance convention every source_key_id FK follows: the
-- embedding survives its key, unattributed. CREATE TABLE IF NOT EXISTS no-ops
-- on the existing table, so both halves are reconciled here (#315
-- modifier-drift shape), keyed on attnotnull / confdeltype so a correct table
-- is untouched. The FK is found by column, not name (the auto-name truncates).
DO $$
DECLARE
    fk_name TEXT;
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_attribute
        WHERE attrelid = 'person_embeddings_pyannote_community_1_embed'::regclass
          AND attname  = 'created_by_key_id'
          AND attnotnull
    ) THEN
        ALTER TABLE person_embeddings_pyannote_community_1_embed
            ALTER COLUMN created_by_key_id DROP NOT NULL;
    END IF;

    SELECT c.conname INTO fk_name
    FROM pg_constraint c
    JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey)
    WHERE c.conrelid = 'person_embeddings_pyannote_community_1_embed'::regclass
      AND c.contype  = 'f'
      AND c.confrelid = 'api_keys'::regclass
      AND a.attname  = 'created_by_key_id'
      AND c.confdeltype <> 'n'  -- 'n' = SET NULL; anything else is drift
    LIMIT 1;

    IF fk_name IS NOT NULL THEN
        EXECUTE format(
            'ALTER TABLE person_embeddings_pyannote_community_1_embed DROP CONSTRAINT %I',
            fk_name);
        ALTER TABLE person_embeddings_pyannote_community_1_embed
            ADD CONSTRAINT person_embeddings_pyannote_community_1_e_created_by_key_id_fkey
            FOREIGN KEY (created_by_key_id) REFERENCES api_keys(id) ON DELETE SET NULL;
    END IF;
END $$;

-- Migration (#972, observo#984): an optional provenance sub-key. One 60 s
-- segment can hold several embeddings of one person — a diarized atom and
-- operator-moved spans, or two atoms of one split voice — and the 4-column key
-- held one vector for good. source_ref joins the key; NULLS NOT DISTINCT keeps a
-- missing ref one slot, so every pre-#972 row and ref-less writer behaves as
-- before (idempotent per full key, archived 409 per full key). The swap cannot
-- fail on existing rows: all have a NULL ref, and the old key was stricter.
-- CREATE TABLE IF NOT EXISTS no-ops on the existing table, so all three halves
-- are reconciled here; the key is matched by its definition, so a correct table
-- keeps its constraint (and its unique index) untouched. No set_updated_at()
-- trigger on this table (no updated_at column).
ALTER TABLE person_embeddings_pyannote_community_1_embed
    ADD COLUMN IF NOT EXISTS source_ref TEXT;

DO $$ BEGIN
    ALTER TABLE person_embeddings_pyannote_community_1_embed
        ADD CONSTRAINT pep_community1_embed_source_ref_check
        CHECK (source_ref ~ '^[A-Za-z0-9][A-Za-z0-9:_.-]{0,63}$');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'person_embeddings_pyannote_community_1_embed'::regclass
          AND conname  = 'person_embeddings_pyannote_community_1_embed_source_unique'
          AND pg_get_constraintdef(oid) =
              'UNIQUE NULLS NOT DISTINCT (source_service, source_job_id, source_segment, person_id, source_ref)'
    ) THEN
        ALTER TABLE person_embeddings_pyannote_community_1_embed
            DROP CONSTRAINT IF EXISTS person_embeddings_pyannote_community_1_embed_source_unique;
        ALTER TABLE person_embeddings_pyannote_community_1_embed
            ADD CONSTRAINT person_embeddings_pyannote_community_1_embed_source_unique
            UNIQUE NULLS NOT DISTINCT
            (source_service, source_job_id, source_segment, person_id, source_ref);
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS person_embeddings_pyannote_community_1_embed_person_id_idx
    ON person_embeddings_pyannote_community_1_embed (person_id)
    WHERE archived_at IS NULL;

CREATE INDEX IF NOT EXISTS person_embeddings_pyannote_community_1_embed_source_job_id_idx
    ON person_embeddings_pyannote_community_1_embed (source_job_id);

CREATE INDEX IF NOT EXISTS person_embeddings_pyannote_community_1_embed_hnsw
    ON person_embeddings_pyannote_community_1_embed
    USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64)
    WHERE archived_at IS NULL;

-- ---------------------------------------------------------------------------
-- New API scopes
-- ---------------------------------------------------------------------------

-- Descriptions superseded by migration #299 below (list + verify endpoints added).
INSERT INTO api_key_scope_types (id, display_name, description) VALUES
    ('voice_embeddings:write',
     'Voice Embeddings: Write',
     'Write voice embedding observations via POST /api/v1/people/{id}/embeddings'),
    ('voice_embeddings:read',
     'Voice Embeddings: Read',
     'Query persons by voice embedding similarity via POST /api/v1/people/identify')
ON CONFLICT (id) DO NOTHING;

-- =============================================================================
-- Migration (#194): organization_jurisdiction_affiliation_types seed
-- =============================================================================

DROP TABLE IF EXISTS pg_temp._seed_organization_jurisdiction_affiliation_types;
CREATE TEMP TABLE _seed_organization_jurisdiction_affiliation_types (LIKE organization_jurisdiction_affiliation_types INCLUDING ALL);

INSERT INTO _seed_organization_jurisdiction_affiliation_types (id, slug, display_name) VALUES
    ('01KW0000000000000000000001', 'governing',  'is governed by'),
    ('01KW0000000000000000000002', 'registered', 'is registered in');

SELECT reconcile_seeded_slugs('organization_jurisdiction_affiliation_types', '_seed_organization_jurisdiction_affiliation_types');

INSERT INTO organization_jurisdiction_affiliation_types (id, slug, display_name)
SELECT id, slug, display_name
FROM _seed_organization_jurisdiction_affiliation_types
ON CONFLICT (id) DO UPDATE SET
    slug         = EXCLUDED.slug,
    display_name = EXCLUDED.display_name;

DROP TABLE _seed_organization_jurisdiction_affiliation_types;

-- =============================================================================
-- Migration (#197): pyannote-community-1-embed dimensionality fix 192 → 256
--
-- The upstream pyannote/speaker-diarization-community-1 pipeline (whisperx
-- 3.8.5) emits 256-D embeddings; the registry was seeded at 192-D, rejecting
-- every write since #188 shipped.  Zero 192-D rows exist in the live table.
-- =============================================================================

-- Drop HNSW index first — pgvector requires this before ALTER COLUMN TYPE
DROP INDEX IF EXISTS person_embeddings_pyannote_community_1_embed_hnsw;

-- Drop the 192-D check constraint (auto-name truncated to 63 chars by PG)
DO $$ BEGIN
    ALTER TABLE person_embeddings_pyannote_community_1_embed
        DROP CONSTRAINT person_embeddings_pyannote_community_1_embe_embedding_dim_check;
EXCEPTION WHEN undefined_object THEN NULL;
END $$;

-- Change vector column type (safe: no rows exist)
ALTER TABLE person_embeddings_pyannote_community_1_embed
    ALTER COLUMN embedding TYPE vector(256);

-- New check constraint with a controlled short name
DO $$ BEGIN
    ALTER TABLE person_embeddings_pyannote_community_1_embed
        ADD CONSTRAINT pep_community1_embed_dim_check CHECK (embedding_dim = 256);
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

-- Bump registry row (INSERT … ON CONFLICT DO NOTHING already ran; use UPDATE)
UPDATE embedding_model_registry
    SET dimension = 256
    WHERE model_id = 'pyannote-community-1-embed';

-- =============================================================================
-- Retired (#651): the change outbox (#203)
--
-- An append-only log written by row triggers on the six entity tables and on
-- deleted_entities, read only by GET /changes and the daily prune. /changes
-- retired in #502, which left the table write-only: every entity write paid a
-- trigger for rows no one read. Dropped with no export (decided on #651).
--
-- What stays: the touch-parent triggers (#327) that used to cascade into it.
-- They bump the parent's updated_at, which every detail ETag keys on (#392).
-- Merge and delete tombstones live in deleted_entities, not here.
--
-- Idempotent and one-transaction safe: apply_schema runs this file's
-- non-index statements in a single transaction, so the triggers, their
-- functions and the table go in one commit. Triggers go first because a
-- function with dependent triggers cannot be dropped without CASCADE; the
-- table goes last (plpgsql bodies hold no catalog dependency on it). A fresh
-- DB never creates any of it, so every statement no-ops there.
-- =============================================================================

-- >>> #651 outbox retirement
DROP TRIGGER IF EXISTS trg_entity_changes_people ON people;
DROP TRIGGER IF EXISTS trg_entity_changes_organizations ON organizations;
DROP TRIGGER IF EXISTS trg_entity_changes_jurisdictions ON jurisdictions;
DROP TRIGGER IF EXISTS trg_entity_changes_roles ON roles;
DROP TRIGGER IF EXISTS trg_entity_changes_role_assignments ON role_assignments;
DROP TRIGGER IF EXISTS trg_entity_changes_role_assignment_relationships
    ON role_assignment_relationships;
DROP TRIGGER IF EXISTS trg_entity_changes_deleted ON deleted_entities;
DROP FUNCTION IF EXISTS fn_record_entity_change();
DROP FUNCTION IF EXISTS fn_record_deleted_entity_change();
DROP TABLE IF EXISTS entity_changes;
-- <<< #651 outbox retirement

-- =============================================================================
-- RA→RA edge maintenance (#301): endpoint touch + window cascade
-- =============================================================================

-- Touch both endpoint assignments so a relationship edit also changes each
-- assignment's updated_at, hence its detail ETag (mirrors touch_parent_jurisdiction
-- for jurisdiction edges, #275). The cascade trigger below is WHEN-gated on start/end/archived_at, so these
-- updated_at-only bumps do NOT re-enter the cascade (no trigger recursion).
CREATE OR REPLACE FUNCTION touch_assignments_on_relationship_change()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    UPDATE role_assignments SET updated_at = NOW()
    WHERE id IN (COALESCE(NEW.from_assignment_id, OLD.from_assignment_id),
                 COALESCE(NEW.to_assignment_id, OLD.to_assignment_id));
    RETURN NULL;
END;
$$;

CREATE OR REPLACE TRIGGER trg_touch_assignments_on_relationship_change
    AFTER INSERT OR UPDATE OR DELETE ON role_assignment_relationships
    FOR EACH ROW EXECUTE FUNCTION touch_assignments_on_relationship_change();

-- Cascade (#301): when an endpoint assignment's window shrinks or it is archived,
-- keep dependent active edges logically valid — no orphaned/out-of-window records.
--   endpoint archived     → archive dependent active edges
--   window shrinks         → clamp edge valid_from up to / valid_until down to the
--                            intersection of both endpoint windows
--   clamp inverts window   → archive the edge
-- Every mutation is an UPDATE on the edge, so it advances the edge's updated_at
-- (observable auto-clamp, not silent). GREATEST/LEAST ignore NULLs (open bounds).
CREATE OR REPLACE FUNCTION cascade_assignment_relationships()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE
    r      RECORD;
    v_from DATE;
    v_until DATE;
BEGIN
    IF NEW.archived_at IS NOT NULL AND OLD.archived_at IS NULL THEN
        UPDATE role_assignment_relationships
           SET archived_at = NOW()
         WHERE archived_at IS NULL
           AND (from_assignment_id = NEW.id OR to_assignment_id = NEW.id);
        RETURN NULL;
    END IF;

    FOR r IN
        SELECT rr.id, rr.valid_from, rr.valid_until,
               GREATEST(f.start_date, t.start_date) AS lo,
               LEAST(f.end_date, t.end_date)        AS hi
          FROM role_assignment_relationships rr
          JOIN role_assignments f ON f.id = rr.from_assignment_id
          JOIN role_assignments t ON t.id = rr.to_assignment_id
         WHERE rr.archived_at IS NULL
           AND (rr.from_assignment_id = NEW.id OR rr.to_assignment_id = NEW.id)
    LOOP
        v_from := r.valid_from;
        v_until := r.valid_until;
        -- valid_from: clamp a DEFINED start up to the endpoint start; never
        -- materialize a NULL (unknown) start — that would invent one (#307).
        IF r.lo IS NOT NULL AND v_from IS NOT NULL AND v_from < r.lo THEN
            v_from := r.lo;
        END IF;
        -- valid_until: clamp a defined end down, AND close a NULL (ongoing) edge
        -- at a defined endpoint end — the relationship dies when the employment does.
        IF r.hi IS NOT NULL AND (v_until IS NULL OR v_until > r.hi) THEN
            v_until := r.hi;
        END IF;
        IF v_from IS NOT NULL AND v_until IS NOT NULL AND v_from > v_until THEN
            UPDATE role_assignment_relationships
               SET archived_at = NOW()
             WHERE id = r.id AND archived_at IS NULL;
        ELSIF v_from IS DISTINCT FROM r.valid_from OR v_until IS DISTINCT FROM r.valid_until THEN
            UPDATE role_assignment_relationships
               SET valid_from = v_from, valid_until = v_until
             WHERE id = r.id AND archived_at IS NULL;
        END IF;
    END LOOP;
    RETURN NULL;
END;
$$;

CREATE OR REPLACE TRIGGER trg_cascade_assignment_relationships
    AFTER UPDATE ON role_assignments
    FOR EACH ROW
    WHEN (OLD.start_date  IS DISTINCT FROM NEW.start_date
       OR OLD.end_date    IS DISTINCT FROM NEW.end_date
       OR OLD.archived_at IS DISTINCT FROM NEW.archived_at)
    EXECUTE FUNCTION cascade_assignment_relationships();

-- ---------------------------------------------------------------------------
-- Retired (#502): the subscription allowlist and its subscriptions:write scope
-- fed only /changes, removed with the feed after the #490 cutover. Idempotent:
-- a fresh DB never creates either; an existing one loses both on the next
-- apply. A key's grant goes before its scope type (api_key_scopes RESTRICTs).
-- ---------------------------------------------------------------------------

DROP TABLE IF EXISTS api_key_entity_subscriptions;
DELETE FROM api_key_scopes WHERE scope_id = 'subscriptions:write';
DELETE FROM api_key_scope_types WHERE id = 'subscriptions:write';

-- Recreate HNSW index for 256-D cosine
CREATE INDEX IF NOT EXISTS person_embeddings_pyannote_community_1_embed_hnsw
    ON person_embeddings_pyannote_community_1_embed
    USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64)
    WHERE archived_at IS NULL;

-- =============================================================================
-- Migration (#201): FTS search infrastructure
-- Adds pm_simple / pm_unaccent_simple TS configs, search_tsv columns on
-- organizations, people, roles, and jurisdictions, maintaining GIN indexes,
-- and trigram GIN indexes on name columns for admin typeaheads.
-- =============================================================================

CREATE EXTENSION IF NOT EXISTS unaccent;

-- ---------------------------------------------------------------------------
-- Text search configurations
-- ---------------------------------------------------------------------------

DO $$ BEGIN
    CREATE TEXT SEARCH CONFIGURATION pm_simple (COPY = simple);
EXCEPTION WHEN unique_violation OR duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    CREATE TEXT SEARCH DICTIONARY pm_unaccent (
        TEMPLATE = unaccent,
        RULES    = 'unaccent'
    );
EXCEPTION WHEN unique_violation OR duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    CREATE TEXT SEARCH CONFIGURATION pm_unaccent_simple (COPY = simple);
EXCEPTION WHEN unique_violation OR duplicate_object THEN NULL;
END $$;

-- Wire unaccent into pm_unaccent_simple for word tokens.
-- Idempotent: ALTER MAPPING replaces any existing mapping for these token types.
ALTER TEXT SEARCH CONFIGURATION pm_unaccent_simple
    ALTER MAPPING FOR hword, hword_part, word
    WITH pm_unaccent, simple;

-- ---------------------------------------------------------------------------
-- pm_prefix_tsquery: last-token prefix tsquery for typeahead-style search (#316)
-- ---------------------------------------------------------------------------
-- plainto_tsquery lexemizes every word into a COMPLETE lexeme, so "Ollie Gar"
-- -> 'ollie' & 'gar' never matches "Ollie Garrett" ('garrett'). This helper
-- reuses plainto for all normalization (unaccent, punctuation split, stopwords),
-- then appends ':*' to the whole ::text string so the last lexeme becomes a
-- prefix. The trick rests on one invariant: plainto's ::text is ALWAYS a chain
-- of single-quoted lexemes joined by '&' (verified — even a hyphenated token
-- yields '&'-joined parts: "Anne-Marie" -> 'anne-marie' & 'anne' & 'marie'), so
-- it always ends on a closing quote. Appending ':*' therefore lands on the last
-- lexeme no matter what the tokens contain (an apostrophe just splits: O'Brien
-- -> 'o' & 'brien') — no fragile mid-string regex.
-- The re-parse via to_tsquery is where the one limitation comes from: to_tsquery
-- re-expands a hyphenated compound lexeme into a '<->' phrase group requiring the
-- compound as a whole ('anne-marie' <-> 'anne' <-> 'marie'), so a PARTIAL
-- hyphenated final token does NOT prefix-match — a known #316 limitation
-- documented in docs/PUBLIC_API.md. Empty/stopword input -> empty tsquery
-- (matches nothing). Since pm configs use the `simple` dictionary (no stemming)
-- each surface token maps 1:1 to its lexeme, making the prefix reliable;
-- to_tsquery re-lexemizes the already-normalized lexemes idempotently.
CREATE OR REPLACE FUNCTION pm_prefix_tsquery(cfg regconfig, q text)
RETURNS tsquery LANGUAGE sql IMMUTABLE STRICT AS $$
    SELECT CASE
        WHEN t = '' THEN ''::tsquery
        ELSE to_tsquery(cfg, t || ':*')
    END
    FROM (SELECT plainto_tsquery(cfg, q)::text AS t) s
$$;

-- ---------------------------------------------------------------------------
-- organizations.search_tsv
-- ---------------------------------------------------------------------------

DO $$ BEGIN
    ALTER TABLE organizations ADD COLUMN search_tsv tsvector;
EXCEPTION WHEN duplicate_column THEN NULL;
END $$;

CREATE INDEX IF NOT EXISTS idx_organizations_search_tsv
    ON organizations USING GIN (search_tsv);

-- Shared refresh function for child-table triggers (organization_names,
-- organization_acronyms). Uses NEW.organization_id / OLD.organization_id.
CREATE OR REPLACE FUNCTION fn_refresh_org_search_tsv_from_child()
RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE v_id TEXT;
BEGIN
    v_id := COALESCE(NEW.organization_id, OLD.organization_id);
    UPDATE organizations SET search_tsv = (
        -- Two independent LEFT JOINs produce a names × acronyms Cartesian product;
        -- DISTINCT inside each string_agg deduplicates before building the tsvector.
        SELECT
            setweight(to_tsvector('pm_simple', COALESCE(string_agg(DISTINCT n.name,    ' '), '')), 'A') ||
            setweight(to_tsvector('pm_simple', COALESCE(string_agg(DISTINCT a.acronym, ' '), '')), 'B') ||
            setweight(to_tsvector('pm_simple', COALESCE(o.notes, '')),                             'C')
        FROM organizations o
        LEFT JOIN organization_names    n ON n.organization_id = o.id
        LEFT JOIN organization_acronyms a ON a.organization_id = o.id
        WHERE o.id = v_id
        GROUP BY o.id, o.notes
    ) WHERE id = v_id;
    RETURN NULL;
END;
$$;

-- Refresh triggered by notes change on the org row itself. Uses NEW.id.
CREATE OR REPLACE FUNCTION fn_refresh_org_search_tsv_from_org()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    UPDATE organizations SET search_tsv = (
        SELECT
            setweight(to_tsvector('pm_simple', COALESCE(string_agg(DISTINCT n.name,    ' '), '')), 'A') ||
            setweight(to_tsvector('pm_simple', COALESCE(string_agg(DISTINCT a.acronym, ' '), '')), 'B') ||
            setweight(to_tsvector('pm_simple', COALESCE(NEW.notes, '')),                           'C')
        FROM organizations o
        LEFT JOIN organization_names    n ON n.organization_id = o.id
        LEFT JOIN organization_acronyms a ON a.organization_id = o.id
        WHERE o.id = NEW.id
        GROUP BY o.id
    ) WHERE id = NEW.id;
    RETURN NULL;
END;
$$;

DO $$ BEGIN
    CREATE TRIGGER trg_org_names_search_tsv
        AFTER INSERT OR UPDATE OR DELETE ON organization_names
        FOR EACH ROW EXECUTE FUNCTION fn_refresh_org_search_tsv_from_child();
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    CREATE TRIGGER trg_org_acronyms_search_tsv
        AFTER INSERT OR UPDATE OR DELETE ON organization_acronyms
        FOR EACH ROW EXECUTE FUNCTION fn_refresh_org_search_tsv_from_child();
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    CREATE TRIGGER trg_org_notes_search_tsv
        AFTER UPDATE OF notes ON organizations
        FOR EACH ROW EXECUTE FUNCTION fn_refresh_org_search_tsv_from_org();
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

-- Backfill existing org rows.
UPDATE organizations o SET search_tsv = (
    SELECT
        setweight(to_tsvector('pm_simple', COALESCE(string_agg(DISTINCT n.name,    ' '), '')), 'A') ||
        setweight(to_tsvector('pm_simple', COALESCE(string_agg(DISTINCT a.acronym, ' '), '')), 'B') ||
        setweight(to_tsvector('pm_simple', COALESCE(o2.notes, '')),                            'C')
    FROM organizations o2
    LEFT JOIN organization_names    n ON n.organization_id = o2.id
    LEFT JOIN organization_acronyms a ON a.organization_id = o2.id
    WHERE o2.id = o.id
    GROUP BY o2.id, o2.notes
)
WHERE search_tsv IS NULL;

-- ---------------------------------------------------------------------------
-- people.search_tsv
-- ---------------------------------------------------------------------------

DO $$ BEGIN
    ALTER TABLE people ADD COLUMN search_tsv tsvector;
EXCEPTION WHEN duplicate_column THEN NULL;
END $$;

CREATE INDEX IF NOT EXISTS idx_people_search_tsv
    ON people USING GIN (search_tsv);

CREATE OR REPLACE FUNCTION fn_refresh_person_search_tsv_from_child()
RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE v_id TEXT;
BEGIN
    v_id := COALESCE(NEW.person_id, OLD.person_id);
    UPDATE people SET search_tsv = (
        SELECT
            setweight(to_tsvector('pm_unaccent_simple', COALESCE(string_agg(pn.name, ' '), '')), 'A') ||
            setweight(to_tsvector('pm_unaccent_simple', COALESCE(p.notes, '')),                  'C')
        FROM people p
        LEFT JOIN person_names pn ON pn.person_id = p.id AND pn.visibility = 'public'
        WHERE p.id = v_id
        GROUP BY p.id, p.notes
    ) WHERE id = v_id;
    RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION fn_refresh_person_search_tsv_from_person()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    UPDATE people SET search_tsv = (
        SELECT
            setweight(to_tsvector('pm_unaccent_simple', COALESCE(string_agg(pn.name, ' '), '')), 'A') ||
            setweight(to_tsvector('pm_unaccent_simple', COALESCE(NEW.notes, '')),                'C')
        FROM people p
        LEFT JOIN person_names pn ON pn.person_id = p.id AND pn.visibility = 'public'
        WHERE p.id = NEW.id
        GROUP BY p.id
    ) WHERE id = NEW.id;
    RETURN NULL;
END;
$$;

DO $$ BEGIN
    CREATE TRIGGER trg_person_names_search_tsv
        AFTER INSERT OR UPDATE OR DELETE ON person_names
        FOR EACH ROW EXECUTE FUNCTION fn_refresh_person_search_tsv_from_child();
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    CREATE TRIGGER trg_person_notes_search_tsv
        AFTER UPDATE OF notes ON people
        FOR EACH ROW EXECUTE FUNCTION fn_refresh_person_search_tsv_from_person();
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

-- Backfill existing person rows.
UPDATE people p SET search_tsv = (
    SELECT
        setweight(to_tsvector('pm_unaccent_simple', COALESCE(string_agg(pn.name, ' '), '')), 'A') ||
        setweight(to_tsvector('pm_unaccent_simple', COALESCE(p2.notes, '')),                 'C')
    FROM people p2
    LEFT JOIN person_names pn ON pn.person_id = p2.id AND pn.visibility = 'public'
    WHERE p2.id = p.id
    GROUP BY p2.id, p2.notes
)
WHERE search_tsv IS NULL;

-- ---------------------------------------------------------------------------
-- roles.search_tsv  (Pattern A — single-table BEFORE trigger)
-- ---------------------------------------------------------------------------

DO $$ BEGIN
    ALTER TABLE roles ADD COLUMN search_tsv tsvector;
EXCEPTION WHEN duplicate_column THEN NULL;
END $$;

CREATE INDEX IF NOT EXISTS idx_roles_search_tsv
    ON roles USING GIN (search_tsv);

CREATE OR REPLACE FUNCTION fn_roles_search_tsv()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.search_tsv :=
        setweight(to_tsvector('pm_simple', COALESCE(NEW.title, '')), 'A') ||
        setweight(to_tsvector('pm_simple', COALESCE(NEW.notes, '')), 'B');
    RETURN NEW;
END;
$$;

DO $$ BEGIN
    CREATE TRIGGER trg_roles_search_tsv
        BEFORE INSERT OR UPDATE OF title, notes ON roles
        FOR EACH ROW EXECUTE FUNCTION fn_roles_search_tsv();
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

-- Backfill existing role rows.
UPDATE roles SET search_tsv =
    setweight(to_tsvector('pm_simple', COALESCE(title, '')), 'A') ||
    setweight(to_tsvector('pm_simple', COALESCE(notes, '')), 'B')
WHERE search_tsv IS NULL;

-- ---------------------------------------------------------------------------
-- jurisdictions.search_tsv  (Pattern A — single-table BEFORE trigger)
-- ---------------------------------------------------------------------------

DO $$ BEGIN
    ALTER TABLE jurisdictions ADD COLUMN search_tsv tsvector;
EXCEPTION WHEN duplicate_column THEN NULL;
END $$;

CREATE INDEX IF NOT EXISTS idx_jurisdictions_search_tsv
    ON jurisdictions USING GIN (search_tsv);

CREATE OR REPLACE FUNCTION fn_jurisdictions_search_tsv()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.search_tsv :=
        setweight(to_tsvector('pm_simple', COALESCE(NEW.name,  '')), 'A') ||
        setweight(to_tsvector('pm_simple', COALESCE(NEW.slug,  '')), 'B') ||
        setweight(to_tsvector('pm_simple', COALESCE(NEW.notes, '')), 'C');
    RETURN NEW;
END;
$$;

DO $$ BEGIN
    CREATE TRIGGER trg_jurisdictions_search_tsv
        BEFORE INSERT OR UPDATE OF name, slug, notes ON jurisdictions
        FOR EACH ROW EXECUTE FUNCTION fn_jurisdictions_search_tsv();
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

-- Backfill existing jurisdiction rows.
UPDATE jurisdictions SET search_tsv =
    setweight(to_tsvector('pm_simple', COALESCE(name,  '')), 'A') ||
    setweight(to_tsvector('pm_simple', COALESCE(slug,  '')), 'B') ||
    setweight(to_tsvector('pm_simple', COALESCE(notes, '')), 'C')
WHERE search_tsv IS NULL;

-- ---------------------------------------------------------------------------
-- Trigram GIN indexes for admin typeaheads (keep ILIKE behaviour)
-- ---------------------------------------------------------------------------

CREATE INDEX IF NOT EXISTS idx_org_names_name_trgm
    ON organization_names USING GIN (lower(name) gin_trgm_ops);

CREATE INDEX IF NOT EXISTS idx_person_names_name_trgm
    ON person_names USING GIN (lower(name) gin_trgm_ops)
    WHERE visibility = 'public';

CREATE INDEX IF NOT EXISTS idx_roles_title_trgm
    ON roles USING GIN (lower(title) gin_trgm_ops);

-- ---------------------------------------------------------------------------
-- Trigram GiST indexes for similarity() dup-detection joins
-- GIN (above) accelerates ILIKE/@@; GiST is needed for similarity() scans.
-- ---------------------------------------------------------------------------

CREATE INDEX IF NOT EXISTS idx_org_names_name_gist_trgm
    ON organization_names USING GIST (name gist_trgm_ops);

CREATE INDEX IF NOT EXISTS idx_person_names_name_gist_trgm
    ON person_names USING GIST (name gist_trgm_ops)
    WHERE visibility = 'public';

-- ---------------------------------------------------------------------------
-- Partial indexes on archived_at IS NULL for active-row queries
--
-- Used by dashboard/entities COUNT(*) subqueries and list-page filters.
-- Partial: only active rows are indexed; archiving a row removes it.
-- apply_schema creates these CONCURRENTLY (outside the transaction).
-- ---------------------------------------------------------------------------

CREATE INDEX IF NOT EXISTS idx_people_archived_at
    ON people (archived_at) WHERE archived_at IS NULL;

CREATE INDEX IF NOT EXISTS idx_organizations_archived_at
    ON organizations (archived_at) WHERE archived_at IS NULL;

CREATE INDEX IF NOT EXISTS idx_roles_archived_at
    ON roles (archived_at) WHERE archived_at IS NULL;

CREATE INDEX IF NOT EXISTS idx_role_assignments_archived_at
    ON role_assignments (archived_at) WHERE archived_at IS NULL;

-- ---------------------------------------------------------------------------
-- Shared dup-count cache (multi-worker safe)
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS dup_count_cache (
    entity_type  TEXT        PRIMARY KEY,  -- 'organization' | 'person'
    count        INT         NOT NULL,
    expires_at   TIMESTAMPTZ NOT NULL
);

-- ---------------------------------------------------------------------------
-- Unique constraint: contact_methods (entity_type, entity_id, contact_type, value)
--
-- Prevents merge bugs from silently producing duplicate rows.
-- Clean up any pre-existing duplicates (keep oldest row) before adding.
-- ---------------------------------------------------------------------------

DELETE FROM contact_methods a USING contact_methods b
WHERE a.id > b.id
  AND a.entity_type = b.entity_type
  AND a.entity_id   = b.entity_id
  AND a.contact_type = b.contact_type
  AND a.value       = b.value;

ALTER TABLE contact_methods DROP CONSTRAINT IF EXISTS contact_methods_entity_contact_uniq;
ALTER TABLE contact_methods
    ADD CONSTRAINT contact_methods_entity_contact_uniq
    UNIQUE (entity_type, entity_id, contact_type, value);

-- ---------------------------------------------------------------------------
-- Migration (#181): temporal validity window on entity_addresses.
-- NULL on either side = open-ended. Must run before the unique-constraint
-- block below, which references the new columns.
-- ---------------------------------------------------------------------------

ALTER TABLE entity_addresses ADD COLUMN IF NOT EXISTS valid_from  DATE;
ALTER TABLE entity_addresses ADD COLUMN IF NOT EXISTS valid_until DATE;

ALTER TABLE entity_addresses DROP CONSTRAINT IF EXISTS chk_ea_validity;
ALTER TABLE entity_addresses
    ADD CONSTRAINT chk_ea_validity
    CHECK (valid_from IS NULL OR valid_until IS NULL OR valid_from <= valid_until);

-- ---------------------------------------------------------------------------
-- Unique constraint: entity_addresses
--   (entity_type, entity_id, address_type, address_id, valid_from, valid_until)
--
-- Closes the FK-level duplicate hole produced by merge. Normalised-form dedup
-- (same physical address, different addresses rows) is handled at write time by
-- write_addresses() via COALESCE(standardized, raw_input); this constraint
-- catches exact-FK duplicates that _execute_merge could produce.
--
-- #181: the validity window is part of the key — the same entity at the same
-- address across two windows is legitimate (HQ moves back). NULLS NOT DISTINCT
-- keeps duplicate open-ended (NULL/NULL) rows blocked, preserving the original
-- guarantee. The dedup DELETE uses IS NOT DISTINCT FROM for the same reason —
-- it must never collapse rows that differ only in their validity window.
-- ---------------------------------------------------------------------------

DELETE FROM entity_addresses a USING entity_addresses b
WHERE a.id > b.id
  AND a.entity_type  = b.entity_type
  AND a.entity_id    = b.entity_id
  AND a.address_type = b.address_type
  AND a.address_id   = b.address_id
  AND a.valid_from   IS NOT DISTINCT FROM b.valid_from
  AND a.valid_until  IS NOT DISTINCT FROM b.valid_until;

ALTER TABLE entity_addresses DROP CONSTRAINT IF EXISTS entity_addresses_entity_addr_uniq;
ALTER TABLE entity_addresses
    ADD CONSTRAINT entity_addresses_entity_addr_uniq
    UNIQUE NULLS NOT DISTINCT
        (entity_type, entity_id, address_type, address_id, valid_from, valid_until);

-- Migration (#235): carry merged_into (winner id) on merge tombstones.
-- NULL = genuine delete; non-NULL = merged into winner.

ALTER TABLE deleted_entities
    ADD COLUMN IF NOT EXISTS merged_into TEXT NULL;


-- =============================================================================
-- Migration (#299): voice_embeddings scope descriptions — name every gated route
-- =============================================================================
-- The original seed (#188) predates the embeddings list endpoint (#279) and
-- closed-set verify (#299). These descriptions surface in the admin
-- key-management UI, so they must state the full blast radius of a
-- biometric-data grant. Plain UPDATEs — the table has no updated_at trigger,
-- so re-application is naturally a no-op (CR #299 round 2). Amend the text in
-- place when a gated route lands (#310 verify-batch + presence, #638
-- identify-batch); the next apply rewrites it.

UPDATE api_key_scope_types
   SET description = 'Read voice embedding data via POST /api/v1/people/identify, POST /api/v1/people/identify-batch, POST /api/v1/people/verify, POST /api/v1/people/verify-batch, POST /api/v1/people/embeddings/presence, and GET /api/v1/people/{id}/embeddings'
 WHERE id = 'voice_embeddings:read';

UPDATE api_key_scope_types
   SET description = 'Write, patch, archive (single + batch), and restore voice embedding observations via the /api/v1/people/{id}/embeddings endpoints'
 WHERE id = 'voice_embeddings:write';

-- =============================================================================
-- Migration (#311): role_assignments provenance — which API key sourced a row
-- =============================================================================
-- Same pattern as person_names / organization_names / entity_events (#162).
-- NULL for pre-#311 and admin-created rows; stamped by the observation writer
-- on NEW and claimed (COALESCE) on the first authoritative pm-native update.
-- Update authority: a row with a non-NULL source_key_id is only field-updatable
-- through the observation API by that key (`provenance_conflict` otherwise).

ALTER TABLE role_assignments
    ADD COLUMN IF NOT EXISTS source_key_id TEXT REFERENCES api_keys(id) ON DELETE SET NULL;

-- =============================================================================
-- Migration (#334): organizations provenance — which API key owns parent_id
-- =============================================================================
-- Same pattern as role_assignments (#311). NULL for pre-#334, admin-set, and
-- externally-matched rows; claimed (COALESCE) on the first authoritative
-- (id-addressed pm_org_id) parent write or write-if-null fill. Update authority:
-- an org whose source_key_id is non-NULL is only reparentable through the
-- observation API by that key (`provenance_conflict` otherwise). The dataset
-- applier (#499) is the second door: it owns parent_id per the ownership
-- manifest, writes it directly, and neither consults nor claims this column --
-- so the gate above scopes the observation API, not the column. ADD COLUMN
-- IF NOT EXISTS is itself the reconciliation — it reaches a table that predates
-- the column (unlike an inline CREATE TABLE modifier, #307/#312/#315).

ALTER TABLE organizations
    ADD COLUMN IF NOT EXISTS source_key_id TEXT REFERENCES api_keys(id) ON DELETE SET NULL;

-- =============================================================================
-- Producer crosswalk (#495) — the row scope for an applied dataset (#490)
-- =============================================================================
-- A snapshot producer's ids, mapped to the PM rows they name. This is the
-- applier's row scope and, for roles and assignments, their only per-row
-- producer handle: `source_key_id` cannot serve either duty (people and roles
-- have no such column; half of usa-wa's assignments predate stamping).
--
-- `exported_pm_id` is what the producer sent; `pm_id` is where it leads after
-- PM's merge history is walked, and is NULL exactly when the anchor is
-- unresolvable. Keeping both is what makes the seed re-runnable: the export is
-- immutable, PM's merge history is not.

CREATE TABLE IF NOT EXISTS producer_crosswalk (
    id                  TEXT        PRIMARY KEY,
    source              TEXT        NOT NULL,
    kind                TEXT        NOT NULL
                                    CHECK (kind IN ('person', 'organization', 'role', 'assignment')),
    -- The key the dataset uses, which is what the applier diffs on: usa-wa's id for
    -- persons, orgs and roles, the published `span_key` for an assignment (#525).
    producer_id         TEXT        NOT NULL,
    -- The anchor's id as the export carried it; NULL on a row the applier minted.
    -- `producer_id` : `exported_producer_id` :: `pm_id` : `exported_pm_id`.
    exported_producer_id TEXT,
    exported_pm_id      TEXT        NOT NULL,
    pm_id               TEXT,
    resolution          TEXT        NOT NULL
                                    CHECK (resolution IN ('live', 'archived', 'merged',
                                                          'deleted_no_successor', 'missing', 'cycle')),
    export_generated_at TIMESTAMPTZ,
    export_sha256       TEXT,
    -- Stamped when the applier archives the row this anchor names (the dataset
    -- dropped it) with the NOW() it writes to archived_at, cleared when it
    -- restores it (#527): it restores only its own.
    retracted_at        TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    -- An unresolvable anchor is stored, not dropped: the blocking report has to
    -- survive the run that produced it.
    CONSTRAINT producer_crosswalk_resolved_ck
        CHECK ((pm_id IS NULL) = (resolution IN ('deleted_no_successor', 'missing', 'cycle')))
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_producer_crosswalk_producer
    ON producer_crosswalk (source, kind, producer_id);

-- #525: a crosswalk that predates `exported_producer_id` gains it here — ADD
-- COLUMN IF NOT EXISTS is the reconciliation — and every seeded row is backfilled
-- from the anchor id it was keyed on. Rows still NULL afterwards are the
-- applier's own creates, which have no export; the UPDATE matches nothing on a
-- re-apply. The seed matches anchors on the partial unique index, so a re-key
-- moves `producer_id` in place instead of inserting a second row beside it.
ALTER TABLE producer_crosswalk ADD COLUMN IF NOT EXISTS exported_producer_id TEXT;
UPDATE producer_crosswalk SET exported_producer_id = producer_id
 WHERE exported_producer_id IS NULL AND export_sha256 IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_producer_crosswalk_exported
    ON producer_crosswalk (source, kind, exported_producer_id)
    WHERE exported_producer_id IS NOT NULL;

-- #527: a crosswalk that predates `retracted_at` gains it NULL — nothing has been
-- retracted before the applier could archive.
ALTER TABLE producer_crosswalk ADD COLUMN IF NOT EXISTS retracted_at TIMESTAMPTZ;

-- The applier's hot path: "is this PM row in scope, and whose is it?"
CREATE INDEX IF NOT EXISTS idx_producer_crosswalk_pm
    ON producer_crosswalk (kind, pm_id)
    WHERE pm_id IS NOT NULL;

DROP TRIGGER IF EXISTS trg_producer_crosswalk_updated_at ON producer_crosswalk;
CREATE TRIGGER trg_producer_crosswalk_updated_at
    BEFORE UPDATE ON producer_crosswalk
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- #910: before it, an admin hard delete left its producer's anchor `live` on a row
-- that no longer exists, read `stale` by every dry run after. The delete now
-- resolves it (`resolve_deleted_anchors`); this repairs what came before, on the
-- evidence only: an anchor with a target (any resolution, as the route), no row,
-- and a tombstone with no successor. A merge tombstone is the re-point's
-- business. Matches nothing on a re-apply, and nothing once the 90-day tombstone
-- prune has passed.
UPDATE producer_crosswalk x
   SET pm_id = NULL, resolution = 'deleted_no_successor'
 WHERE x.pm_id IS NOT NULL
   -- The crosswalk kind's tombstone type: TOMBSTONE_TYPE in src/core/ingestion/crosswalk.py.
   AND EXISTS (SELECT 1 FROM deleted_entities d
                WHERE d.entity_type = CASE x.kind WHEN 'assignment' THEN 'role_assignment'
                                                  ELSE x.kind END
                  AND d.entity_id = x.pm_id
                  AND d.merged_into IS NULL)
   AND NOT EXISTS (SELECT 1 FROM people t WHERE x.kind = 'person' AND t.id = x.pm_id)
   AND NOT EXISTS (SELECT 1 FROM organizations t WHERE x.kind = 'organization' AND t.id = x.pm_id)
   AND NOT EXISTS (SELECT 1 FROM roles t WHERE x.kind = 'role' AND t.id = x.pm_id)
   AND NOT EXISTS (SELECT 1 FROM role_assignments t WHERE x.kind = 'assignment' AND t.id = x.pm_id);

-- ---------------------------------------------------------------------------
-- Curation overlay (#497 / #490 design § Curation overlay)
--
-- PM-wins overrides on **producer-owned** fields. The mapping models join this
-- declaratively — `COALESCE(overlay.value, mapped.value)` — so PM state for a
-- producer-owned slice is f(snapshot, overlay): idempotent, replayable, and the
-- desired state is a diffable artifact before any write. Everything a producer
-- does not publish stays direct curation on the entity row itself.
--
-- `entity_type` is the producer crosswalk's `kind` vocabulary, because the
-- rows this can override are exactly the rows in the crosswalk's scope. No FK
-- on `entity_id`: polymorphic, like `links` and `contact_methods`. `value` is
-- nullable on purpose — a curator can assert that a producer-owned field
-- should be empty. `field` is free text here; the mapping project's
-- overlay_field_unmapped test enforces the per-type vocabulary, so a row naming
-- a column no model maps is warned by name and applied nowhere — never
-- silently ignored, never a reason to withhold the rest of the build (#498's
-- UI offers only the mapped pairs).
--
-- Written by #498's admin path. Read only by the export the models consume.
-- Unpin archives (#498): the row stays as history, `archived_at` set and
-- `archived_by` the curator who let it go (NULL when a merge displaced it), and
-- only an active row is unique per (entity_type, entity_id, field) — a re-pin
-- after an unpin is a fresh active row. The models read active rows only.

CREATE TABLE IF NOT EXISTS curation_overlay (
    id          TEXT        PRIMARY KEY,
    entity_type TEXT        NOT NULL
                            CHECK (entity_type IN ('person', 'organization', 'role', 'assignment')),
    entity_id   TEXT        NOT NULL,
    field       TEXT        NOT NULL,
    value       TEXT,
    note        TEXT,
    created_by  TEXT        REFERENCES app_users(id) ON DELETE SET NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    archived_at TIMESTAMPTZ,
    archived_by TEXT        REFERENCES app_users(id) ON DELETE SET NULL
);

-- A table that predates #498 has neither archive column; ADD COLUMN IF NOT
-- EXISTS is itself the reconciliation, the foreign key included.
ALTER TABLE curation_overlay ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ;
ALTER TABLE curation_overlay
    ADD COLUMN IF NOT EXISTS archived_by TEXT REFERENCES app_users(id) ON DELETE SET NULL;

-- One *active* override per field per entity: two would leave COALESCE picking
-- arbitrarily, and "which curator wins" is not a question the models answer.
-- The #497 index was full; CREATE ... IF NOT EXISTS no-ops on it by name, so a
-- database that predates #498 has it dropped here and rebuilt partial below.
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_indexes
        WHERE indexname = 'uq_curation_overlay_entity_field'
          AND indexdef NOT LIKE '%WHERE (archived_at IS NULL)%'
    ) THEN
        DROP INDEX uq_curation_overlay_entity_field;
    END IF;
END $$;

CREATE UNIQUE INDEX IF NOT EXISTS uq_curation_overlay_entity_field
    ON curation_overlay (entity_type, entity_id, field)
    WHERE archived_at IS NULL;

DROP TRIGGER IF EXISTS trg_curation_overlay_updated_at ON curation_overlay;
CREATE TRIGGER trg_curation_overlay_updated_at
    BEFORE UPDATE ON curation_overlay
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- =============================================================================
-- Migration (#595): address standardization provenance.
-- =============================================================================
-- standardization_status records why a row has, or lacks, a standardized form,
-- so a re-standardization sweep (scripts/restandardize_addresses.py) retries only
-- rows saved while address-validator was down — never a curator's "Keep my
-- input" ('declined'). Values mirror STANDARDIZATION_STATUSES in
-- src/core/normalizers/address.py; keep the inline CREATE TABLE, this block and
-- that tuple in step. Appended here, not beside the table: the backfill reads
-- field_confidence and the trigger's WHEN reads addresses.precision (#170), both
-- created further down the file.
ALTER TABLE addresses ADD COLUMN IF NOT EXISTS standardization_status TEXT;
ALTER TABLE addresses ADD COLUMN IF NOT EXISTS standardization_checked_at TIMESTAMPTZ;

DO $$ BEGIN
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid = 'addresses'::regclass
              AND conname = 'addresses_standardization_status_check'
        ) THEN
            ALTER TABLE addresses
                ADD CONSTRAINT addresses_standardization_status_check
                CHECK (standardization_status IN (
                    'standardized', 'declined', 'unavailable', 'rejected', 'unsupported',
                    'no_result', 'local'));
        END IF;
    EXCEPTION WHEN check_violation THEN
        RAISE WARNING
            'addresses_standardization_status_check not added: rows with an unknown '
            'standardization_status exist. Fix them, then re-apply schema.';
    END;
END $$;

-- Backfill legacy rows (status NULL) once; idempotent, since a set status is never
-- revisited. A standardized form → 'standardized'. Otherwise the CSV import's
-- field_confidence 'address' row for a linked entity, matched on the hash it was
-- written with (sha256 of COALESCE(standardized, raw_input)), decides: its
-- fallback marker (#589) if any; a markerless usaddress fallback → 'unavailable'
-- (pre-#589 it can't tell an outage from a rejected input, so the sweep's first
-- retry classifies it); any other provider → 'no_result'. No match → stays NULL.
-- checked_at is the matched assessment's time, else the row's creation.
-- Sets no updated_at itself (the #392 clobber can't bite); the touch trigger
-- below ignores the status columns, so no parent's ETag moves.
WITH fc AS (
    SELECT DISTINCT ON (a.id)
           a.id,
           f.assessed_at,
           f.validation_detail->>'provider' AS provider,
           f.validation_detail->>'fallback' AS fallback
    FROM addresses a
    JOIN entity_addresses ea ON ea.address_id = a.id
    JOIN field_confidence f
      ON f.entity_type = ea.entity_type
     AND f.entity_id   = ea.entity_id
     AND f.field_name  = 'address'
     AND f.value_hash  = encode(sha256(convert_to(COALESCE(a.standardized, a.raw_input), 'UTF8')), 'hex')
    WHERE a.standardization_status IS NULL
      AND COALESCE(a.standardized, a.raw_input) IS NOT NULL
    ORDER BY a.id, f.assessed_at DESC, f.id DESC
)
UPDATE addresses a
SET standardization_status = CASE
        WHEN a.standardized IS NOT NULL THEN 'standardized'
        WHEN fc.fallback IN ('unavailable', 'rejected', 'unsupported') THEN fc.fallback
        WHEN fc.provider = 'usaddress' THEN 'unavailable'
        ELSE 'no_result'
    END,
    standardization_checked_at = COALESCE(fc.assessed_at, a.created_at)
FROM addresses a2
LEFT JOIN fc ON fc.id = a2.id
WHERE a.id = a2.id
  AND a.standardization_status IS NULL
  AND (a.standardized IS NOT NULL OR fc.id IS NOT NULL);

-- Re-standardizing a row changes what its parents serve: role and assignment
-- details carry addresses[].standardized (ETag on the parent's updated_at), and
-- event lists carry event_place_address.standardized (ETag on
-- max(entity_events.updated_at)). Touch both, through every link, on a real
-- change to a served or meaningful column only — the status columns are left out
-- so a still-unavailable retry and the backfill move no ETag (#595).
CREATE OR REPLACE FUNCTION touch_parents_on_address_change()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    UPDATE organizations SET updated_at = NOW() WHERE id IN (
        SELECT entity_id FROM entity_addresses
        WHERE address_id = NEW.id AND entity_type = 'organization');
    UPDATE people SET updated_at = NOW() WHERE id IN (
        SELECT entity_id FROM entity_addresses
        WHERE address_id = NEW.id AND entity_type = 'person');
    UPDATE jurisdictions SET updated_at = NOW() WHERE id IN (
        SELECT entity_id FROM entity_addresses
        WHERE address_id = NEW.id AND entity_type = 'jurisdiction');
    UPDATE roles SET updated_at = NOW() WHERE id IN (
        SELECT entity_id FROM entity_addresses
        WHERE address_id = NEW.id AND entity_type = 'role');
    UPDATE role_assignments SET updated_at = NOW() WHERE id IN (
        SELECT entity_id FROM entity_addresses
        WHERE address_id = NEW.id AND entity_type = 'role_assignment');
    UPDATE entity_events SET updated_at = NOW() WHERE event_place_address_id = NEW.id;
    RETURN NULL;
END;
$$;

CREATE OR REPLACE TRIGGER trg_touch_parents_on_address_change
    AFTER UPDATE ON addresses
    FOR EACH ROW
    WHEN ((OLD.raw_input, OLD.standardized, OLD.address_line_1, OLD.address_line_2,
           OLD.city, OLD.region, OLD.postal_code, OLD.country, OLD.latitude,
           OLD.longitude, OLD.components, OLD.precision)
          IS DISTINCT FROM
          (NEW.raw_input, NEW.standardized, NEW.address_line_1, NEW.address_line_2,
           NEW.city, NEW.region, NEW.postal_code, NEW.country, NEW.latitude,
           NEW.longitude, NEW.components, NEW.precision))
    EXECUTE FUNCTION touch_parents_on_address_change();

-- =============================================================================
-- Org kinds and the classification suggestion store (#877)
-- =============================================================================
-- What an organization *is*: a flat, operator-decided vocabulary (11 kinds,
-- 2026-11-24). One kind per org; when kinds overlap the most specific wins (an
-- association organized as a nonprofit is `association`). `description` is the
-- criterion text the Jev question sends (#877 D1): changing one means re-scoring
-- the org-kind gold set. Slug-keyed, so it is seeded through staging and
-- reconcile_seeded_slugs() (#458). Design: docs/plans/2026-11-24-org-kind-suggestions-design.md.
CREATE TABLE IF NOT EXISTS org_kinds (
    id           TEXT        PRIMARY KEY,
    slug         TEXT        NOT NULL UNIQUE,
    display_name TEXT        NOT NULL,
    description  TEXT        NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

DROP TABLE IF EXISTS pg_temp._seed_org_kinds;
CREATE TEMP TABLE _seed_org_kinds (LIKE org_kinds INCLUDING ALL);

INSERT INTO _seed_org_kinds (id, slug, display_name, description) VALUES
    ('01KZ0000000000000000000001', 'business',           'Business',
     'A for-profit company of any size: a store, farm, brand, cannabis licensee, law, consulting or lobbying firm, lab, or holding company'),
    ('01KZ0000000000000000000002', 'nonprofit',          'Nonprofit',
     'A charity, foundation, advocacy group, think tank, or civil-rights or community organization that is not a membership association of an industry or profession'),
    ('01KZ0000000000000000000003', 'association',        'Association',
     'A trade, industry or professional association whose members are businesses, practitioners, or governments or their officials (e.g. a growers'' association, a bar association, a guild, an association of counties)'),
    ('01KZ0000000000000000000004', 'coalition',          'Coalition',
     'A coalition, alliance, network or campaign of several organizations or community members working on a shared issue'),
    ('01KZ0000000000000000000005', 'labor_union',        'Labor Union',
     'A labor union, a union local, or a federation of unions'),
    ('01KZ0000000000000000000006', 'government',         'Government',
     'Any government entity other than a legislature: an executive department, agency, office, regulator, public utility, prosecutor or military unit, or an appointed or elected board, commission, council, task force or advisory committee, including a city or county council and its committees (a legislative task force is a legislature)'),
    ('01KZ0000000000000000000007', 'legislature',        'Legislature',
     'A state or national legislature, one of its chambers, or one of its committees, caucuses, or task forces or work groups'),
    ('01KZ0000000000000000000008', 'political_party',    'Political Party',
     'A political party or one of its state, county or district organizations'),
    ('01KZ0000000000000000000009', 'campaign_committee', 'Campaign Committee',
     'A political action committee (PAC) or a candidate or ballot-measure campaign committee. An organization that exists for another purpose and also registers as a political committee takes the kind of that other purpose'),
    ('01KZ000000000000000000000A', 'tribe',              'Tribe',
     'A Native American tribe, band or nation, or its tribal government or a tribal agency'),
    ('01KZ000000000000000000000B', 'academic',           'Academic',
     'A university, college, school, or an academic research center, institute or lab');

SELECT reconcile_seeded_slugs('org_kinds', '_seed_org_kinds');

INSERT INTO org_kinds (id, slug, display_name, description)
SELECT id, slug, display_name, description
FROM _seed_org_kinds
ON CONFLICT (id) DO UPDATE SET
    slug         = EXCLUDED.slug,
    display_name = EXCLUDED.display_name,
    description  = EXCLUDED.description;

DROP TABLE _seed_org_kinds;

-- The resolved kind. NULL = undecided. Written ONLY by
-- src/core/classification.py::record_decision (an operator's decision or the
-- operator-run bulk accept); no producer, applier or importer path sets it, so the
-- curation overlay never applies. ADD COLUMN IF NOT EXISTS is the reconciliation,
-- the FK included.
ALTER TABLE organizations
    ADD COLUMN IF NOT EXISTS org_kind_id TEXT REFERENCES org_kinds(id);

-- The rules source (#877 D4) is reference data, not code: an identifier type
-- that proves an org's kind names it here. src/core stays WA-free (#497); the
-- rule table is this column. UBI and PDC registrations are held by every kind
-- of org, so they imply nothing. A change here is a new rules version
-- (classification.RULES_VERSION) when it changes an existing answer.
-- rules-2 (2026-11-27) retired org_wa_pdc_committee -> campaign_committee: a PDC
-- campaign-finance committee filer is not always a campaign committee (a trade
-- association can register as one). A type absent from this list is cleared.
ALTER TABLE entity_identifier_types
    ADD COLUMN IF NOT EXISTS implies_org_kind_id TEXT REFERENCES org_kinds(id);

DROP TABLE IF EXISTS pg_temp._org_kind_rules;
CREATE TEMP TABLE _org_kind_rules (type_slug TEXT PRIMARY KEY, kind_slug TEXT NOT NULL);
INSERT INTO _org_kind_rules (type_slug, kind_slug) VALUES
    ('org_wa_legislature',              'legislature'),
    ('org_wa_legislature_chamber',      'legislature'),
    ('org_wa_legislature_committee_id', 'legislature'),
    ('org_wa_party',                    'political_party'),
    ('org_wslcb',                       'business');

UPDATE entity_identifier_types t SET implies_org_kind_id = NULL
WHERE t.implies_org_kind_id IS NOT NULL
  AND NOT EXISTS (SELECT 1 FROM _org_kind_rules r WHERE r.type_slug = t.slug);

UPDATE entity_identifier_types t SET implies_org_kind_id = k.id
FROM _org_kind_rules r
JOIN org_kinds k ON k.slug = r.kind_slug
WHERE t.slug = r.type_slug AND t.implies_org_kind_id IS DISTINCT FROM k.id;

DROP TABLE pg_temp._org_kind_rules;

-- Every source's answer for a classified field, append-only (#877 D3; shared with
-- #303's role-type suggestions). Polymorphic with no FK on entity_id, like links:
-- delete_entity_ancillary drops an entity's rows, a merge re-homes or drops them
-- (src/core/ancillary_migrate.py), and the daily ancillary-orphans audit is the
-- backstop. Never exposed on the public API.
--   source    rules (identifier-derived) / jev (TypeSafe) / manual (an operator).
--   value     a slug of the field's vocabulary; `none` when rules or Jev find no
--             kind (rules write it only to supersede an earlier answer, or on
--             conflicting identifiers); NULL on a manual dismiss or clear.
--   manual_action  manual rows only. accept / set / dismiss decide; clear
--             returns the entity to undecided.
--   ignored_at  rollback or re-ask marker; only a merge or hard delete removes rows.
CREATE TABLE IF NOT EXISTS classification_suggestions (
    id             TEXT        PRIMARY KEY,
    entity_type    TEXT        NOT NULL,
    entity_id      TEXT        NOT NULL,
    field          TEXT        NOT NULL,
    source         TEXT        NOT NULL,
    value          TEXT,
    manual_action  TEXT,
    confidence     DOUBLE PRECISION,
    probabilities  JSONB,
    model          TEXT,
    input_tokens   INTEGER,
    note           TEXT,
    created_by     TEXT        REFERENCES app_users(id) ON DELETE SET NULL,
    -- clock_timestamp(), not NOW(): "latest" orders by it, and NOW() is the
    -- transaction's start, so rows written in one transaction would tie.
    created_at     TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    ignored_at     TIMESTAMPTZ,
    -- Named <table>_entity_type_check: the polymorphic seeders (tests) read that
    -- name, and only it, as "type not admitted"; CHECKs run in name order.
    CONSTRAINT classification_suggestions_entity_type_check CHECK (
        entity_type IN ('organization', 'role')),
    CONSTRAINT classification_suggestions_field_check CHECK (
        (entity_type = 'organization' AND field = 'org_kind')
        OR (entity_type = 'role' AND field = 'role_type')),
    CONSTRAINT chk_suggestion_source CHECK (source IN ('rules', 'jev', 'manual')),
    CONSTRAINT chk_suggestion_manual_action CHECK (
        manual_action IN ('accept', 'set', 'dismiss', 'clear')),
    -- A manual row carries an action and no model; other sources the reverse.
    CONSTRAINT chk_suggestion_manual_shape CHECK (
        (source = 'manual') = (manual_action IS NOT NULL)
        AND (source <> 'manual' OR model IS NULL)),
    -- accept/set name a value; dismiss/clear don't; rules and Jev always answer.
    CONSTRAINT chk_suggestion_value CHECK (
        CASE WHEN source = 'manual' THEN (manual_action IN ('accept', 'set')) = (value IS NOT NULL)
             ELSE value IS NOT NULL END),
    CONSTRAINT chk_suggestion_confidence CHECK (confidence IS NULL OR confidence BETWEEN 0 AND 1),
    CONSTRAINT chk_suggestion_input_tokens CHECK (input_tokens IS NULL OR input_tokens >= 0)
);

-- Reconciles a table created with the first-draft NOW() default (idempotent).
ALTER TABLE classification_suggestions ALTER COLUMN created_at SET DEFAULT clock_timestamp();

-- accepted_source (#877 phase 3): which source's answer an `accept` took, rules
-- or jev; set on every accept row and on no other. Provenance (the admin panel,
-- the public API's org_kind_source) reads it; the note is free text. Added here,
-- not in the CREATE above, so one statement serves fresh and existing databases.
-- The backfill reads the note record_decision wrote ("accepted <source>") before
-- the CHECK goes on.
ALTER TABLE classification_suggestions ADD COLUMN IF NOT EXISTS accepted_source TEXT;
UPDATE classification_suggestions
SET accepted_source = substring(note FROM '^accepted (rules|jev)$')
WHERE manual_action = 'accept' AND accepted_source IS NULL;

DO $$ BEGIN
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid = 'classification_suggestions'::regclass
              AND conname = 'chk_suggestion_accepted_source'
        ) THEN
            ALTER TABLE classification_suggestions
                ADD CONSTRAINT chk_suggestion_accepted_source CHECK (
                    -- IS NOT NULL first: NULL IN (...) is NULL, which a CHECK passes.
                    CASE WHEN manual_action = 'accept'
                         THEN accepted_source IS NOT NULL AND accepted_source IN ('rules', 'jev')
                         ELSE accepted_source IS NULL END);
        END IF;
    EXCEPTION WHEN check_violation THEN
        RAISE WARNING
            'chk_suggestion_accepted_source not added: an accept row has no source '
            'the backfill could read; set accepted_source on it and re-apply';
    END;
END $$;

-- Classify once (#877 D3): one live Jev answer per entity, field and model. A
-- re-ask marks the current row ignored_at first, in the same transaction.
CREATE UNIQUE INDEX IF NOT EXISTS uq_classification_suggestions_live_jev
    ON classification_suggestions (entity_type, entity_id, field, model)
    WHERE source = 'jev' AND ignored_at IS NULL;

-- The latest answer per source: the panel's and the drainer's read.
CREATE INDEX IF NOT EXISTS idx_classification_suggestions_entity
    ON classification_suggestions (entity_type, entity_id, field, source, created_at DESC);

-- One row per classification drain that asked Jev or failed (#877 phase 2): the
-- admin health card's source, written by the API's in-process drainer, the CLI
-- and the daily timer alike. An idle drain (nothing to ask, or the flag off)
-- writes nothing, so the table grows with Jev calls only and is never pruned.
-- `error` is a JevError's message, which never carries the API key.
CREATE TABLE IF NOT EXISTS classification_runs (
    id           TEXT        PRIMARY KEY,
    field        TEXT        NOT NULL,
    origin       TEXT        NOT NULL,
    status       TEXT        NOT NULL,
    model        TEXT        NOT NULL,
    asked        INTEGER     NOT NULL DEFAULT 0,
    answered     INTEGER     NOT NULL DEFAULT 0,
    failed       INTEGER     NOT NULL DEFAULT 0,
    input_tokens INTEGER     NOT NULL DEFAULT 0,
    error        TEXT,
    started_at   TIMESTAMPTZ NOT NULL,
    finished_at  TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT chk_classification_run_field CHECK (field IN ('org_kind', 'role_type')),
    CONSTRAINT chk_classification_run_origin CHECK (
        origin IN ('wake', 'tick', 'cli', 'timer', 'reask')),
    CONSTRAINT chk_classification_run_status CHECK (status IN ('ok', 'partial', 'failed')),
    CONSTRAINT chk_classification_run_counts CHECK (
        asked >= 0 AND answered >= 0 AND failed >= 0 AND input_tokens >= 0
        AND answered + failed <= asked)
);

-- The health card's reads: the last success, and failures over a window.
CREATE INDEX IF NOT EXISTS idx_classification_runs_field_finished
    ON classification_runs (field, finished_at DESC);

"""The ownership manifest — the contract #499 reads (#497 step 6, #499 step 1).

Every desired-state table declares its key, its retraction policy, the columns
the producer owns, and — since v2 — how a row binds to a PM table (`target`):
one of four shapes the applier interprets and nothing else. The loader is
typed so a binding missing what its shape needs fails at load, not at 09:30.
"""

import dataclasses

import pytest
import yaml

pytest.importorskip("dbt.adapters.duckdb")

from src.core.dataset_ownership import (  # noqa: E402
    DATASET_OWNED_IDENTIFIER_TYPES,
    DATASET_OWNED_LINK_TYPES,
    DATASET_OWNED_TABLES,
)
from src.core.ingestion.mapping import (  # noqa: E402
    PROJECT_DIR,
    load_manifest,
    write_desired_state,
)
from src.core.ingestion.mapping.manifest import (  # noqa: E402
    MANIFEST_PATH,
    SHAPES,
    Index,
    Lookup,
    ManifestError,
    TableSpec,
    parse_manifest,
)
from src.core.ingestion.mapping.parquet import read_rows  # noqa: E402
from tests.core.ingestion.applier_fakes import (  # noqa: E402
    ASSIGNMENT_TABLES,
    ROLE_TABLES,
    raw_with_assignments,
    raw_with_roles,
)

MARTS = sorted(p.stem for p in (PROJECT_DIR / "models" / "marts").glob("*.sql"))


def _unique_columns(model: str) -> set[str]:
    """Columns of ``model`` carrying dbt's single-column `unique` test in schema.yml."""
    with (PROJECT_DIR / "models" / "schema.yml").open() as f:
        models = {m["name"]: m for m in yaml.safe_load(f)["models"]}
    unique = set()
    for col in models[model].get("columns", []):
        for test in col.get("tests", []):
            if test == "unique" or (isinstance(test, dict) and "unique" in test):
                unique.add(col["name"])
    return unique


def _raw() -> dict:
    with (PROJECT_DIR / "manifest.yml").open() as f:
        return yaml.safe_load(f)


def test_every_mart_is_declared_and_every_declaration_is_a_mart():
    manifest = load_manifest()

    assert sorted(manifest.tables) == MARTS


@pytest.mark.parametrize("table", MARTS)
def test_each_table_declares_key_retraction_and_owned_columns(table):
    spec = load_manifest().tables[table]

    assert spec.entity in {"person", "organization", "assignment", "role"}
    assert spec.key and all(isinstance(k, str) for k in spec.key)
    assert spec.retraction in {"none", "report", "archive"}
    assert isinstance(spec.owned_columns, list)


def test_events_own_exactly_dissolved():
    spec = load_manifest().tables["desired_entity_events"]

    assert spec.owned_event_types == ["dissolved"]
    assert spec.owned_columns == ["event_year"]  # month/day: PM holds finer precision on 5


def test_events_are_keyed_by_producer_id_like_every_other_table():
    """CR 19: an org create has no pm_id, so a key naming it could not identify its event."""
    spec = load_manifest().tables["desired_entity_events"]

    assert spec.key == ["producer_id", "event_type"]
    assert spec.pm_key == "pm_id"


@pytest.mark.parametrize("table", MARTS)
def test_no_key_names_pm_id(table):
    """`pm_id` is the row's *target*, resolved from the key — null for a create — never the key."""
    assert "pm_id" not in load_manifest().tables[table].key


def test_event_types_are_claimed_by_two_tables_that_never_overlap():
    """dissolved is the events binding's; the link types are lineage's (#592). Each
    binding retracts only its own types, so an overlap would retract the other's rows."""
    tables = load_manifest().tables
    claims = {t: set(s.owned_event_types) for t, s in tables.items() if s.owned_event_types}

    assert claims == {
        "desired_entity_events": {"dissolved"},
        "desired_organization_lineage": {"succeeded_by", "merged_with", "split_from"},
    }


# --- v2: the target binding (#499 step 1) -------------------------------------


@pytest.mark.parametrize("table", MARTS)
def test_every_table_binds_to_a_known_shape(table):
    target = load_manifest().tables[table].target

    assert target.shape in SHAPES
    if target.shape != "merge":
        assert target.table, f"{table}: shape {target.shape} names no PM table"


def test_the_four_shapes_cover_the_marts_as_designed():
    shapes = {t: s.target.shape for t, s in load_manifest().tables.items()}

    assert shapes == {
        "desired_people": "entity",
        "desired_organizations": "entity",
        "desired_organization_parents": "column",
        "desired_person_names": "child",
        "desired_person_identifiers": "child",  # #710
        "desired_organization_names": "child",
        "desired_organization_acronyms": "child",
        "desired_entity_events": "child",
        "desired_organization_lineage": "child",
        "desired_person_merges": "merge",
        "desired_organization_merges": "merge",
        "desired_role_assignments": "entity",
        "desired_role_assignment_dates": "column",
        "desired_role_assignment_membership": "column",
        "desired_roles": "entity",
        "desired_role_titles": "column",
        "desired_role_capacity_periods": "child",
    }


@pytest.mark.parametrize("table", MARTS)
def test_owned_and_key_columns_are_bound_to_pm_columns(table):
    """A column the producer owns, or one that identifies the row, must map somewhere —
    an unbound owned column would be silently never written."""
    spec = load_manifest().tables[table]
    if spec.target.shape in ("entity", "merge"):
        return
    bound = set(spec.target.columns)

    assert set(spec.owned_columns) <= bound, f"{table}: owned {spec.owned_columns} vs {bound}"
    assert set(spec.key) - {"producer_id"} <= bound, f"{table}: key {spec.key} vs {bound}"


def test_child_bindings_declare_their_match_rule_and_its_needs():
    tables = load_manifest().tables
    names = tables["desired_person_names"].target
    events = tables["desired_entity_events"].target

    assert names.match == "any_then_canonical" and names.canonical == "is_canonical"
    assert names.type_column == "name_type"
    assert events.match == "key" and events.key_columns == ["event_type"]
    lookup = {"table": "entity_event_types", "from": "slug", "to": "id"}
    assert events.lookups["event_type"] == lookup
    assert events.constants == {"entity_type": "organization"}
    assert events.archived == "archived_at"


def test_thresholds_default_to_zero_creates_and_unlimited_updates():
    manifest = load_manifest()

    assert manifest.thresholds.creates == 0
    assert manifest.thresholds.merges == 0
    assert manifest.thresholds.conflicts == 0
    assert manifest.thresholds.stale == 0
    assert manifest.thresholds.updates is None
    assert manifest.streak == 3


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (lambda t: t.__setitem__("shape", "blob"), "shape"),
        (lambda t: t.pop("table"), "table"),
        (lambda t: t.pop("parent"), "parent"),
        (lambda t: t.__setitem__("match", "nearest"), "match"),
        (lambda t: t.pop("canonical"), "canonical"),
    ],
    ids=["unknown shape", "no table", "child without parent", "unknown match", "no canonical"],
)
def test_a_binding_missing_what_its_shape_needs_fails_at_load(edit, message):
    raw = _raw()
    edit(raw["tables"]["desired_person_names"]["target"])

    with pytest.raises(ManifestError, match=message):
        parse_manifest(raw)


def test_a_key_match_needs_key_columns():
    raw = _raw()
    raw["tables"]["desired_entity_events"]["target"].pop("key_columns")

    with pytest.raises(ManifestError, match="key_columns"):
        parse_manifest(raw)


def test_person_merges_bind_the_person_primitive_and_org_merges_bind_none():
    """#514 acts on person tombstones; organizations stay report-only until #520."""
    tables = load_manifest().tables
    person = tables["desired_person_merges"].target
    org = tables["desired_organization_merges"].target

    assert (person.primitive, person.table) == ("person", "people")
    assert org.primitive is None


@pytest.mark.parametrize(
    ("table", "edit", "message"),
    [
        ("desired_people", lambda t: t.__setitem__("primitive", "person"), "only a merge"),
        ("desired_person_merges", lambda t: t.__setitem__("primitive", "robot"), "robot"),
        ("desired_person_merges", lambda t: t.pop("table"), "table"),
    ],
    ids=["primitive on an entity", "unknown primitive", "bound merge without table"],
)
def test_a_merge_primitive_binding_is_checked_at_load(table, edit, message):
    raw = _raw()
    edit(raw["tables"][table]["target"])

    with pytest.raises(ManifestError, match=message):
        parse_manifest(raw)


def test_a_table_without_a_target_fails_at_load():
    raw = _raw()
    raw["tables"]["desired_people"].pop("target")

    with pytest.raises(ManifestError, match="target"):
        parse_manifest(raw)


# --- output types (#569) ------------------------------------------------------


def test_types_is_a_required_field_not_an_empty_default():
    """CR 2: a spec built outside the loader must not declare no types by omission."""
    types = {f.name: f for f in dataclasses.fields(TableSpec)}["types"]

    assert types.default is dataclasses.MISSING
    assert types.default_factory is dataclasses.MISSING


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (lambda t: t.pop("types"), "types is required"),
        (lambda t: t["types"].__setitem__("name", "BLOB"), "BLOB"),
        (lambda t: t["types"].pop("name"), "name"),
        (lambda t: t["types"].pop("producer_id"), "producer_id"),
    ],
    ids=["no types", "type outside the vocabulary", "owned column untyped", "key column untyped"],
)
def test_a_table_whose_types_do_not_cover_it_fails_at_load(edit, message):
    raw = _raw()
    edit(raw["tables"]["desired_person_names"])

    with pytest.raises(ManifestError, match=message):
        parse_manifest(raw)


# --- write_desired_state ------------------------------------------------------


@pytest.mark.dbt
def test_write_desired_state_emits_one_parquet_per_declared_table(build, tmp_path):
    b = build()
    out = tmp_path / "desired_state"

    counts = write_desired_state(b.duckdb_path, out)

    assert sorted(counts) == MARTS
    assert sorted(p.stem for p in out.glob("*.parquet")) == MARTS
    assert counts["desired_entity_events"] == len(read_rows(out / "desired_entity_events.parquet"))
    assert list(out.glob(".incoming*")) == []


@pytest.mark.dbt
def test_write_desired_state_removes_parquet_the_manifest_no_longer_names(build, tmp_path):
    """CR 3: data/desired_state is #499's input; a ghost table reads as a live claim."""
    b = build()
    out = tmp_path / "desired_state"
    out.mkdir()
    ghost = out / "desired_ghost.parquet"
    ghost.write_bytes(b"not a table")
    unrelated = out / "README.txt"
    unrelated.write_text("mine")

    write_desired_state(b.duckdb_path, out)

    assert not ghost.exists()
    assert unrelated.exists()


@pytest.mark.parametrize("table", MARTS)
def test_the_projects_uniqueness_tests_match_the_declared_key(table):
    """CR 28: the manifest key is #499's contract; the tests must assert *that* key.

    A one-column key carries dbt's `unique`. A composite key carries a singular
    test on the tuple (tests/<table>_key_unique.sql) and no single-column
    `unique` on any of its columns — otherwise the day a second owned event
    type or name type lands, a legitimate row halts the build.
    """
    key = load_manifest().tables[table].key
    unique = _unique_columns(table)

    if len(key) == 1:
        assert key[0] in unique, f"{table}: key {key} has no unique test"
    else:
        assert not (set(key) & unique), f"{table}: composite key {key} but unique on {unique}"
        assert (PROJECT_DIR / "tests" / f"{table}_key_unique.sql").exists(), table


# --- #498: each producer-owned slot names its overlay field --------------------

OVERLAY_SLOTS = {
    ("person", "name"),
    ("organization", "legal_name"),
    ("organization", "acronym"),
    ("organization", "parent_id"),
    ("organization", "dissolved_year"),
    ("assignment", "start_date"),
    ("assignment", "end_date"),
    ("assignment", "is_current"),
    ("assignment", "membership_type"),  # #671
    ("role", "title"),
}


def test_every_owned_slot_names_its_overlay_field():
    """A column the producer owns with no overlay field is one a curator cannot pin —
    a correction the #501 flip would revert without a word."""
    tables = load_manifest().tables
    slots = {(s.entity, f) for s in tables.values() for f in s.overlays.values()}

    assert slots == OVERLAY_SLOTS


@pytest.mark.parametrize("table", ["desired_person_names", "desired_entity_events"])
def test_an_owned_binding_without_an_overlay_field_fails_at_load(table):
    raw = _raw()
    raw["tables"][table].pop("overlay")

    with pytest.raises(ManifestError, match="overlay"):
        parse_manifest(raw)


@pytest.mark.parametrize("table", ["desired_people", "desired_person_merges"])
def test_an_overlay_field_on_an_entity_or_merge_table_fails_at_load(table):
    """Identity and merges are not values a curator pins; an overlay key there is a typo."""
    raw = _raw()
    raw["tables"][table]["overlay"] = "name"

    with pytest.raises(ManifestError, match="overlay"):
        parse_manifest(raw)


# --- #527: retraction by archive, identity creates, the dates binding ----------
# Parsed from production's manifest plus the two assignment tables the design
# names: step 2 teaches the loader the keys, the manifest adopts them in step 8.


def _with_assignments(**edits) -> dict:
    """Production's manifest plus the assignment tables, each optionally edited:
    ``edits[table]`` is applied as ``fn(table_dict)``."""
    raw = raw_with_assignments()
    for name, fn in edits.items():
        fn(raw["tables"][name])
    return raw


def test_archives_and_restores_default_to_a_threshold_of_zero():
    """Gated like creates (#490): nothing archives or restores until a run allows it."""
    thresholds = parse_manifest(_raw()).thresholds

    assert (thresholds.archives, thresholds.restores) == (0, 0)


def test_archives_and_restores_take_a_threshold_like_every_other_count():
    raw = _raw()
    raw["thresholds"] = {**raw["thresholds"], "archives": 5, "restores": 1}

    thresholds = parse_manifest(raw).thresholds

    assert (thresholds.archives, thresholds.restores) == (5, 1)


def test_an_entity_binding_carries_identity_unique_live_and_supersession():
    target = parse_manifest(_with_assignments()).tables["desired_role_assignments"].target

    person, role, start = (target.identity[c] for c in ASSIGNMENTS_IDENTITY)
    assert (person.column, person.entity) == ("person_id", "person")
    assert (role.column, role.entity) == ("role_id", "role")
    assert (start.column, start.entity) == ("start_date", None)
    assert target.unique_live == [Index(columns=["person_id", "role_id", "start_date"])]
    assert target.supersession == ["person_id", "role_id"]
    assert target.cascades == {
        "role_assignment_relationships": ["from_assignment_id", "to_assignment_id"]
    }


ASSIGNMENTS_IDENTITY = ("person_producer_id", "role_producer_id", "start_date")


def test_a_column_binding_carries_asserts_null_and_an_overlay_map():
    spec = parse_manifest(_with_assignments()).tables["desired_role_assignment_dates"]

    assert spec.target.asserts_null == ["end_date"]
    assert spec.overlays == {
        "start_date": "start_date",
        "end_date": "end_date",
        "is_current": "is_current",
    }


def test_a_string_overlay_names_the_field_of_every_owned_column():
    """The #498 form is unchanged: one field, pinning the table's one owned value."""
    tables = parse_manifest(_raw()).tables

    assert tables["desired_person_names"].overlays == {"name": "name"}
    assert tables["desired_organization_parents"].overlays == {"parent_pm_id": "parent_id"}
    assert tables["desired_people"].overlays == {}


def _drop(key: str):
    return lambda t: t["target"].pop(key)


def _set(path: tuple[str, ...], value):
    def edit(t: dict) -> None:
        node = t
        for step in path[:-1]:
            node = node[step]
        node[path[-1]] = value

    return edit


def _with_roles(**edits) -> dict:
    """The assignment manifest plus the role tables (#529), each optionally edited."""
    raw = raw_with_roles()
    for name, fn in edits.items():
        fn(raw["tables"][name])
    return raw


def test_the_role_tests_diff_the_bindings_manifest_yml_ships():
    """ROLE_TABLES is a fallback for a checkout that has not got the bindings yet,
    never a substitute for them. Everything below asserts what `raw_with_roles`
    loaded, so a manifest.yml whose `dependents` names the wrong table, or whose
    title index stopped folding, has to fail here rather than ship green."""
    production = yaml.safe_load(MANIFEST_PATH.read_text())["tables"]

    used = raw_with_roles()["tables"]

    assert [used[n] for n in ROLE_TABLES] == [production[n] for n in ROLE_TABLES]


def test_an_identity_column_can_be_looked_up_by_slug():
    """A role's type and district arrive as PM vocabulary slugs, not producer ids."""
    target = parse_manifest(_with_roles()).tables["desired_roles"].target

    role_type, org = target.identity["role_type"], target.identity["org_producer_id"]
    assert (role_type.column, role_type.entity) == ("role_type_id", None)
    assert role_type.lookup == Lookup(table="role_types", from_column="slug", to_column="id")
    assert (org.entity, org.lookup) == ("organization", None)


def test_unique_live_reads_as_the_indexes_a_row_could_collide_on():
    """#261 split role identity in two, by whether the role has a jurisdiction."""
    target = parse_manifest(_with_roles()).tables["desired_roles"].target

    assert target.unique_live == [
        Index(
            columns=["organization_id", "role_type_id", "jurisdiction_id", "qualifier"],
            when={"jurisdiction_id": "not_null"},
        ),
        Index(
            columns=["organization_id", "title"],
            fold={"title": "lower"},
            when={"jurisdiction_id": "null"},
        ),
    ]


def test_an_archiving_binding_names_what_must_not_be_left_behind():
    target = parse_manifest(_with_roles()).tables["desired_roles"].target

    assert target.dependents == {"role_assignments": ["role_id"]}


ROLE_REFUSALS = [
    # a lookup names the table and both of its columns
    (
        "desired_roles",
        _set(("target", "identity", "role_type"), {"column": "c", "lookup": {"table": "t"}}),
        "lookup",
    ),
    # a value resolves through the crosswalk or through a lookup, never both
    (
        "desired_roles",
        _set(
            ("target", "identity", "role_type"),
            {"column": "c", "entity": "role", "lookup": {"table": "t", "from": "f", "to": "i"}},
        ),
        "lookup",
    ),
    # a fold names a column of its own index; a condition names one a create writes
    ("desired_roles", _set(("target", "unique_live", 0, "when"), {"notes": "null"}), "notes"),
    ("desired_roles", _set(("target", "unique_live", 1, "fold"), {"qualifier": "lower"}), "fold"),
    ("desired_roles", _set(("target", "unique_live", 1, "fold"), {"title": "upper"}), "upper"),
    (
        "desired_roles",
        _set(("target", "unique_live", 0, "when"), {"jurisdiction_id": "set"}),
        "set",
    ),
    # an index column is still a column a create writes
    ("desired_roles", _set(("target", "unique_live", 0, "columns"), ["notes"]), "notes"),
    # a dependent table names the columns through which its rows point at the row
    ("desired_roles", _set(("target", "dependents"), {"role_assignments": []}), "dependents"),
    # only an archiving binding has anything to leave behind
    ("desired_role_titles", _set(("target", "dependents"), {"t": ["c"]}), "dependents"),
    ("desired_people", _set(("target", "dependents"), {"t": ["c"]}), "dependents"),
]


@pytest.mark.parametrize(("table", "edit", "named"), ROLE_REFUSALS)
def test_a_role_binding_the_applier_cannot_honour_fails_at_load(table, edit, named):
    with pytest.raises(ManifestError) as excinfo:
        parse_manifest(_with_roles(**{table: edit}))

    assert named in str(excinfo.value)


REFUSALS = [
    # retraction: archive is an entity policy, and it needs the index a restore checks
    ("desired_role_assignments", _drop("unique_live"), "unique_live"),
    ("desired_role_assignment_dates", _set(("retraction",), "archive"), "archive"),
    # entity-only keys
    (
        "desired_role_assignment_dates",
        _set(("target", "unique_live"), ["start_date"]),
        "unique_live",
    ),
    ("desired_role_assignment_dates", _set(("target", "identity"), {"a": "b"}), "identity"),
    ("desired_role_assignment_dates", _set(("target", "supersession"), ["x"]), "supersession"),
    ("desired_role_assignment_dates", _set(("target", "cascades"), {"t": ["c"]}), "cascades"),
    # a cascade names the columns through which its rows point at the archived one
    ("desired_role_assignments", _set(("target", "cascades"), {"t": []}), "cascades"),
    # the tuples are computed from what a create writes
    ("desired_role_assignments", _set(("target", "unique_live"), ["person_id", "notes"]), "notes"),
    ("desired_role_assignments", _set(("target", "supersession"), ["org_id"]), "org_id"),
    # an identity reference names its PM column, and nothing else unknown
    (
        "desired_role_assignments",
        _set(("target", "identity", "role_producer_id"), {"entity": "role"}),
        "column",
    ),
    (
        "desired_role_assignments",
        _set(("target", "identity", "role_producer_id"), {"column": "role_id", "kind": "role"}),
        "kind",
    ),
    # column-only, and only for a bound column
    ("desired_role_assignments", _set(("target", "asserts_null"), ["start_date"]), "asserts_null"),
    ("desired_role_assignment_dates", _set(("target", "asserts_null"), ["notes"]), "notes"),
    # an overlay map pins every owned column, and nothing it does not own
    ("desired_role_assignment_dates", _set(("overlay",), {"start_date": "start_date"}), "overlay"),
    (
        "desired_role_assignment_dates",
        _set(("overlay",), {"start_date": "s", "end_date": "e", "is_current": "c", "notes": "n"}),
        "overlay",
    ),
]


@pytest.mark.parametrize(("table", "edit", "named"), REFUSALS)
def test_a_binding_the_applier_cannot_honour_fails_at_load(table, edit, named):
    with pytest.raises(ManifestError, match=named):
        parse_manifest(_with_assignments(**{table: edit}))


def test_the_assignment_bindings_the_tests_diff_against_are_productions():
    """The unit tier parses `ASSIGNMENT_TABLES` beside production's tables; if the two
    drifted, every assignment test would be proving a manifest nobody runs."""
    production = load_manifest().tables
    fakes = parse_manifest({**_raw(), "tables": ASSIGNMENT_TABLES}).tables

    assert {n: production[n] for n in fakes} == fakes


def test_archives_and_restores_are_zero_in_productions_manifest():
    """#490: the first archiving run is #501's, allowed by a flag — never by the default."""
    thresholds = load_manifest().thresholds

    assert (thresholds.archives, thresholds.restores) == (0, 0)


# --- #592: links are locked, not pinned -----------------------------------------

LINEAGE = "desired_organization_lineage"


def test_the_lineage_binding_owns_the_three_link_types_and_their_year():
    spec = load_manifest().tables[LINEAGE]

    assert spec.key == ["producer_id", "event_type", "linked_pm_id"]
    assert spec.retraction == "archive"
    assert spec.owned_columns == ["event_year"]
    assert spec.overlays == {}  # `overlay: none` — the lock stands in for a pin
    assert spec.target.shape == "child"
    assert spec.target.key_columns == ["event_type", "linked_pm_id"]
    assert spec.target.constants == {
        "entity_type": "organization",
        "linked_entity_type": "organization",
    }


def test_the_lock_covers_exactly_the_types_the_applier_owns():
    """Admin cannot import the manifest (dbt), so the lock carries its own copy of the
    types; this holds the two together. A type the applier owns but the lock misses
    is one a curator edits and the next run reverts."""
    spec = load_manifest().tables[LINEAGE]

    assert set(spec.owned_event_types) == set(DATASET_OWNED_LINK_TYPES)


def test_overlay_none_on_a_binding_owning_an_unlocked_type_fails_at_load():
    raw = _raw()
    raw["tables"][LINEAGE]["owned_event_types"] = ["succeeded_by", "dissolved"]

    with pytest.raises(ManifestError, match="overlay none"):
        parse_manifest(raw)


def test_overlay_none_on_a_binding_owning_no_event_type_fails_at_load():
    raw = _raw()
    raw["tables"]["desired_person_names"]["overlay"] = "none"

    with pytest.raises(ManifestError, match="overlay none"):
        parse_manifest(raw)


def test_overlay_none_on_a_column_binding_fails_at_load():
    raw = _raw()
    raw["tables"]["desired_organization_parents"]["overlay"] = "none"

    with pytest.raises(ManifestError, match="overlay none"):
        parse_manifest(raw)


def test_a_child_archive_reaches_only_owned_event_types():
    """Archive on a child binding acts on the owned event types and nothing else:
    without them it would archive every unmatched row of the parent."""
    raw = _raw()
    raw["tables"][LINEAGE]["owned_event_types"] = []

    with pytest.raises(ManifestError, match="owned_event_types"):
        parse_manifest(raw)


def test_an_anchored_column_must_be_a_key_column():
    """`anchored` scopes absence by a key column; a non-key column scopes nothing."""
    raw = _raw()
    raw["tables"][LINEAGE]["target"]["anchored"] = ["event_year"]

    with pytest.raises(ManifestError, match="anchored"):
        parse_manifest(raw)


def test_a_child_archive_names_the_archived_column_it_sets():
    raw = _raw()
    raw["tables"][LINEAGE]["target"].pop("archived")

    with pytest.raises(ManifestError, match="archived"):
        parse_manifest(raw)


# --- #671: a child binding that owns its whole table ------------------------------

CAPACITY = "desired_role_capacity_periods"


def test_the_capacity_binding_owns_every_period_under_a_role():
    spec = load_manifest().tables[CAPACITY]

    assert spec.entity == "role"
    assert spec.key == ["producer_id", "valid_from"]
    assert spec.retraction == "archive"
    assert spec.owns_all_rows is True
    assert spec.owned_event_types == []
    assert spec.owned_columns == ["valid_to", "max_holders"]
    assert spec.overlays == {}  # `overlay: none` — a dataset-owned table, not a pin
    assert spec.target.shape == "child"
    assert spec.target.table == "role_capacity_periods"
    assert spec.target.key_columns == ["valid_from"]


def test_the_dataset_owned_tables_are_exactly_the_bindings_owning_all_rows():
    """Admin cannot import the manifest (dbt), so the lock carries its own copy."""
    owning = {s.target.table for s in load_manifest().tables.values() if s.owns_all_rows}

    assert owning == set(DATASET_OWNED_TABLES)


def test_owns_rows_takes_only_all():
    raw = _raw()
    raw["tables"][CAPACITY]["owns_rows"] = "some"

    with pytest.raises(ManifestError, match="owns_rows"):
        parse_manifest(raw)


@pytest.mark.parametrize("table", ["desired_role_assignment_dates", "desired_roles"])
def test_owns_rows_is_for_a_child_binding_only(table):
    raw = _raw()
    raw["tables"][table]["owns_rows"] = "all"

    with pytest.raises(ManifestError, match="owns_rows"):
        parse_manifest(raw)


def test_owns_rows_beside_owned_event_types_fails_at_load():
    """Either every row is the dataset's or only its types are — never both."""
    raw = _raw()
    raw["tables"][LINEAGE]["owns_rows"] = "all"

    with pytest.raises(ManifestError, match="owns_rows"):
        parse_manifest(raw)


def test_a_child_archive_without_owned_types_or_owns_rows_fails_at_load():
    raw = _raw()
    raw["tables"][CAPACITY].pop("owns_rows")

    with pytest.raises(ManifestError, match="owned_event_types"):
        parse_manifest(raw)


def test_overlay_none_on_a_table_no_dataset_owns_fails_at_load():
    """The lock is only as wide as DATASET_OWNED_TABLES: the admin enforces that list."""
    raw = _raw()
    raw["tables"][CAPACITY]["target"]["table"] = "role_assignment_relationships"

    with pytest.raises(ManifestError, match="overlay none"):
        parse_manifest(raw)


# --- #710: person identifiers are locked, presence only ---------------------------

IDENTIFIERS = "desired_person_identifiers"


def test_the_identifier_binding_asserts_presence_of_two_locked_types():
    spec = load_manifest().tables[IDENTIFIERS]

    assert spec.entity == "person"
    assert spec.key == ["producer_id", "identifier_type", "value"]
    assert spec.retraction == "none"  # absence says nothing; nothing is ever removed
    assert spec.owned_columns == []  # the key is the whole claim: no value to update
    assert spec.overlays == {}  # `overlay: none` — a lock, since a slot holds one value
    assert spec.target.shape == "child"
    assert spec.target.table == "identifiers"
    assert spec.target.parent == "entity_id"
    assert spec.target.match == "key"
    assert spec.target.key_columns == ["identifier_type", "value"]
    assert spec.target.exclusive is True
    assert spec.target.lookups == {
        "identifier_type": {"table": "entity_identifier_types", "from": "slug", "to": "id"}
    }


def test_the_identifier_lock_covers_exactly_the_types_the_applier_owns():
    """Admin cannot import the manifest (dbt), so the lock carries its own copy."""
    spec = load_manifest().tables[IDENTIFIERS]

    assert set(spec.owned_identifier_types) == set(DATASET_OWNED_IDENTIFIER_TYPES)


def test_the_mart_emits_only_the_types_the_lock_covers():
    """A type the mart emits outside the lock is one a curator edits and the next run
    re-inserts beside the edit; the accepted_values test holds the mart to the list."""
    with (PROJECT_DIR / "models" / "schema.yml").open() as f:
        model = next(m for m in yaml.safe_load(f)["models"] if m["name"] == IDENTIFIERS)
    column = next(c for c in model["columns"] if c["name"] == "identifier_type")
    (test,) = [t for t in column["tests"] if isinstance(t, dict) and "accepted_values" in t]

    assert set(test["accepted_values"]["arguments"]["values"]) == set(
        DATASET_OWNED_IDENTIFIER_TYPES
    )


def test_overlay_none_on_an_unlocked_identifier_type_fails_at_load():
    raw = _raw()
    raw["tables"][IDENTIFIERS]["owned_identifier_types"].append("person_wikidata")

    with pytest.raises(ManifestError, match="overlay none"):
        parse_manifest(raw)


def test_owned_identifier_types_bind_only_the_identifiers_table():
    raw = _raw()
    raw["tables"]["desired_person_names"]["owned_identifier_types"] = [
        "person_wa_legislature_roster"
    ]

    with pytest.raises(ManifestError, match="owned_identifier_types"):
        parse_manifest(raw)


def test_exclusive_is_for_a_child_binding_matched_by_key():
    raw = _raw()
    raw["tables"]["desired_person_names"]["target"]["exclusive"] = True

    with pytest.raises(ManifestError, match="exclusive"):
        parse_manifest(raw)


def test_exclusive_takes_a_boolean():
    raw = _raw()
    raw["tables"][IDENTIFIERS]["target"]["exclusive"] = "yes"

    with pytest.raises(ManifestError, match="exclusive"):
        parse_manifest(raw)


def test_an_exclusive_key_on_a_non_varchar_column_fails_at_load():
    """CR 1: the holder probe compares the key as text, in one join."""
    raw = _raw()
    raw["tables"][IDENTIFIERS]["types"]["value"] = "INTEGER"

    with pytest.raises(ManifestError, match="exclusive"):
        parse_manifest(raw)


# --- #998: a moved key re-keys its row ------------------------------------------


def test_the_assignment_binding_re_keys_on_its_supersession_tuple_and_dates():
    target = load_manifest().tables["desired_role_assignments"].target

    assert target.rekey is not None
    assert target.rekey.window == ("start_date", "end_date")
    assert target.supersession == ["person_id", "role_id"]


def test_no_other_binding_re_keys():
    """Other datasets' identity rules are out of scope (#998)."""
    rekeying = [n for n, s in load_manifest().tables.items() if s.target.rekey is not None]

    assert rekeying == ["desired_role_assignments"]


def test_rekeys_default_to_a_threshold_of_zero():
    """A re-key rewrites identity: gated like archives, nothing re-keys until a run allows it."""
    assert parse_manifest(_raw()).thresholds.rekeys == 0
    assert load_manifest().thresholds.rekeys == 0


def test_a_rekeys_threshold_is_read_from_the_manifest():
    raw = _raw()
    raw["thresholds"] = {**raw["thresholds"], "rekeys": 68}

    assert parse_manifest(raw).thresholds.rekeys == 68


REKEY_REFUSALS = [
    # the matching tuple is the supersession tuple: without one, nothing pairs
    ("desired_role_assignments", _drop("supersession"), "supersession"),
    # the window is two PM columns, from and to
    (
        "desired_role_assignments",
        _set(("target", "rekey"), {"window": ["start_date"]}),
        "window",
    ),
    ("desired_role_assignments", _set(("target", "rekey"), {"windw": ["a", "b"]}), "windw"),
    # CR 1: from and to are two columns; one named twice would read only the start
    (
        "desired_role_assignments",
        _set(("target", "rekey"), {"window": ["start_date", "start_date"]}),
        "two different",
    ),
    # a window column some binding of the table must supply
    (
        "desired_role_assignments",
        _set(("target", "rekey"), {"window": ["start_date", "ended_on"]}),
        "ended_on",
    ),
    # entity-only
    (
        "desired_role_assignment_dates",
        _set(("target", "rekey"), {"window": ["start_date", "end_date"]}),
        "rekey",
    ),
]


@pytest.mark.parametrize(("table", "edit", "named"), REKEY_REFUSALS)
def test_a_rekey_the_applier_cannot_honour_fails_at_load(table, edit, named):
    with pytest.raises(ManifestError, match=named):
        parse_manifest(_with_assignments(**{table: edit}))


# --- #1099: usa-wa's `active`, taken at create and never after ------------------


def test_an_organizations_active_is_written_at_create_and_owned_by_no_binding():
    """`identity` is written once, by the INSERT. Bound or owned anywhere else, the flag
    would be diffed on every anchored org, and #592 left it PM's."""
    tables = load_manifest().tables
    orgs = tables["desired_organizations"]

    assert {d: i.column for d, i in orgs.target.identity.items()} == {"active": "active"}
    for name, spec in tables.items():
        if spec.target.table == "organizations":
            assert "active" not in spec.owned_columns, name
            assert "active" not in spec.target.columns.values(), name

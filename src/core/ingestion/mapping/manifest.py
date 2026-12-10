"""The ownership manifest, typed (#497 step 6; v2 in #499 step 1).

`manifest.yml` is the contract between the mapping models and the applier:
per desired-state table, what the producer claims (`key`, `retraction`,
`owned_columns`, `owned_event_types`), the type of every column it exports
(`types`, #569) and — v2 — how a row binds to a PM table (`target`). The
applier interprets four binding shapes and nothing else:

    entity   a row in an entity table (people, organizations, role_assignments):
             identity, create, and retraction — reported, or (#527) archived,
             with `identity` naming what a create writes, `unique_live` the
             partial index a create or restore must not collide on, and
             `supersession` the tuple an archive is paired on in the report
    column   owned columns on that entity row (organizations.parent_id; the
             assignment dates, where `asserts_null` makes a null clear a value)
    child    a keyed child row of the entity (names, acronyms, events), matched
             by `any_then_canonical` or `key`
    merge    a producer tombstone: re-point the loser's PM row at the survivor's.
             Acted on only when the binding names a merge `primitive` (#514,
             persons); an unbound merge table is report-only (#520, orgs)

The loader is typed and strict so a binding missing what its shape needs
fails here, at load, rather than at 09:30 in the nightly chain.
"""

from dataclasses import dataclass, field
from pathlib import Path

import yaml

from src.core.dataset_ownership import (
    DATASET_OWNED_IDENTIFIER_TYPES,
    DATASET_OWNED_LINK_TYPES,
    DATASET_OWNED_TABLES,
)

__all__ = [
    "MANIFEST_PATH",
    "MATCHES",
    "MERGE_PRIMITIVES",
    "OVERLAY_LOCKED",
    "OVERLAY_SHAPES",
    "RETRACTIONS",
    "SHAPES",
    "TYPES",
    "Identity",
    "Index",
    "Lookup",
    "Manifest",
    "ManifestError",
    "Rekey",
    "TableSpec",
    "Target",
    "Thresholds",
    "load_manifest",
    "parse_manifest",
    "window_sources",
]

MANIFEST_PATH = Path(__file__).resolve().parent / "manifest.yml"
SHAPES = ("entity", "column", "child", "merge")
MATCHES = ("any_then_canonical", "key")
RETRACTIONS = ("none", "report", "archive")
# The duckdb types a desired-state column may carry (#569): the marts' declared
# output, which the build is held to from an empty store and a populated one.
TYPES = ("VARCHAR", "INTEGER", "DATE", "BOOLEAN")
# The merge primitives a `merge` binding may name — each is a core merge function
# the applier's registry (`applier_merge.MERGE_PRIMITIVES`) knows how to call.
MERGE_PRIMITIVES = ("person",)
_THRESHOLD_KEYS = (
    "creates",
    "merges",
    "conflicts",
    "stale",
    "archives",
    "restores",
    "rekeys",
    "updates",
)
# The keys only an entity binding carries (#527), and the one only a column
# binding does — each is refused on any other shape rather than ignored.
_ENTITY_KEYS = ("identity", "unique_live", "supersession", "cascades", "dependents", "rekey")
_REKEY_KEYS = ("window",)
_IDENTITY_KEYS = ("column", "entity", "lookup")
_LOOKUP_KEYS = ("table", "from", "to")
# One `unique_live` entry (#529): the columns, an optional per-column fold and the
# condition of the index's own partial predicate.
_INDEX_KEYS = ("columns", "when", "fold")
_WHENS = ("null", "not_null")
_FOLDS = ("lower",)


class ManifestError(ValueError):
    """The manifest does not say what the applier needs it to say."""


@dataclass(frozen=True)
class Thresholds:
    """Counts an `--execute` refuses to exceed; ``None`` is unlimited."""

    creates: int = 0
    merges: int = 0
    conflicts: int = 0
    stale: int = 0
    archives: int = 0  # #527: gated like creates — the first run is #501's to size
    restores: int = 0
    rekeys: int = 0  # #998: a re-key rewrites identity — gated like archives
    updates: int | None = None


@dataclass(frozen=True)
class Lookup:
    """A PM vocabulary table an identity value is read from (#529): the value is
    matched on ``from_column`` and the create writes the row's ``to_column``."""

    table: str
    from_column: str
    to_column: str


@dataclass(frozen=True)
class Identity:
    """One column an entity create writes (#527), once and never again.

    A plain desired column is copied as it is; a reference (``entity`` set) is a
    producer id of that kind, resolved to its PM id from the live crosswalk or to
    the id this run mints for it; a ``lookup`` (#529) is a PM vocabulary slug,
    resolved through the table it names.
    """

    column: str  # the PM column
    entity: str | None = None
    lookup: Lookup | None = None


@dataclass(frozen=True)
class Index:
    """A partial identity index a create, restore or move must not collide on (#529).

    ``when`` is the index's own predicate — a PM column that must be ``null`` or
    ``not_null`` for the index to cover a row — and ``fold`` names the columns it
    indexes through an expression (``lower``). A table with one plain index writes
    `unique_live` as a list of column names and neither key applies.
    """

    columns: list[str]
    fold: dict[str, str] = field(default_factory=dict)  # PM column → "lower"
    when: dict[str, str] = field(default_factory=dict)  # PM column → "null" | "not_null"


@dataclass(frozen=True)
class Rekey:
    """#998: an absent key whose row a published key 1:1 continues moves, not archives.

    The match is the binding's `supersession` tuple plus overlapping ``window``s:
    the PM columns, from and to, of the span a key names. The published value of
    each comes from the binding of the same table that writes it.
    """

    window: tuple[str, str]


@dataclass(frozen=True)
class Target:
    """How one desired-state table binds to a PM table."""

    shape: str
    table: str | None = None
    parent: str | None = None
    columns: dict[str, str] = field(default_factory=dict)  # desired column → PM column
    match: str | None = None
    type_column: str | None = None  # any_then_canonical: rows "of the type" share it
    canonical: str | None = None  # any_then_canonical: the boolean PM column
    key_columns: list[str] = field(default_factory=list)  # key: desired columns of the match
    constants: dict[str, object] = field(default_factory=dict)  # PM column → literal
    lookups: dict[str, dict[str, str]] = field(default_factory=dict)  # desired col → table/from/to
    insert_defaults: dict[str, object] = field(default_factory=dict)  # PM column → literal
    archived: str | None = None  # key: match among rows where this is null
    # key (#592): key columns naming a row of the binding's entity. A PM row whose
    # value is out of scope is not the producer's: absence never reaches it
    anchored: list[str] = field(default_factory=list)
    hint_on_create: bool = False
    # key (#710): a key no other parent may hold — a value already on another PM
    # row is a conflict, never a second holder resolve_entity cannot choose between
    exclusive: bool = False
    primitive: str | None = None  # merge: the core merge it acts through; None = report-only
    # entity (#527): desired column → what a create writes; the PM columns of the
    # partial index a create or restore must not collide on; the columns an
    # archive is paired on with the spans still published (triage, report-only)
    identity: dict[str, Identity] = field(default_factory=dict)
    unique_live: list[Index] = field(default_factory=list)
    supersession: list[str] = field(default_factory=list)
    # entity (#527): tables whose rows the database archives with an archived row
    # (a trigger does it), each with the columns that point at it — previewed in
    # an archive's effects, since a restore does not bring them back
    cascades: dict[str, list[str]] = field(default_factory=dict)
    # entity (#529): tables whose live rows would be left naming an archived row —
    # each with the columns that name it. An archive that would strand one is a
    # conflict, never a write
    dependents: dict[str, list[str]] = field(default_factory=dict)
    # column (#527): desired columns whose null is a value — "clear it" — rather
    # than silence (CR 5's default)
    asserts_null: list[str] = field(default_factory=list)
    # entity (#998): a dropped key 1:1 continued by a published one re-keys its row
    rekey: Rekey | None = None


@dataclass(frozen=True)
class TableSpec:
    """One desired-state table's claim and binding."""

    name: str
    entity: str
    key: list[str]
    pm_key: str
    retraction: str
    owned_columns: list[str]
    target: Target
    # #569: every exported column → its duckdb type (`TYPES`). Declared, because
    # duckdb types a bare NULL as INTEGER and the applier would never know.
    types: dict[str, str]
    owned_event_types: list[str] = field(default_factory=list)
    # #498: the curation_overlay field that pins each owned column — the pair is
    # (entity, field). Required where a value is owned (column, child). Written
    # as one field for a table owning one value, or (#527) as a map, owned
    # column → field, where one binding owns several.
    overlays: dict[str, str] = field(default_factory=dict)
    # #671: `owns_rows: all` — every live row of the child table under an in-scope
    # parent is the producer's, so absence reaches all of them, not a type's
    owns_all_rows: bool = False
    # #710: the identifier types a child binding of `identifiers` asserts — the
    # lock's scope, held to `DATASET_OWNED_IDENTIFIER_TYPES`
    owned_identifier_types: list[str] = field(default_factory=list)


# The shapes that carry a producer-owned value a curator can pin (#498).
OVERLAY_SHAPES = ("column", "child")
# #592: the overlay a binding names when its values are locked rather than
# pinned — a child binding owning only `DATASET_OWNED_LINK_TYPES`, (#671) one
# owning every row of a table in `DATASET_OWNED_TABLES`, or (#710) one asserting
# only `DATASET_OWNED_IDENTIFIER_TYPES`.
OVERLAY_LOCKED = "none"
# #671: the one value `owns_rows` takes.
OWNS_ALL_ROWS = "all"


@dataclass(frozen=True)
class Manifest:
    """The whole contract."""

    version: int
    tables: dict[str, TableSpec]
    thresholds: Thresholds
    streak: int


def _require(mapping: dict, key: str, where: str) -> object:
    if key not in mapping:
        raise ManifestError(f"{where}: {key} is required")
    return mapping[key]


def _identity(where: str, raw: object) -> dict[str, Identity]:
    if not isinstance(raw, dict):
        raise ManifestError(f"{where}: identity must map desired columns to what a create writes")
    out: dict[str, Identity] = {}
    for col, value in raw.items():
        if isinstance(value, str):
            out[col] = Identity(column=value)
            continue
        if not isinstance(value, dict) or "column" not in value:
            raise ManifestError(f"{where}: identity {col!r} names no PM column")
        unknown = set(value) - set(_IDENTITY_KEYS)
        if unknown:
            raise ManifestError(f"{where}: identity {col!r} has unknown key(s) {sorted(unknown)}")
        if "entity" in value and "lookup" in value:
            raise ManifestError(
                f"{where}: identity {col!r} resolves through the crosswalk or through a"
                " lookup, never both"
            )
        out[col] = Identity(
            column=str(value["column"]),
            entity=value.get("entity"),
            lookup=_lookup(where, col, value["lookup"]) if "lookup" in value else None,
        )
    return out


def _lookup(where: str, col: str, raw: object) -> Lookup:
    if not isinstance(raw, dict) or set(raw) != set(_LOOKUP_KEYS):
        raise ManifestError(
            f"{where}: identity {col!r} lookup names {', '.join(_LOOKUP_KEYS)} and nothing else"
        )
    return Lookup(table=str(raw["table"]), from_column=str(raw["from"]), to_column=str(raw["to"]))


def _indexes(where: str, raw: object) -> list[Index]:
    """`unique_live`: a list of PM column names, or of index specs (#529)."""
    if not isinstance(raw, list):
        raise ManifestError(f"{where}: unique_live lists the index columns, or the indexes")
    if all(isinstance(entry, str) for entry in raw):
        return [Index(columns=[str(c) for c in raw])] if raw else []
    out: list[Index] = []
    for entry in raw:
        if not isinstance(entry, dict) or "columns" not in entry:
            raise ManifestError(f"{where}: unique_live index {entry!r} names no columns")
        unknown = set(entry) - set(_INDEX_KEYS)
        if unknown:
            raise ManifestError(f"{where}: unique_live index has unknown key(s) {sorted(unknown)}")
        columns = [str(c) for c in entry["columns"]]
        index = Index(
            columns=columns,
            fold={str(k): str(v) for k, v in (entry.get("fold") or {}).items()},
            # YAML's bare `null` parses to None, which is what it means here.
            when={
                str(k): "null" if v is None else str(v)
                for k, v in (entry.get("when") or {}).items()
            },
        )
        for col, how in index.fold.items():
            if col not in columns:
                raise ManifestError(f"{where}: fold {col!r} is not a column of its index")
            if how not in _FOLDS:
                raise ManifestError(f"{where}: fold {how!r} is not one of {', '.join(_FOLDS)}")
        for state in index.when.values():
            if state not in _WHENS:
                raise ManifestError(f"{where}: when {state!r} is not one of {', '.join(_WHENS)}")
        out.append(index)
    return out


def _rekey(where: str, raw: object) -> Rekey:
    if not isinstance(raw, dict):
        raise ManifestError(f"{where}: rekey must be a mapping with a window")
    unknown = set(raw) - set(_REKEY_KEYS)
    if unknown:
        raise ManifestError(f"{where}: rekey: unknown key(s) {sorted(unknown)}")
    window = raw.get("window")
    if (
        not isinstance(window, list)
        or len(window) != 2
        or not all(isinstance(c, str) for c in window)
    ):
        raise ManifestError(f"{where}: rekey window names two PM columns, from and to")
    if window[0] == window[1]:
        raise ManifestError(
            f"{where}: rekey window names two different columns, not {window[0]!r} twice"
        )
    return Rekey(window=(window[0], window[1]))


def _target(name: str, raw: object) -> Target:
    where = f"{name}: target"
    if not isinstance(raw, dict):
        raise ManifestError(f"{name}: target is required")
    shape = raw.get("shape")
    if shape not in SHAPES:
        raise ManifestError(f"{where}: unknown shape {shape!r} (one of {', '.join(SHAPES)})")
    if shape != "entity":
        for key in _ENTITY_KEYS:
            if key in raw:
                raise ManifestError(f"{where}: only an entity binding names {key}, not {shape}")
    if shape != "column" and "asserts_null" in raw:
        raise ManifestError(f"{where}: only a column binding names asserts_null, not {shape}")
    exclusive = raw.get("exclusive", False)
    if not isinstance(exclusive, bool):
        raise ManifestError(f"{where}: exclusive takes true or false, not {exclusive!r}")
    if exclusive and (shape != "child" or raw.get("match") != "key"):
        raise ManifestError(f"{where}: exclusive is for a child binding matched by key")
    target = Target(
        shape=shape,
        table=raw.get("table"),
        parent=raw.get("parent"),
        columns=dict(raw.get("columns") or {}),
        match=raw.get("match"),
        type_column=raw.get("type_column"),
        canonical=raw.get("canonical"),
        anchored=list(raw.get("anchored") or []),
        key_columns=list(raw.get("key_columns") or []),
        constants=dict(raw.get("constants") or {}),
        lookups={k: dict(v) for k, v in (raw.get("lookups") or {}).items()},
        insert_defaults=dict(raw.get("insert_defaults") or {}),
        archived=raw.get("archived"),
        hint_on_create=bool(raw.get("hint_on_create", False)),
        exclusive=exclusive,
        primitive=raw.get("primitive"),
        identity=_identity(where, raw["identity"]) if "identity" in raw else {},
        unique_live=_indexes(where, raw.get("unique_live") or []),
        supersession=list(raw.get("supersession") or []),
        cascades={t: list(cols or []) for t, cols in (raw.get("cascades") or {}).items()},
        dependents={t: list(cols or []) for t, cols in (raw.get("dependents") or {}).items()},
        asserts_null=list(raw.get("asserts_null") or []),
        rekey=_rekey(where, raw["rekey"]) if "rekey" in raw else None,
    )
    # The tuples are computed from what a create writes, so each names one of its
    # columns — a column the create never writes could not be checked at all.
    written = {i.column for i in target.identity.values()}
    for index in target.unique_live:
        # `when` is the index's own predicate, so it names any column a create
        # writes — not only the columns the index keys on.
        for col in index.when:
            if col not in written:
                raise ManifestError(f"{where}: when column {col!r} is not an identity column")
        for col in index.columns:
            if col not in written:
                raise ManifestError(
                    f"{where}: unique_live column {col!r} is not an identity column"
                )
    for col in target.supersession:
        if col not in written:
            raise ManifestError(f"{where}: supersession column {col!r} is not an identity column")
    if target.rekey is not None and not target.supersession:
        raise ManifestError(f"{where}: rekey matches on the supersession tuple; name one")
    for table, cols in target.cascades.items():
        if not cols:
            raise ManifestError(f"{where}: cascades {table!r} names no column pointing at the row")
    for table, cols in target.dependents.items():
        if not cols:
            raise ManifestError(f"{where}: dependents {table!r} names no column naming the row")
    for col in target.asserts_null:
        if col not in target.columns:
            raise ManifestError(f"{where}: asserts_null column {col!r} is not in target.columns")
    if target.primitive is not None:
        if shape != "merge":
            raise ManifestError(f"{where}: only a merge binding names a primitive, not {shape}")
        if target.primitive not in MERGE_PRIMITIVES:
            raise ManifestError(
                f"{where}: unknown primitive {target.primitive!r}"
                f" (one of {', '.join(MERGE_PRIMITIVES)})"
            )
        if not target.table:
            raise ManifestError(f"{where}: a merge with a primitive requires target.table")
    if shape in ("entity", "column", "child") and not target.table:
        raise ManifestError(f"{where}: shape {shape} requires target.table")
    if shape in ("column", "child") and not target.columns:
        raise ManifestError(f"{where}: shape {shape} requires target.columns")
    if shape == "child":
        if not target.parent:
            raise ManifestError(f"{where}: shape child requires target.parent")
        if target.match not in MATCHES:
            raise ManifestError(
                f"{where}: unknown match {target.match!r} (one of {', '.join(MATCHES)})"
            )
        if target.match == "any_then_canonical" and not target.canonical:
            raise ManifestError(f"{where}: match any_then_canonical requires target.canonical")
        if target.match == "key" and not target.key_columns:
            raise ManifestError(f"{where}: match key requires target.key_columns")
        for col in target.key_columns:
            if col not in target.columns:
                raise ManifestError(f"{where}: key column {col!r} is not in target.columns")
    for col in target.anchored:
        if col not in target.key_columns:
            raise ManifestError(f"{where}: anchored column {col!r} is not a key column")
    for col, lookup in target.lookups.items():
        if col not in target.columns:
            raise ManifestError(f"{where}: lookup {col!r} is not in target.columns")
        for k in ("table", "from", "to"):
            if k not in lookup:
                raise ManifestError(f"{where}: lookup {col!r} needs {k}")
    return target


def _types(name: str, raw: object, required: list[str]) -> dict[str, str]:
    """A table's column → type map: every type in `TYPES`, every key and owned column typed."""
    if not isinstance(raw, dict) or not raw:
        raise ManifestError(f"{name}: types must map each column to its duckdb type")
    types = {str(col): str(typ) for col, typ in raw.items()}
    for col, typ in types.items():
        if typ not in TYPES:
            raise ManifestError(f"{name}: {col} has type {typ!r}, not one of {', '.join(TYPES)}")
    for col in required:
        if col not in types:
            raise ManifestError(f"{name}: key/owned column {col} has no declared type")
    return types


def _table(name: str, raw: object) -> TableSpec:
    if not isinstance(raw, dict):
        raise ManifestError(f"{name}: a mapping is required")
    retraction = _require(raw, "retraction", name)
    if retraction not in RETRACTIONS:
        raise ManifestError(f"{name}: unknown retraction {retraction!r}")
    key = list(_require(raw, "key", name))
    if not key:
        raise ManifestError(f"{name}: key must name at least one column")
    target = _target(name, raw.get("target"))
    if retraction != "archive" and target.dependents:
        raise ManifestError(
            f"{name}: only an archiving binding names dependents — nothing else leaves a row behind"
        )
    owned_event_types = [str(t) for t in raw.get("owned_event_types") or []]
    owned_identifier_types = [str(t) for t in raw.get("owned_identifier_types") or []]
    if owned_identifier_types and (target.shape != "child" or target.table != "identifiers"):
        raise ManifestError(
            f"{name}: owned_identifier_types is for a child binding of the identifiers table"
        )
    owns_all_rows = _owns_rows(name, raw, target, owned_event_types)
    if retraction == "archive" and target.shape == "child":
        # #592: a child archive acts on the owned event types and nothing else —
        # without them it would reach every unmatched row of the parent — unless
        # (#671) the table is the producer's outright. It sets the column its
        # match already reads past.
        if target.match != "key" or not (owned_event_types or owns_all_rows):
            raise ManifestError(
                f"{name}: a child binding archives only its owned_event_types, or every"
                " row under owns_rows: all, matched by key"
            )
        if not target.archived:
            raise ManifestError(f"{name}: a child archive names the archived column it sets")
    elif retraction == "archive":
        # Archiving is an entity's policy (#527), and its restore is fallible on a
        # partial identity index (#424) — so the index is named, or nothing checks it.
        if target.shape != "entity":
            raise ManifestError(f"{name}: retraction archive is for an entity or child binding")
        if not target.unique_live:
            raise ManifestError(
                f"{name}: retraction archive names unique_live — a restore must be checked"
                " against the partial index it could collide on (#424)"
            )
    owned = list(_require(raw, "owned_columns", name))
    types = _types(name, _require(raw, "types", name), [*key, *owned])
    if target.exclusive and any(types.get(c) != "VARCHAR" for c in target.key_columns):
        # #710 CR 1: the holder probe compares the key as text, in one join.
        raise ManifestError(f"{name}: an exclusive key's columns are VARCHAR")
    overlay = raw.get("overlay")
    if target.shape in OVERLAY_SHAPES and not overlay:
        raise ManifestError(
            f"{name}: a {target.shape} binding owns a value, so it names its overlay field"
            " — without one a curator's correction cannot be pinned (#498)"
        )
    if target.shape not in OVERLAY_SHAPES and overlay is not None:
        raise ManifestError(f"{name}: an overlay field on a {target.shape} table pins nothing")
    if overlay == OVERLAY_LOCKED:
        # #592: a link is locked, not pinned — every PM write door refuses it —
        # which holds only for the types the lock knows; #671: or for a table the
        # dataset owns outright, which no PM write door touches.
        locked_links = bool(owned_event_types) and set(owned_event_types) <= (
            DATASET_OWNED_LINK_TYPES
        )
        locked_table = owns_all_rows and target.table in DATASET_OWNED_TABLES
        # #710: identifiers are presence only — an admin edit or delete of one
        # would be re-inserted, so the lock refuses both.
        locked_identifiers = bool(owned_identifier_types) and set(owned_identifier_types) <= (
            DATASET_OWNED_IDENTIFIER_TYPES
        )
        if target.shape != "child" or not (locked_links or locked_table or locked_identifiers):
            raise ManifestError(
                f"{name}: overlay none is for a child binding owning only the locked link"
                f" types {sorted(DATASET_OWNED_LINK_TYPES)}, every row of a table in"
                f" {sorted(DATASET_OWNED_TABLES)}, or only the locked identifier types"
                f" {sorted(DATASET_OWNED_IDENTIFIER_TYPES)}"
            )
        overlays: dict[str, str] = {}
    elif isinstance(overlay, dict):
        if set(overlay) != set(owned):
            raise ManifestError(
                f"{name}: an overlay map pins exactly the owned columns {sorted(owned)},"
                f" not {sorted(overlay)}"
            )
        overlays = {col: str(field_) for col, field_ in overlay.items()}
    elif overlay is not None:
        overlays = {col: str(overlay) for col in owned}
    else:
        overlays = {}
    return TableSpec(
        name=name,
        entity=str(_require(raw, "entity", name)),
        key=key,
        pm_key=str(_require(raw, "pm_key", name)),
        retraction=str(retraction),
        owned_columns=owned,
        owned_event_types=owned_event_types,
        target=target,
        types=types,
        overlays=overlays,
        owns_all_rows=owns_all_rows,
        owned_identifier_types=owned_identifier_types,
    )


def _owns_rows(name: str, raw: dict, target: Target, owned_event_types: list[str]) -> bool:
    """`owns_rows: all` (#671): a child binding owning its whole table, matched by key."""
    owns = raw.get("owns_rows")
    if owns is None:
        return False
    if owns != OWNS_ALL_ROWS:
        raise ManifestError(f"{name}: owns_rows takes only {OWNS_ALL_ROWS!r}, not {owns!r}")
    if target.shape != "child" or target.match != "key":
        raise ManifestError(f"{name}: owns_rows is for a child binding matched by key")
    if owned_event_types:
        raise ManifestError(
            f"{name}: owns_rows all and owned_event_types cannot both bound one binding's absence"
        )
    return True


def _thresholds(raw: object) -> Thresholds:
    if raw is None:
        return Thresholds()
    if not isinstance(raw, dict):
        raise ManifestError("thresholds: a mapping is required")
    unknown = set(raw) - set(_THRESHOLD_KEYS)
    if unknown:
        raise ManifestError(f"thresholds: unknown key(s) {sorted(unknown)}")
    values = {}
    for k in _THRESHOLD_KEYS:
        v = raw.get(k, None if k == "updates" else 0)
        if v is not None and (not isinstance(v, int) or isinstance(v, bool) or v < 0):
            raise ManifestError(f"thresholds.{k}: a non-negative integer or null is required")
        values[k] = v
    return Thresholds(**values)


def parse_manifest(raw: dict) -> Manifest:
    """Validate a loaded YAML document into a `Manifest`; raise `ManifestError` otherwise."""
    if not isinstance(raw, dict):
        raise ManifestError("the manifest must be a mapping")
    version = raw.get("version")
    if version != 2:
        raise ManifestError(f"version 2 is required, found {version!r}")
    tables_raw = raw.get("tables")
    if not isinstance(tables_raw, dict) or not tables_raw:
        raise ManifestError("tables: at least one table is required")
    streak = raw.get("streak", 3)
    if not isinstance(streak, int) or isinstance(streak, bool) or streak < 1:
        raise ManifestError("streak: a positive integer is required")
    tables = {name: _table(name, spec) for name, spec in tables_raw.items()}
    _check_rekeys(tables)
    return Manifest(
        version=version,
        tables=tables,
        thresholds=_thresholds(raw.get("thresholds")),
        streak=streak,
    )


def window_sources(tables: dict[str, TableSpec], spec: TableSpec) -> dict[str, list[tuple]]:
    """#998: per `rekey` window column, where a published row's value is read —
    ``(table, desired column)`` pairs, the column bindings of the same PM table
    first (the value's owner), then the entity's own identity."""
    out: dict[str, list[tuple]] = {}
    for col in spec.target.rekey.window if spec.target.rekey else ():
        found = [
            (name, desired)
            for name, other in tables.items()
            if other.target.shape == "column"
            and other.entity == spec.entity
            and other.target.table == spec.target.table
            for desired, pm in other.target.columns.items()
            if pm == col
        ]
        found += [
            (spec.name, desired)
            for desired, ident in spec.target.identity.items()
            if ident.column == col and ident.entity is None and ident.lookup is None
        ]
        out[col] = found
    return out


def _check_rekeys(tables: dict[str, TableSpec]) -> None:
    """Every `rekey` window column is one a binding of the same table supplies."""
    for name, spec in tables.items():
        if spec.target.rekey is not None and spec.retraction != "archive":
            raise ManifestError(f"{name}: rekey replaces an archive; it needs retraction: archive")
        for col, sources in window_sources(tables, spec).items():
            if not sources:
                raise ManifestError(
                    f"{name}: target: rekey window column {col!r} is written by no binding"
                    f" of {spec.target.table}"
                )


def load_manifest(path: Path | str = MANIFEST_PATH) -> Manifest:
    """Load and validate the manifest — the contract #499 reads."""
    with Path(path).open() as f:
        return parse_manifest(yaml.safe_load(f))

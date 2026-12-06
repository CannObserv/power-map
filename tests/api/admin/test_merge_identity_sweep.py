"""AST ratchets for the rules #467 and #514 established, with no allowlist.

The org-merge regression was not a typo — it was one of two near-identical blocks
drifting from the primitive its siblings used, in a file nobody re-reads. Both
rules below are cheap to state and impossible to notice by eye across five merge
paths, so they are enforced structurally instead:

1. **Identity ratchet.** No merge path may `INSERT INTO role_assignments`.
   Migrating a tenure is a re-point (`UPDATE ... SET role_id` / `SET person_id`);
   an INSERT there is by definition a reminted ULID, which silently breaks every
   `pm_assignment_id` anchor a producer holds.
2. **Tombstone ratchet.** Any admin module — or merge module outside the admin
   tree, like the core person merge — that hard-deletes a `role` or a
   `role_assignment` must also emit a tombstone. Without a `deleted_entities`
   row the id just 404s, where it should answer `410` + `merged_into` (#607).
3. **Overlay ratchet (#514).** Wherever a merge path tombstones a loser, it
   re-homes the loser's `curation_overlay` rows too. The overlay is keyed on an
   id with no FK, and an override left on a merged-away id stops applying
   without a word — the mapping layer joins it on the surviving pm_id. (The
   ratchet was anchored on the subscription mirror until that retired, #502.)
4. **Event ratchet (#611).** Wherever a merge path hard-deletes a person or an
   org, it re-homes the events naming the loser first. ``entity_events`` names
   an entity as owner and as link target, neither with an FK, so a merge that
   skips the step leaves both kinds of row naming a deleted id.
5. **Anchor ratchet (#919).** Wherever a merge path tombstones a loser, it
   re-points the producer anchors naming it (`repoint_anchors`). The applier
   reads the live crosswalk, not the tombstones, so an anchor left on a deleted
   id reads `stale` in every dry run after and blocks every `--execute`.
6. **Embedding ratchet (#979).** Wherever a merge path hard-deletes a person, it
   moves the loser's voice embeddings first (`rehome_person_embeddings`). Every
   `person_embeddings_<model>` table cascades on `people`, so a merge that skips
   the step deletes the surviving person's voice with the duplicate.
7. **Scripts fold through the primitives (#919).** No operational script
   hard-deletes a person, org, role or assignment itself: it calls a merge
   primitive, which owes every step above, or the hard delete's ancillary sweep.
"""

import ast
import re
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parents[3]
SRC_DIR = REPO_DIR / "src"
SCRIPTS_DIR = REPO_DIR / "scripts"
ADMIN_DIR = SRC_DIR / "api" / "admin"

#: Every path that folds one entity into another, relative to `src/`. Named
#: explicitly: a new merge module is a deliberate addition and should be added
#: here consciously. The person merge primitive moved to core for the applier
#: (#514); its admin module stays listed because it still hosts the merge routes.
MERGE_MODULES = (
    "api/admin/orgs_merge.py",
    "api/admin/people_merge.py",
    "api/admin/orgs_roles.py",
    "core/person_merge.py",
    "core/role_merge.py",
)

#: Modules the tombstone ratchet reads: every admin module, plus the merge
#: modules that live outside it — a primitive moved out of the admin tree must
#: not move out of the ratchet with it.
TOMBSTONE_SCOPE = sorted({*ADMIN_DIR.glob("*.py"), *(SRC_DIR / name for name in MERGE_MODULES)})

DELETE_LITERALS = ("DELETE FROM roles", "DELETE FROM role_assignments")
TOMBSTONE_MARKERS = ("record_merge_tombstones", "deleted_entities")


def _string_constants(path: Path) -> list[str]:
    """Every string literal in the module, including implicitly concatenated SQL."""
    tree = ast.parse(path.read_text())
    return [
        n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
    ]


def test_merge_modules_exist():
    """Guards the ratchets below against silently passing on a renamed file."""
    for name in MERGE_MODULES:
        assert (SRC_DIR / name).is_file(), f"{name} moved — update MERGE_MODULES"


def test_no_merge_path_inserts_a_role_assignment():
    """#467: migrating a tenure re-points it; an INSERT remints its ULID."""
    offenders = [
        name
        for name in MERGE_MODULES
        if any("INSERT INTO role_assignments" in s for s in _string_constants(SRC_DIR / name))
    ]
    assert not offenders, (
        f"{offenders} INSERTs a role_assignment during a merge. Re-point the existing"
        " row instead — a new id breaks every pm_assignment_id anchor (#467)."
    )


def test_every_role_or_assignment_hard_delete_emits_a_tombstone():
    """#467: a hard-deleted id is announced by its tombstone, or it 404s blind."""
    offenders = []
    for path in TOMBSTONE_SCOPE:
        literals = _string_constants(path)
        deletes = any(any(lit in s for lit in DELETE_LITERALS) for s in literals)
        if not deletes:
            continue
        source = path.read_text()
        if not any(marker in source for marker in TOMBSTONE_MARKERS):
            offenders.append(path.name)
    assert not offenders, (
        f"{offenders} hard-delete a role or role_assignment without a tombstone."
        " Without a deleted_entities row its id 404s instead of answering 410 +"
        " merged_into (#467, #607)."
    )


def _calls(path: Path, name: str) -> int:
    """How many times the module calls ``name`` (bare or attribute form)."""
    tree = ast.parse(path.read_text())
    return sum(
        1
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and (
            (isinstance(n.func, ast.Name) and n.func.id == name)
            or (isinstance(n.func, ast.Attribute) and n.func.attr == name)
        )
    )


def _merge_tombstones(path: Path) -> int:
    """How many tombstones the module writes: helper calls plus raw INSERTs."""
    raw = sum("INSERT INTO deleted_entities" in s for s in _string_constants(path))
    return _calls(path, "record_merge_tombstones") + raw


def test_every_merge_tombstone_carries_the_curation_overlay():
    """#514: a merge step that retires a loser re-homes its curator overrides."""
    offenders = {
        name: (tombstones, rehomes)
        for name in MERGE_MODULES
        if (tombstones := _merge_tombstones(SRC_DIR / name))
        != (rehomes := _calls(SRC_DIR / name, "rehome_curation_overlay"))
    }
    assert not offenders, (
        f"{offenders} (merge tombstones, rehome_curation_overlay calls) differ."
        " Each merge step that tombstones a loser must re-home its"
        " curation_overlay rows beside it (#514)."
    )


#: A hard delete of an entity that `entity_events` can own or link.
_EVENT_ENTITY_DELETE = re.compile(r"DELETE FROM (people|organizations)\b")


def test_every_person_or_org_merge_delete_rehomes_its_events():
    """#611: a merged-away person or org takes no event reference with it."""
    offenders = {
        name: (deletes, rehomes)
        for name in MERGE_MODULES
        if (
            deletes := sum(
                len(_EVENT_ENTITY_DELETE.findall(s)) for s in _string_constants(SRC_DIR / name)
            )
        )
        > (rehomes := _calls(SRC_DIR / name, "rehome_entity_events"))
    }
    assert not offenders, (
        f"{offenders} (person/org DELETEs, rehome_entity_events calls): a merge that"
        " hard-deletes a person or org must re-home the events naming it first, or"
        " they name a deleted id (#611)."
    )


def test_every_merge_tombstone_repoints_the_producer_anchors():
    """#919: a merge step that retires a loser re-points the anchors naming it."""
    offenders = {
        name: (tombstones, repoints)
        for name in MERGE_MODULES
        if (tombstones := _merge_tombstones(SRC_DIR / name))
        != (repoints := _calls(SRC_DIR / name, "repoint_anchors"))
    }
    assert not offenders, (
        f"{offenders} (merge tombstones, repoint_anchors calls) differ. Each merge"
        " step that tombstones a loser must re-point the producer anchors naming it,"
        " or the applier reads them stale (#919)."
    )


#: A hard delete of a person, whose embedding rows cascade with it.
_PERSON_DELETE = re.compile(r"DELETE FROM people\b")


def test_every_person_merge_delete_moves_its_embeddings():
    """#979: a merged-away person's voice embeddings move to the survivor, not cascade."""
    offenders = {
        name: (deletes, moves)
        for name in MERGE_MODULES
        if (
            deletes := sum(
                len(_PERSON_DELETE.findall(s)) for s in _string_constants(SRC_DIR / name)
            )
        )
        > (moves := _calls(SRC_DIR / name, "rehome_person_embeddings"))
    }
    assert not offenders, (
        f"{offenders} (person DELETEs, rehome_person_embeddings calls): a merge that"
        " hard-deletes a person must move its embeddings to the survivor first, or"
        " ON DELETE CASCADE drops them (#979)."
    )


#: A hard delete of a table the producer crosswalk anchors.
_ANCHORED_DELETE = re.compile(r"DELETE FROM (people|organizations|roles|role_assignments)\b")


def test_no_script_hard_deletes_an_anchored_entity_itself():
    """#919: the role sweep's own fold skipped tombstones, overlay, edges and anchors."""
    offenders = sorted(
        path.name
        for path in SCRIPTS_DIR.rglob("*.py")
        if any(_ANCHORED_DELETE.search(s) for s in _string_constants(path))
    )
    assert not offenders, (
        f"{offenders} hard-delete a person, org, role or assignment directly. Fold"
        " through merge_person_into / merge_role_into, which tombstone, re-home and"
        " re-point anchors (#919)."
    )

"""Server-side sort for paginated admin lists (#936).

A list declares a `SortSpec` (its allow-list of keys → code-supplied SQL terms,
labels, default state and unique final column) and gets:

* `parse_sort` — the `?sort=key:dir,key:dir` query value → a validated state.
  Never raises: unknown keys are dropped, a bad direction reads as ascending, a
  repeated key keeps its first position, and nothing valid means the default.
* `order_by` — the state → an `ORDER BY` clause: the curator's keys, then the
  default keys not already used, then the unique column (#297). Every term is
  `NULLS LAST` in both directions. Only spec text and the fixed direction map
  reach the SQL; request text never does.
* `next_state` — the click / Shift-click cycle, rule for rule the same as
  `sortable-table.js`'s `nextState` (#895); both are checked against
  tests/fixtures/sort_cycle_cases.json.
* `sort_param` — the URL value of a state; `""` for the default, which is never
  written to a URL.
* `heading_links` — each heading's plain-click and Shift-click URLs, for
  `sort_th(..., server=…)` in admin/macros/sortable.html. A new sort starts on
  page 1, so no URL carries `page`.

Design: docs/plans/2026-12-05-role-assignments-list-sort-design.md.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlencode

SortState = tuple[tuple[str, str], ...]

_DIRECTIONS = {"asc": "ASC", "desc": "DESC"}


@dataclass(frozen=True)
class SortSpec:
    """One list's sort allow-list.

    ``terms`` maps each key to its SQL expression, without a direction; the
    expressions are code-supplied and interpolated verbatim. ``unique`` is the
    unique column every order ends on.
    """

    terms: Mapping[str, str]
    labels: Mapping[str, str]
    default: SortState
    unique: str


def parse_sort(raw: str, spec: SortSpec) -> SortState:
    """Parse a ``key:dir,key:dir`` query value against ``spec``'s allow-list."""
    state: list[tuple[str, str]] = []
    seen: set[str] = set()
    for pair in (raw or "").split(","):
        key, _, direction = pair.strip().partition(":")
        if key not in spec.terms or key in seen:
            continue
        seen.add(key)
        state.append((key, direction if direction in _DIRECTIONS else "asc"))
    return tuple(state) or spec.default


def serialize_sort(state: SortState) -> str:
    """The ``key:dir,key:dir`` form of a state."""
    return ",".join(f"{key}:{direction}" for key, direction in state)


def sort_param(state: SortState, spec: SortSpec) -> str:
    """The URL value of ``state``: empty for the default, which no URL carries."""
    return "" if state == spec.default else serialize_sort(state)


def _advance(direction: str | None) -> str | None:
    return "asc" if direction is None else "desc" if direction == "asc" else None


def next_state(state: SortState, key: str, shift: bool, default: SortState) -> SortState:
    """The state after a click (``shift=False``) or Shift-click on ``key``.

    Click: ``key`` becomes the only key; the primary key advances asc → desc →
    default, any other key starts ascending. Shift-click: ``key`` advances in
    place, a new key appends, a key past descending drops out. An empty result
    is the default.
    """
    if not shift:
        primary = bool(state) and state[0][0] == key
        direction = _advance(state[0][1]) if primary else "asc"
        nxt: SortState = ((key, direction),) if direction else ()
    else:
        current = dict(state).get(key)
        if current is None:
            nxt = (*state, (key, "asc"))
        else:
            following = _advance(current)
            nxt = tuple(
                (k, following) if k == key else (k, d) for k, d in state if k != key or following
            )
    return nxt or default


def order_by(state: SortState, spec: SortSpec) -> str:
    """The ``ORDER BY`` clause for ``state``, ending on ``spec.unique``."""
    used = {key for key, _ in state}
    chain = [*state, *((k, d) for k, d in spec.default if k not in used)]
    terms = [f"{spec.terms[k]} {_DIRECTIONS[d]} NULLS LAST" for k, d in chain]
    return "ORDER BY " + ", ".join([*terms, spec.unique])


def _sort_url(base_url: str, query: Mapping[str, str], state: SortState, spec: SortSpec) -> str:
    param = sort_param(state, spec)
    pairs = [*query.items(), *([("sort", param)] if param else [])]
    return f"{base_url}?{urlencode(pairs, safe=':,')}"


def heading_links(
    state: SortState,
    spec: SortSpec,
    *,
    base_url: str,
    query: Mapping[str, str],
    id_prefix: str,
    target: str,
) -> dict[str, dict[str, str]]:
    """Per key: ``{"id", "get", "shift", "target"}`` for a server-sorted heading.

    ``query`` is the list's other state (search, filter, page size), carried
    unchanged; ``page`` is never carried, so every new sort lands on page 1.
    """
    return {
        key: {
            "id": f"{id_prefix}{key}",
            "get": _sort_url(base_url, query, next_state(state, key, False, spec.default), spec),
            "shift": _sort_url(base_url, query, next_state(state, key, True, spec.default), spec),
            "target": target,
        }
        for key in spec.terms
    }

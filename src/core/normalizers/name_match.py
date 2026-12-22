"""Name matching for the applier's create hint (#533).

The hint names the PM rows already carrying a create's asserted name, so a twin
reads as a twin rather than a gap. A literal comparison missed 4 of the 17
duplicate people in #501's triage — curly quotes, a middle initial, a nickname
standing in for the given name, a note baked into the name — and "no match"
reads as evidence for creating the row. This module compares on structure
instead, and names the tier each match rests on:

- **person** — ``exact`` (folded text equal) → ``given`` (surname plus a given
  name or quoted nickname equal) → ``nickname`` (related through the
  ``nicknames`` dictionary) → ``initial`` (an initial against a given name).
  Middle initials and suffixes may be *absent* on one side, never *different*:
  that is what keeps N. B. and N. P. Atkinson, two people, apart. A suffix is
  compared whole, generation and credentials together, so ``Jr.`` and ``Ph.D.``
  differ; reading only nameparser 3.x's ``generation`` would loosen the guard,
  so it waits on a measurement (#782). A trailing
  parenthetical note is dropped before parsing, so it lands a match on
  ``given`` at best, never ``exact``. ``initial`` ranks last because it is the
  noisiest tier on PM's corpus: an old roster's ``A. A. Smith`` meets every
  modern A-named Smith, where a nickname pair is usually one person.
- **organization** — ``exact`` → ``legal_form`` (equal once cleanco strips the
  legal form and ``&`` reads ``and``). A parenthetical stays: ``Noble Farms
  (Tacoma)`` is often a different branch, not a different spelling.
- anything else — ``exact`` only.

The ceiling is deliberate. A hint that names a probable twin costs an operator
one look and silence costs a duplicate, so recall wins — but only inside the
middle-and-suffix guard above. Without it, a given name plus surname collides
42 groups on the producer's corpus; with it, the person tiers match 104 pairs of
distinct people among PM's 4,931 live ones — 6 ``exact``, 20 ``given``, 12
``nickname``, 66 ``initial`` — on display names, and the same 104 on every live
name the hint indexes (measured 2026-11-24 under nameparser 3.1, before and after
#872, and re-taken 2026-11-30 under 3.1 and 3.2, #926: the same pairs each time;
the method is on #872, issuecomment-7121030791, so the figure can be re-taken).
Re-taken 2026-12-08 under 3.2.0 and 3.2.1 (#986): 106 pairs — 6 ``exact``, 21
``given``, 13 ``nickname``, 66 ``initial`` — identical under both; the 2 new pairs
are people created after 2026-11-30, not a parser change.
Re-taken 2026-12-22 under 3.2.1 and 3.2.2 (#1052): 112 pairs — 6 ``exact``, 21
``given``, 13 ``nickname``, 72 ``initial`` — identical under both; the 6 new
``initial`` pairs are people created after 2026-12-08, not a parser change.
nameparser 3.1 reads a dotted run's first initial as the given
name (``A.A.`` → ``A.`` + middle ``A.``, #868) but leaves the rest of a longer run
whole (``J.R.R.`` → middle ``R.R.``), and ``_middle`` splits that remainder, so
``J.R.R.`` meets ``J. R. Q.`` at no tier (#872). Anything softer belongs to the
duplicate audit, not a per-create hint.

Known gaps:

- a person who goes by the middle name behind a first initial — ``J. Edgar
  Hoover`` against ``Edgar Hoover`` — matches at no tier. Closing it loosens the
  person tiers, so it waits on a measurement, not a guess.
- a title before a bare surname — ``Judge Smith``, ``Rev. Smith`` — parses with
  no given name, so it matches only at ``exact``; reading the title as a given
  name would make ``Rev. Smith`` an ``initial`` twin of ``R. Smith``. Since
  nameparser 2.7/2.8 (#777), and still on 3.x (#782), ``Prince Fielder`` and
  ``King Lear`` read as given names, so they no longer fall in this gap.
- run-together initials — ``JB Pritzker`` and ``JR Smith`` parse a two-letter
  given name, so ``JB Pritzker`` meets ``J. R. Pritzker`` at ``initial``. Once
  folded, ``jb`` cannot be told from a two-letter name like ``Jo`` or ``Ed``.
"""

import functools
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from cleanco import basename
from nameparser import parse
from nicknames import NickNamer

Tier = Literal["exact", "given", "nickname", "initial", "legal_form"]

# Strongest first: a lookup reports each parent at the first tier that holds.
TIERS: tuple[Tier, ...] = ("exact", "given", "nickname", "initial", "legal_form")

_PUNCT = str.maketrans(
    {
        **dict.fromkeys("“”„‟", '"'),
        **dict.fromkeys("‘’‚‛", "'"),
        **dict.fromkeys("‐‑‒–—", "-"),
    }
)
_TRAILING_NOTE = re.compile(r"\s*\([^()]*\)\s*$")
_SPACE = re.compile(r"\s+")
# A dotted run of initials in folded text (``r.r.``, ``b.c.``): any letter, dotted,
# two or more times. Wider than `person_name._split_middle`'s ``[A-Z]`` rule, which
# reads the typed name: this one reads text `fold` has already lowercased, so it also
# splits a run typed lowercase, one that folds from a diacritic (``É.É.`` → ``e.e.``)
# and one `fold` leaves non-ASCII (``Ø.Ø.`` → ``ø.ø.``). Both sides of a comparison
# fold alike, so that costs nothing here (#872).
_INITIALS_RUN = re.compile(r"^(?:[^\W\d_]\.){2,}$")


def fold(text: str) -> str:
    """The text with formatting differences removed and nothing else.

    Quotes and dashes straighten, diacritics drop, whitespace collapses, case
    folds. Parentheticals stay: one is often what tells two entities apart.
    """
    s = unicodedata.normalize("NFKC", text).translate(_PUNCT)
    s = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    return _SPACE.sub(" ", s).strip().casefold()


@dataclass(frozen=True)
class _Person:
    surname: str
    given: frozenset[str]  # the first name and any nickname
    middle: tuple[str, ...]
    suffix: str


def _bare(token: str) -> str:
    return token.replace(".", "").replace(",", "").strip().strip("\"'")


def _middle(middle: str) -> tuple[str, ...]:
    """The middle's tokens, bare, a dotted run of initials read one per initial: the
    guard then compares ``R.R.`` initial by initial, as it compares ``R. R.`` (#872)."""
    tokens: list[str] = []
    for tok in middle.split():
        tokens.extend(list(_bare(tok)) if _INITIALS_RUN.match(tok) else [_bare(tok)])
    return tuple(tokens)


@functools.lru_cache(maxsize=16384)
def _person(folded: str) -> _Person:
    """The parts of a person name, a trailing note dropped — ``(2)``, a service note —
    while an inner parenthetical stays for nameparser to read as the nickname."""
    name = parse(_TRAILING_NOTE.sub("", folded))
    return _Person(
        surname=name.family,
        given=frozenset(t for t in (_bare(name.given), _bare(name.nickname)) if t),
        middle=_middle(name.middle),
        suffix=_bare(name.suffix),
    )


@functools.cache
def _namer() -> NickNamer:
    return NickNamer()


def _compatible(p: str, q: str) -> bool:
    """Equal, or one is an initial the other starts with."""
    return p == q or (len(p) == 1 and q.startswith(p)) or (len(q) == 1 and p.startswith(q))


def _nicknamed(p: str, q: str) -> bool:
    namer = _namer()
    return q in namer.nicknames_of(p) or p in namer.nicknames_of(q)


def _person_key(folded: str) -> str:
    return _person(folded).surname or folded


def _person_tier(a: str, b: str) -> Tier | None:
    if a == b:
        return "exact"
    x, y = _person(a), _person(b)
    if not x.surname or x.surname != y.surname:
        return None
    if x.suffix and y.suffix and x.suffix != y.suffix:
        return None
    if not all(_compatible(p, q) for p, q in zip(x.middle, y.middle)):
        return None
    if x.given & y.given:
        return "given"
    if any(_nicknamed(p, q) for p in x.given for q in y.given):
        return "nickname"
    if any(_compatible(p, q) for p in x.given for q in y.given):
        return "initial"
    return None


def _org_key(folded: str) -> str:
    """The name without its legal form — or the whole name when that is all it is,
    so ``LLC`` and ``Inc.`` do not agree on an empty base."""
    return basename(_SPACE.sub(" ", folded.replace("&", " and ")).strip()) or folded


def _org_tier(a: str, b: str) -> Tier | None:
    if a == b:
        return "exact"
    return "legal_form" if _org_key(a) == _org_key(b) else None


def _exact_key(folded: str) -> str:
    return folded


def _exact_tier(a: str, b: str) -> Tier | None:
    return "exact" if a == b else None


def person_match(a: str, b: str) -> Tier | None:
    """The tier at which two person names match, or None."""
    return _person_tier(fold(a), fold(b))


def org_match(a: str, b: str) -> Tier | None:
    """The tier at which two organization names match, or None."""
    return _org_tier(fold(a), fold(b))


# entity → (blocking key, tier) over folded text. Two names that match at any
# tier share a key, so a lookup compares only within one block.
_KINDS: dict[str, tuple[Callable[[str], str], Callable[[str, str], Tier | None]]] = {
    "person": (_person_key, _person_tier),
    "organization": (_org_key, _org_tier),
}


class NameIndex:
    """The names PM holds for one entity type, blocked for cheap lookup."""

    def __init__(self, entity: str) -> None:
        self._key, self._tier = _KINDS.get(entity, (_exact_key, _exact_tier))
        self._blocks: dict[str, list[tuple[str, str]]] = {}

    def add(self, value: str, parent: str) -> None:
        """Hold ``value`` as a name of ``parent``; an empty name is no name."""
        folded = fold(value)
        if not folded:
            return
        self._blocks.setdefault(self._key(folded), []).append((folded, parent))

    def lookup(self, value: str) -> dict[str, Tier]:
        """Each parent holding a name that matches ``value``, at its strongest tier."""
        folded = fold(value)
        found: dict[str, Tier] = {}
        if not folded:
            return found
        for other, parent in self._blocks.get(self._key(folded), []):
            tier = self._tier(folded, other)
            if tier is not None and (
                parent not in found or TIERS.index(tier) < TIERS.index(found[parent])
            ):
                found[parent] = tier
        return found

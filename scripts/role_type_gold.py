"""The role-type gold set: sample, label, score (#303 step 3, PR 2).

Design D4 (``docs/plans/2026-11-24-org-role-type-vocabulary-design.md``) and
plan step 4–5 (``docs/plans/2026-11-28-303-step-3-role-type-suggestions.md``).
The org-kind gold set (``scripts/org_kind_gold.py``) is the template; its
private-path guards and score types are reused as they are.

``sample`` draws about 300 roles, read-only, from **the population Jev is
asked about** (``role_classification.ASKABLE``: untyped, eligible, on an org
whose kind is settled) into a **private worksheet**: role id, stratum, title,
the org's name and kind and the registries that list it, and blank
``role_type`` / ``unsure`` / ``note`` columns. Each role falls in one stratum:
``rules`` when an exact title rule answers it (quota per answered slug, so each
rules slug can reach the bar's 20 answers), ``ambiguous`` for a D2 title,
``long_tail`` otherwise. Within each, roles are taken by
``md5('gold-303:' || id)``. The worksheet says ``rules`` without the slug, so a
label is drafted from the definitions, not from the rule's answer, and
**before any Jev call on these roles**. The operator then reviews the unsure
rows and a seeded random 30.

The repo is public: the worksheet must resolve outside every git work tree, or
to a path git ignores (``data/gold-303/``), or the run refuses before
connecting. Only ``(role_id, role_type)`` is ever committed, at
``docs/research/role-type/gold.csv``. No person's name is read.

``review`` picks the rows the operator checks; ``finalize`` writes the
committed set; ``eval-set`` builds the vendored ``typesafe-eval.py`` set from
it through production's question builder (``role_type_question``), outside
every work tree; ``score`` reads the harness cache, answers each gold title with
this code's rules (``RULES_VERSION``, not prod's last run), and prints the
report per slug, aggregates only.

Usage:
    uv run python -m scripts.role_type_gold sample --out data/gold-303/worksheet.csv
    uv run python -m scripts.role_type_gold review --worksheet data/gold-303/worksheet.csv \\
        --out data/gold-303/review.csv   # a relabel round: --salt review-303-r2:
    uv run python -m scripts.role_type_gold finalize --worksheet data/gold-303/worksheet.csv \\
        --review data/gold-303/review.csv
    uv run python -m scripts.role_type_gold eval-set --out ~/gold-303-eval/set.jsonl
    python3 skills-vendor/gregoryfoster-skills/scripts/typesafe-eval.py ~/gold-303-eval/set.jsonl \\
        --cache ~/gold-303-eval/cache.jsonl --model jev-1.14.0   # TYPESAFE_OPT_IN=on, this run only
    uv run python -m scripts.role_type_gold score --set ~/gold-303-eval/set.jsonl \\
        --cache ~/gold-303-eval/cache.jsonl
"""

import asyncio
import csv
import hashlib
import json
import os
from collections import Counter
from dataclasses import astuple, dataclass, field
from pathlib import Path

import asyncpg

from scripts._dsn import add_dsn_args, build_parser, resolve_dsn
from scripts.org_kind_gold import (
    KindScore,
    PrivatePathError,
    read_replies,
    require_outside,
    require_private,
)
from src.core import jev_client as jev
from src.core import role_classification as rc
from src.core import role_type_question as rq
from src.core.logging import configure_logging, get_logger

logger = get_logger(__name__)

SALT = "gold-303:"
# Per stratum key: how many roles it keeps. A rules key is per answered slug.
RULES_QUOTA = 25
QUOTAS: dict[str, int] = {
    **{f"rules:{slug}": RULES_QUOTA for slug in rq.CRITERIA if slug != rq.NONE_TYPE},
    "ambiguous": 60,
    "long_tail": 100,
}

WORKSHEET_COLUMNS = (
    "role_id",
    "stratum",
    "title",
    "org_name",
    "org_kind",
    "org_listed_in",
    "role_type",
    "unsure",
    "note",
)
# A label: one of the question's options (the seven org_* types, or none), as
# revised 2026-11-29 (org_executive folded into org_officer; org_staff added).
TYPES = frozenset(rq.CRITERIA)
REVIEW_SALT = "review-303:"
REVIEW_RANDOM = 30
REVIEW_COLUMNS = (*WORKSHEET_COLUMNS, "reviewed_type")

GOLD_PATH = Path(__file__).resolve().parents[1] / "docs" / "research" / "role-type" / "gold.csv"
GOLD_COLUMNS = ("role_id", "role_type")
EVAL_SOURCE = "gold-303"
# The bar (design D4): a slug is trusted when at least TRUST_PRECISION of at
# least TRUST_MIN_ANSWERS answers are right; short of answers, it fails closed.
TRUST_PRECISION = 0.9
TRUST_MIN_ANSWERS = 20


@dataclass(frozen=True)
class SampleRow:
    """One sampled role, as the worksheet shows it (labels blank)."""

    role_id: str
    stratum: str
    title: str
    org_name: str
    org_kind: str
    org_listed_in: str


def stratum_key(title: str) -> str:
    """``rules:<slug>`` when a title rule answers, ``ambiguous`` for a D2 title, else
    ``long_tail``."""
    slug = rc.rules_type(title)
    if slug:
        return f"rules:{slug}"
    if rc.normalize_title(title) in rc.AMBIGUOUS_TITLES:
        return "ambiguous"
    return "long_tail"


def _rank(role_id: str) -> str:
    return hashlib.md5((SALT + role_id).encode()).hexdigest()


def pick(population: list[dict], quotas: dict[str, int] = QUOTAS) -> list[dict]:
    """Each stratum key's first N roles by the salted hash, in ``quotas`` order."""
    by_key: dict[str, list[dict]] = {}
    for r in population:
        by_key.setdefault(stratum_key(r["title"]), []).append(r)
    out = []
    for key, n in quotas.items():
        ranked = sorted(by_key.get(key, []), key=lambda r: (_rank(r["id"]), r["id"]))
        out += [{**r, "key": key} for r in ranked[:n]]
    return out


_POPULATION_SQL = f"""
SELECT r.id, r.title, COALESCE(dn.display_name, '') AS org_name,
       COALESCE(k.display_name, '') AS org_kind,
       COALESCE((SELECT string_agg(DISTINCT t.full_name, '; ')
                 FROM identifiers i
                 JOIN entity_identifier_types t ON t.id = i.entity_identifier_type_id
                 WHERE i.entity_id = o.id AND t.entity_type = 'organization'
                   AND NOT t.is_internal), '') AS org_listed_in
FROM roles r
JOIN organizations o ON o.id = r.organization_id
LEFT JOIN v_org_display_names dn ON dn.organization_id = o.id
LEFT JOIN org_kinds k ON k.id = o.org_kind_id
WHERE {rc.ASKABLE}
ORDER BY r.id
"""


async def sample(db: asyncpg.Connection) -> list[SampleRow]:
    """Draw the stratified sample from the askable population (read-only)."""
    population = [dict(r) for r in await db.fetch(_POPULATION_SQL)]
    return [
        SampleRow(
            role_id=r["id"],
            # The rules slug stays out of the worksheet: labels come from the definitions.
            stratum=r["key"].split(":")[0],
            title=" ".join(r["title"].split()),
            org_name=" ".join(r["org_name"].split()),
            org_kind=r["org_kind"],
            org_listed_in=r["org_listed_in"],
        )
        for r in pick(population)
    ]


def _write_private_csv(out: Path, header: tuple[str, ...], rows: list[list[str]]) -> None:
    out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    os.chmod(out, 0o600)


def write_worksheet(rows: list[SampleRow], out: Path) -> None:
    """Write the worksheet, owner-only, with blank label columns."""
    _write_private_csv(out, WORKSHEET_COLUMNS, [[*astuple(r), "", "", ""] for r in rows])


def read_csv(path: Path) -> list[dict[str, str]]:
    """Read a worksheet or review CSV into dicts."""
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def review_pick(rows: list[dict[str, str]], salt: str = REVIEW_SALT) -> list[dict[str, str]]:
    """The rows the operator reviews: every unsure one, then a seeded random 30 of the rest.

    A later round (a relabel) passes its own *salt*, so its 30 are a fresh draw.
    Refuses an unlabelled row, or a label outside ``TYPES``.
    """
    for r in rows:
        if not r["role_type"]:
            raise ValueError(f"row {r['role_id']} is unlabelled")
        if r["role_type"] not in TYPES:
            raise ValueError(f"row {r['role_id']}: {r['role_type']!r} is not a role type")
    unsure = [r for r in rows if r["unsure"] == "Y"]
    sure = sorted(
        (r for r in rows if r["unsure"] != "Y"),
        key=lambda r: hashlib.md5((salt + r["role_id"]).encode()).hexdigest(),
    )
    return unsure + sure[:REVIEW_RANDOM]


def write_review(rows: list[dict[str, str]], out: Path) -> None:
    """Write the review sheet, owner-only, with a blank ``reviewed_type`` column."""
    _write_private_csv(
        out,
        REVIEW_COLUMNS,
        [[r[c] for c in WORKSHEET_COLUMNS] + [""] for r in rows],
    )


def finalize(
    worksheet: list[dict[str, str]], review: list[dict[str, str]]
) -> list[tuple[str, str]]:
    """The gold labels: each worksheet label, or the review's ``reviewed_type`` where filled.

    Sorted by role id. Refuses a label outside ``TYPES`` and a review row the
    worksheet lacks.
    """
    review_pick(worksheet)  # every row labelled, every label in the vocabulary
    labels = {r["role_id"]: r["role_type"] for r in worksheet}
    for r in review:
        if r["role_id"] not in labels:
            raise ValueError(f"review row {r['role_id']} is not in the worksheet")
        reviewed = r.get("reviewed_type", "").strip()
        if not reviewed:
            continue
        if reviewed not in TYPES:
            raise ValueError(f"review row {r['role_id']}: {reviewed!r} is not a role type")
        labels[r["role_id"]] = reviewed
    return sorted(labels.items())


def write_gold(rows: list[tuple[str, str]], out: Path) -> None:
    """Write ``role_id,role_type`` rows: the only form of the gold set that is committed."""
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(GOLD_COLUMNS)
        w.writerows(rows)


def read_gold(path: Path) -> list[tuple[str, str]]:
    """Read ``role_id,role_type`` rows."""
    with path.open(newline="") as f:
        return [(r["role_id"], r["role_type"]) for r in csv.DictReader(f)]


_ACTIVE_SQL = "SELECT id FROM roles WHERE id = ANY($1::text[]) AND archived_at IS NULL"


async def eval_cases(
    db: asyncpg.Connection, gold: list[tuple[str, str]]
) -> tuple[list[dict], list[str]]:
    """Harness cases for the gold roles still active, through the production builder.

    Returns ``(cases, missing)``: *missing* lists gold roles since archived or
    merged away, in gold order.
    """
    ids = [rid for rid, _ in gold]
    active = {r["id"] for r in await db.fetch(_ACTIVE_SQL, ids)}
    states = await rq.load_states(db, [rid for rid in ids if rid in active])
    questions = rq.build_questions(dict(rq.CRITERIA))
    cases, missing = [], []
    for rid, label in gold:
        if rid not in states:
            missing.append(rid)
            continue
        cases.append(
            {
                "id": rid,
                "state": rq.build_state(states[rid]),
                "questions": questions,
                "expected": {rq.QUESTION_NAME: label},
                "source": EVAL_SOURCE,
            }
        )
    return cases, missing


@dataclass
class JevScore:
    """Aggregates of one scored run: never a role id, a title or a name."""

    cases: int = 0
    answered: int = 0
    correct_all: int = 0
    types: dict[str, KindScore] = field(default_factory=dict)
    confusion: Counter = field(default_factory=Counter)
    models: set[str] = field(default_factory=set)
    input_tokens: int = 0


def _tally(gold: list[tuple[str, str]], predicted: dict[str, str]) -> dict[str, KindScore]:
    counts = {t: [0, 0, 0] for t in rq.CRITERIA}
    for rid, label in gold:
        counts[label][0] += 1
        guess = predicted.get(rid)
        if guess is not None:
            counts[guess][1] += 1
            counts[guess][2] += guess == label
    return {t: KindScore(*v) for t, v in counts.items()}


def score_jev(
    gold: list[tuple[str, str]],
    replies: dict[str, object],
    crit: dict[str, str],
    model: str,
    threshold: float,
) -> JevScore:
    """Score each case's reply: an answer is a choice at or above *threshold*.

    Each reply is validated as production validates it
    (:func:`src.core.jev_client.parse_response` on the role-type question).
    Refuses a case with no reply.
    """
    score = JevScore(cases=len(gold))
    predicted: dict[str, str] = {}
    for rid, label in gold:
        if rid not in replies:
            raise ValueError(f"case {rid} has no reply: run the harness to completion first")
        answer = jev.parse_response(replies[rid], crit, model, rq.QUESTION_NAME)
        score.models.add(answer.model)
        score.input_tokens += answer.input_tokens
        score.confusion[(label, answer.kind)] += 1
        score.correct_all += answer.kind == label
        if answer.confidence >= threshold:
            predicted[rid] = answer.kind
    score.answered = len(predicted)
    score.types = _tally(gold, predicted)
    return score


def rules_answers(cases: list[dict]) -> dict[str, str]:
    """The rules' answer per eval case, as this code (``rc.RULES_VERSION``) gives it.

    Read from each case's title, not from prod's live suggestions: those carry
    the rules version prod last ran, and the trust set is for the version that
    ships. Every gold role is askable, so eligible; no rule is ``none``.
    """
    return {c["id"]: rc.rules_type(c["state"]["role"]["title"]) or rq.NONE_TYPE for c in cases}


def score_rules(gold: list[tuple[str, str]], rules: dict[str, str]) -> dict[str, KindScore]:
    """Score the rules' answers against the gold labels.

    A rules ``none`` ("no rule applies") is no answer: only a named type counts.
    """
    return _tally(gold, {rid: v for rid, v in rules.items() if v != rq.NONE_TYPE})


def trust_set(types: dict[str, KindScore]) -> list[str]:
    """``org_*`` types whose answers clear ``TRUST_PRECISION`` on ``TRUST_MIN_ANSWERS``."""
    return [
        t
        for t, s in types.items()
        if t != rq.NONE_TYPE
        and s.answered >= TRUST_MIN_ANSWERS
        and s.correct >= TRUST_PRECISION * s.answered
    ]


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{value:.0%}"


def render_report(
    jev_score: JevScore, rules: dict[str, KindScore], missing: int, threshold: float
) -> str:
    """The #303 report as markdown: aggregates only, no role id, title or name."""
    s = jev_score
    top = s.correct_all / s.cases if s.cases else None
    coverage = s.answered / s.cases if s.cases else None
    lines = [
        f"**Jev** ({', '.join(sorted(s.models))}): {s.cases} gold roles scored"
        f" ({missing} since archived or merged, left out).",
        f"Top choice right on {s.correct_all}/{s.cases} ({_pct(top)});"
        f" at confidence ≥ {threshold}, {s.answered} answered ({_pct(coverage)} coverage),"
        f" {sum(t.correct for t in s.types.values())} right. {s.input_tokens:,} input tokens.",
        f"**Rules** (`{rc.RULES_VERSION}`, as this code answers each gold title).",
        "",
        f"| type | gold | Jev answers ≥ {threshold} | right | precision"
        " | rules suggest | right | precision |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for t, k in s.types.items():
        r = rules.get(t, KindScore())
        lines.append(
            f"| {t} | {k.gold} | {k.answered} | {k.correct} | {_pct(k.precision)}"
            f" | {r.answered} | {r.correct} | {_pct(r.precision)} |"
        )
    bar = f"≥ {TRUST_PRECISION:.0%} on ≥ {TRUST_MIN_ANSWERS} answers"
    jev_trusted, rules_trusted = trust_set(s.types), trust_set(rules)
    lines += [
        "",
        f"**Proposed Jev trust set** ({bar}): {', '.join(jev_trusted) or 'none'}.",
        f"**Proposed rules trust set** ({bar}): {', '.join(rules_trusted) or 'none'}.",
        "",
        "Confusion (rows gold, columns Jev's top choice; zero rows and columns left out):",
        "",
    ]
    rows = sorted({g for g, _ in s.confusion})
    cols = sorted({p for _, p in s.confusion})
    lines.append("| gold \\ Jev | " + " | ".join(cols) + " |")
    lines.append("|---" * (len(cols) + 1) + "|")
    for g in rows:
        cells = [str(s.confusion.get((g, p), "")) or "·" for p in cols]
        lines.append(f"| {g} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


async def _connect_read_only(dsn: str) -> asyncpg.Connection:
    conn = await asyncpg.connect(dsn)
    await conn.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
    return conn


async def run_sample(dsn: str, out: Path) -> None:
    """Connect read-only, draw the sample, write the worksheet, log counts by stratum."""
    conn = await _connect_read_only(dsn)
    try:
        rows = await sample(conn)
    finally:
        await conn.close()
    write_worksheet(rows, out)
    counts = Counter(r.stratum for r in rows)
    logger.info(
        "sampled %d roles into %s: %s",
        len(rows),
        out,
        ", ".join(f"{k}={counts[k]}" for k in ("rules", "ambiguous", "long_tail")),
    )


async def run_eval_set(dsn: str, out: Path) -> None:
    """Build the harness set from the committed gold set and live state (read-only)."""
    gold = read_gold(GOLD_PATH)
    conn = await _connect_read_only(dsn)
    try:
        cases, missing = await eval_cases(conn, gold)
    finally:
        await conn.close()
    out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        for case in cases:
            f.write(json.dumps(case, ensure_ascii=False) + "\n")
    logger.info("eval-set: %d cases into %s (%d gold roles gone)", len(cases), out, len(missing))


def run_score(eval_set: Path, cache: Path, model: str, threshold: float) -> str:
    """Score the harness's replies and the rules source; return the markdown report (no DB)."""
    with eval_set.open() as f:
        cases = [json.loads(line) for line in f if line.strip()]
    gold = [(c["id"], c["expected"][rq.QUESTION_NAME]) for c in cases]
    crit = cases[0]["questions"][rq.QUESTION_NAME]["criteria"] if cases else {}
    jev_score = score_jev(gold, read_replies(cache), crit, model, threshold)
    rules = score_rules(gold, rules_answers(cases))
    missing = len(read_gold(GOLD_PATH)) - len(gold)
    return render_report(jev_score, rules, missing, threshold)


def main() -> None:
    """CLI entry point."""
    configure_logging()
    parser = build_parser(__doc__)
    add_dsn_args(parser)
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("sample", help="Draw the sample into a private worksheet (read-only)")
    s.add_argument("--out", type=Path, required=True, help="Worksheet CSV, private")
    r = sub.add_parser("review", help="Pick the rows to review into a private sheet (no DB)")
    r.add_argument("--worksheet", type=Path, required=True, help="The labelled worksheet")
    r.add_argument("--out", type=Path, required=True, help="Review CSV, private")
    r.add_argument(
        "--salt", default=REVIEW_SALT, help="Seeds the random 30; a new round takes a new one"
    )
    f = sub.add_parser("finalize", help="Write the committed role_id,role_type set (no DB)")
    f.add_argument("--worksheet", type=Path, required=True, help="The labelled worksheet")
    f.add_argument("--review", type=Path, required=True, help="The operator's review sheet")
    e = sub.add_parser("eval-set", help="Build the harness JSONL from the gold set (read-only)")
    e.add_argument("--out", type=Path, required=True, help="Set JSONL, outside every work tree")
    c = sub.add_parser("score", help="Score the harness cache and the rules (no DB)")
    c.add_argument("--set", type=Path, required=True, help="The eval-set JSONL")
    c.add_argument("--cache", type=Path, required=True, help="typesafe-eval.py's --cache file")
    c.add_argument("--model", default=jev.DEFAULT_MODEL, help="The model the harness asked")
    c.add_argument("--threshold", type=float, default=jev.DEFAULT_THRESHOLD)
    args = parser.parse_args()

    if args.command == "finalize":
        gold = finalize(read_csv(args.worksheet.expanduser()), read_csv(args.review.expanduser()))
        write_gold(gold, GOLD_PATH)
        logger.info("finalize: %d labels into %s", len(gold), GOLD_PATH)
        return
    if args.command == "score":
        print(run_score(args.set, args.cache, args.model, args.threshold), end="")
        return
    out = args.out.expanduser()
    try:
        (require_outside if args.command == "eval-set" else require_private)(out)
    except PrivatePathError as err:
        parser.error(str(err))
    if args.command == "review":
        picked = review_pick(read_csv(args.worksheet.expanduser()), args.salt)
        write_review(picked, out)
        unsure = sum(1 for p in picked if p["unsure"] == "Y")
        logger.info(
            "review: %d rows (%d unsure, %d random) into %s",
            len(picked),
            unsure,
            len(picked) - unsure,
            out,
        )
        return
    dsn = resolve_dsn(args, parser)
    if args.command == "eval-set":
        asyncio.run(run_eval_set(dsn, out))
        return
    asyncio.run(run_sample(dsn, out))


if __name__ == "__main__":
    main()

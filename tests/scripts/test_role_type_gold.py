"""The role-type gold set (#303 step 3, PR 2): sample, review, finalize, score.

The private-path guards are ``org_kind_gold``'s, tested there; here, what is
role-specific: the strata, the askable population, the labels' vocabulary,
the harness cases through production's question builder, and the per-slug bar.
"""

import pytest
import pytest_asyncio

from scripts import role_type_gold as g
from src.core import classification as cls
from src.core import role_classification as rc
from src.core import role_type_question as rq
from src.core.db import generate_id

# --- strata and the pick (unit) ---------------------------------------------


@pytest.mark.parametrize(
    ("title", "key"),
    [
        ("Owner", "rules:org_owner"),
        ("Executive Director", "rules:org_officer"),
        ("Employee", "rules:org_staff"),
        ("Chair", "ambiguous"),
        ("Chief of Staff", "long_tail"),
        ("CEO & Founder", "long_tail"),
    ],
)
def test_stratum_key(title, key):
    assert g.stratum_key(title) == key


def test_every_rules_slug_has_a_quota_and_none_does_not():
    rules = {k.split(":")[1] for k in g.QUOTAS if k.startswith("rules:")}
    assert rules == set(rq.CRITERIA) - {"none"}


def test_pick_takes_each_strata_quota_in_salted_order_deterministically():
    population = [
        {"id": f"r{i:03}", "title": t} for i, t in enumerate(["Owner"] * 9 + ["Chair"] * 4)
    ]
    quotas = {"rules:org_owner": 3, "ambiguous": 10}
    first = g.pick(population, quotas)
    assert [r["key"] for r in first] == ["rules:org_owner"] * 3 + ["ambiguous"] * 4
    assert first == g.pick(list(reversed(population)), quotas)


# --- review and finalize (unit) ---------------------------------------------


def _row(rid, label, unsure=""):
    return {c: "" for c in g.WORKSHEET_COLUMNS} | {
        "role_id": rid,
        "role_type": label,
        "unsure": unsure,
    }


def test_review_takes_every_unsure_row_then_a_seeded_30():
    rows = [_row(f"r{i:03}", "none", "Y" if i < 5 else "") for i in range(60)]
    picked = g.review_pick(rows)
    assert len(picked) == 5 + g.REVIEW_RANDOM
    assert [r["role_id"] for r in picked[:5]] == [f"r{i:03}" for i in range(5)]


def test_a_second_round_draws_a_fresh_30_under_its_own_salt():
    rows = [_row(f"r{i:03}", "none") for i in range(200)]
    first = {r["role_id"] for r in g.review_pick(rows)}
    second = {r["role_id"] for r in g.review_pick(rows, salt="review-303-r2:")}
    assert len(second) == g.REVIEW_RANDOM and second != first


@pytest.mark.parametrize("label", ["", "committee_member", "org_executive"])
def test_review_refuses_an_unlabelled_row_or_a_foreign_type(label):
    with pytest.raises(ValueError):
        g.review_pick([_row("r1", label)])


def test_finalize_takes_the_reviewed_type_where_filled():
    sheet = [_row("r2", "org_owner"), _row("r1", "none")]
    review = [{**_row("r1", "none"), "reviewed_type": "org_founder"}, {**_row("r2", "org_owner")}]
    assert g.finalize(sheet, review) == [("r1", "org_founder"), ("r2", "org_owner")]
    with pytest.raises(ValueError):
        g.finalize(sheet, [{**_row("r9", "none"), "reviewed_type": ""}])


# --- scoring (unit) ---------------------------------------------------------


def _reply(choice, confidence, tokens=300, model="jev-1.14.0"):
    return {
        "model": model,
        "answers": {"role_type": {"choice": choice, "confidence": confidence}},
        "usage": {"input_tokens": tokens},
    }


def test_score_jev_counts_answers_at_the_threshold_per_slug():
    gold = [("a", "org_owner"), ("b", "org_owner"), ("c", "none")]
    replies = {
        "a": _reply("org_owner", 0.9),
        "b": _reply("org_founder", 0.95),
        "c": _reply("none", 0.5),
    }
    s = g.score_jev(gold, replies, dict(rq.CRITERIA), "jev-1.14.0", 0.7)
    assert (s.cases, s.answered, s.correct_all, s.input_tokens) == (3, 2, 2, 900)
    assert s.types["org_owner"] == g.KindScore(gold=2, answered=1, correct=1)
    assert s.types["org_founder"] == g.KindScore(gold=0, answered=1, correct=0)


def test_a_reply_to_another_question_is_refused():
    bad = {
        "model": "jev-1.14.0",
        "answers": {"kind": {"choice": "none", "confidence": 1}},
        "usage": {"input_tokens": 1},
    }
    with pytest.raises(Exception, match="role_type"):
        g.score_jev([("a", "none")], {"a": bad}, dict(rq.CRITERIA), "jev-1.14.0", 0.7)


def test_rules_none_is_no_answer():
    scores = g.score_rules([("a", "org_owner"), ("b", "none")], {"a": "org_owner", "b": "none"})
    assert scores["org_owner"] == g.KindScore(gold=1, answered=1, correct=1)
    assert scores["none"].answered == 0


def test_the_rules_are_scored_as_this_code_answers_each_title_not_from_prod():
    def case(rid, title):
        return {"id": rid, "state": rq.build_state(rq.RoleState(title, "Org", None, ()))}

    cases = [case("a", "Executive  Director"), case("b", "Employee"), case("c", "Chair")]
    assert g.rules_answers(cases) == {"a": "org_officer", "b": "org_staff", "c": "none"}


def test_the_bar_is_90_percent_on_20_answers_and_none_is_never_trusted():
    types = {
        "org_owner": g.KindScore(gold=20, answered=20, correct=18),
        "org_founder": g.KindScore(gold=19, answered=19, correct=19),
        "org_lobbyist": g.KindScore(gold=25, answered=25, correct=22),
        "none": g.KindScore(gold=90, answered=90, correct=90),
    }
    assert g.trust_set(types) == ["org_owner"]


def test_the_report_carries_aggregates_only():
    gold = [("01SECRETROLEID", "org_owner")]
    s = g.score_jev(
        gold, {"01SECRETROLEID": _reply("org_owner", 0.9)}, dict(rq.CRITERIA), "jev-1.14.0", 0.7
    )
    report = g.render_report(s, g.score_rules(gold, {}), 0, 0.7)
    assert "01SECRETROLEID" not in report
    assert rc.RULES_VERSION in report
    assert "| org_owner | 1 | 1 | 1 | 100% |" in report


# --- DB-backed -------------------------------------------------------------


@pytest_asyncio.fixture(loop_scope="session")
async def db(db_pool):
    async with db_pool.acquire() as conn:
        tr = conn.transaction()
        await tr.start()
        try:
            yield conn
        finally:
            await tr.rollback()


async def _org(db, kind=None) -> str:
    oid = generate_id()
    await db.execute("INSERT INTO organizations (id) VALUES ($1)", oid)
    if kind:
        await cls.record_decision(db, org_id=oid, action="set", kind=kind)
    return oid


async def _role(db, org_id, title) -> str:
    rid = generate_id()
    await db.execute(
        "INSERT INTO roles (id, organization_id, title) VALUES ($1, $2, $3)", rid, org_id, title
    )
    return rid


@pytest.mark.integration
async def test_the_sample_draws_only_askable_roles_and_hides_the_rules_slug(db):
    settled, unsettled = await _org(db, "business"), await _org(db)
    asked = await _role(db, settled, "Owner")
    waiting = await _role(db, unsettled, "Owner")
    rows = {r.role_id: r for r in await g.sample(db)}
    assert asked in rows and waiting not in rows
    assert rows[asked].stratum == "rules"
    assert rows[asked].org_kind == "Business"


@pytest.mark.integration
async def test_eval_cases_go_through_the_production_builder(db):
    role = await _role(db, await _org(db, "business"), "Chief of Staff")
    gone = generate_id()
    cases, missing = await g.eval_cases(db, [(role, "none"), (gone, "org_owner")])
    assert missing == [gone]
    (case,) = cases
    states = await rq.load_states(db, [role])
    assert case["state"] == rq.build_state(states[role])
    assert case["questions"] == rq.build_questions(dict(rq.CRITERIA))
    assert case["expected"] == {"role_type": "none"}

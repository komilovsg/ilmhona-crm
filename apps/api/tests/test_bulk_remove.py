"""Removing students from a cohort, one or many: a reason is required and lands in the audit log."""

import uuid
from typing import Any

import httpx

from app.audit.sentences import Entry, sentence
from tests.conftest import SignedIn, sql
from tests.edu import C
from tests.money import enroll, pay, running_cohort
from tests.test_attendance import NEW, E, past_cohort

LOG = (
    "SELECT entity_id, diff->'reason'->>1, diff->'note'->>1, diff->'student'->>0 "
    "FROM audit_log WHERE action = 'enrollment.delete'"
)


def _url(cohort: dict[str, Any]) -> str:
    return f"{C}/{cohort['id']}/enrollments/remove"


async def _left() -> set[str]:
    return {str(i) for (i,) in await sql("SELECT id FROM enrollment")}


async def test_manager_removes_several_and_each_is_logged_with_the_reason(
    admin: httpx.AsyncClient, login_as: SignedIn
) -> None:
    cohort = await running_cohort(admin)
    ids = [await enroll(admin, cohort, name) for name in ("Алиев", "Бобоев", "Саидов")]
    manager = await login_as("mgr", "manager", branch="Душанбе")
    r = await manager.post(_url(cohort), json={"ids": ids, "reason": "stopped", "note": " уехали "})
    assert (r.status_code, r.json()) == (200, {"removed": 3, "skipped": []})
    assert await _left() == set()
    logged = await sql(LOG)
    assert sorted(tuple(row) for row in logged) == sorted(
        (i, "Больше не ходит", "уехали", name)
        for i, name in zip(ids, ("Алиев", "Бобоев", "Саидов"), strict=True)
    )


async def test_a_row_with_a_payment_is_skipped_and_the_others_go(
    admin: httpx.AsyncClient,
) -> None:
    cohort = await running_cohort(admin)
    paid = await enroll(admin, cohort, "Алиев")
    free = await enroll(admin, cohort, "Бобоев")
    await pay(admin, paid)
    r = await admin.post(_url(cohort), json={"ids": [paid, free], "reason": "duplicate"})
    assert r.status_code == 200, r.text
    assert r.json() == {
        "removed": 1,
        "skipped": [{"id": paid, "student_name": "Алиев", "code": "enrollment_has_payments"}],
    }
    assert await _left() == {paid}
    assert [row[1] for row in await sql(LOG)] == ["Дубликат"]


async def test_the_body_is_checked(admin: httpx.AsyncClient) -> None:
    cohort = await running_cohort(admin)
    e = await enroll(admin, cohort)
    for note in ({}, {"note": "   "}):
        r = await admin.post(_url(cohort), json={"ids": [e], "reason": "other", **note})
        assert (r.status_code, r.json()["errors"][0]["loc"][-1]) == (422, "note"), r.text
    for bad in (
        {"ids": [e]},
        {"ids": [], "reason": "moved"},
        {"ids": [e, e], "reason": "moved"},
        {"ids": [e], "reason": "nope"},
        {"ids": [e], "reason": "moved", "note": "а" * 501},
    ):
        assert (await admin.post(_url(cohort), json=bad)).status_code == 422, bad
    assert await _left() == {e}


async def test_an_id_from_another_cohort_refuses_the_batch(admin: httpx.AsyncClient) -> None:
    cohort = await running_cohort(admin, name="A")
    other = await running_cohort(admin, name="B")
    mine = await enroll(admin, cohort, "Алиев")
    foreign = await enroll(admin, other, "Бобоев")
    for stray in (foreign, str(uuid.uuid4())):
        r = await admin.post(_url(cohort), json={"ids": [mine, stray], "reason": "mistake"})
        assert (r.status_code, r.json()["code"]) == (404, "not_found")
    assert await _left() == {mine, foreign}


async def test_instructor_removes_only_their_own_fresh_rows(
    admin: httpx.AsyncClient, login_as: SignedIn
) -> None:
    ins = await login_as("ins", "instructor", branch="Душанбе")
    me = (await ins.get("/api/v1/auth/me")).json()["id"]
    cohort, _ = await past_cohort(admin, instructor_id=me)
    own = (await ins.post(f"{C}/{cohort['id']}/enrollments", json=NEW)).json()["id"]
    theirs = await enroll(admin, cohort, "Бобоев")
    graduated = (
        await ins.post(
            f"{C}/{cohort['id']}/enrollments", json={"new_student": {"full_name": "Саидов"}}
        )
    ).json()["id"]
    r = await admin.patch(f"{E}/{graduated}", json={"status": "выпускник"})
    assert r.status_code == 200, r.text
    r = await ins.post(_url(cohort), json={"ids": [own, theirs, graduated], "reason": "mistake"})
    assert r.status_code == 200, r.text
    assert r.json()["removed"] == 1
    assert {(s["id"], s["code"]) for s in r.json()["skipped"]} == {
        (theirs, "enrollment_not_yours"),
        (graduated, "enrollment_has_records"),
    }
    assert await _left() == {theirs, graduated}
    assert [row[1] for row in await sql(LOG)] == ["Добавлен по ошибке"]
    # the student they created goes with the row, as with a single removal
    assert await sql("SELECT count(*) FROM student WHERE full_name = 'Новиков Нур'") == [(0,)]


async def test_single_removal_needs_a_reason(admin: httpx.AsyncClient) -> None:
    cohort = await running_cohort(admin)
    e = await enroll(admin, cohort)
    for query in ("", "?reason=nope", "?reason=other"):
        assert (await admin.delete(f"{E}/{e}{query}")).status_code == 422, query
    assert await _left() == {e}
    r = await admin.delete(f"{E}/{e}", params={"reason": "other", "note": "тест"})
    assert r.status_code == 204, r.text
    assert [tuple(row[1:3]) for row in await sql(LOG)] == [("Другое", "тест")]


def test_the_log_sentence_says_why() -> None:
    diff = {
        "student": ["Алиев", None],
        "cohort": ["G-1", None],
        "reason": [None, "Дубликат"],
        "note": [None, "второй раз"],
    }
    text = sentence(Entry("К", "enrollment.delete", "enrollment", "Алиев (G-1)", diff))
    assert text == "К: студент Алиев убран из потока G-1; причина: Дубликат («второй раз»)"

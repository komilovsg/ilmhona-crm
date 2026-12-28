"""Removing students from a cohort, one or many, with a reason: the row is kept (payments, marks,
grade), hidden from everything live and listed among the cohort's removed ones until a restore."""

import asyncio
import uuid
from decimal import Decimal
from typing import Any

import httpx
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.audit.sentences import Entry, sentence
from tests.certs import make_template
from tests.conftest import SERVER_URL, TEST_DB, SignedIn, sql
from tests.edu import C
from tests.money import P, enroll, pay, running_cohort
from tests.reports import grade
from tests.test_attendance import NEW, E, past_cohort
from tests.test_attendance import enroll as enroll_early
from tests.test_certificate_registry import graduates, issue

LOG = (
    "SELECT entity_id, diff->'reason'->>1, diff->'note'->>1, diff->'student'->>1 "
    "FROM audit_log WHERE action = 'enrollment.remove'"
)


def _url(cohort: dict[str, Any]) -> str:
    return f"{C}/{cohort['id']}/enrollments/remove"


async def _live() -> set[str]:
    return {str(i) for (i,) in await sql("SELECT id FROM enrollment WHERE removed_at IS NULL")}


async def _listed(c: httpx.AsyncClient, cohort: dict[str, Any]) -> set[str]:
    return {e["id"] for e in (await c.get(f"{C}/{cohort['id']}/enrollments")).json()}


async def _removed(c: httpx.AsyncClient, cohort: dict[str, Any]) -> list[dict[str, Any]]:
    r = await c.get(f"{C}/{cohort['id']}/enrollments/removed")
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


async def _actions(action: str) -> int:
    return (await sql("SELECT count(*) FROM audit_log WHERE action = :a", a=action))[0][0]


# ---- remove ----------------------------------------------------------------------------------


async def test_manager_removes_several_each_logged_and_listed_as_removed(
    admin: httpx.AsyncClient, login_as: SignedIn
) -> None:
    cohort = await running_cohort(admin)
    names = ("Алиев", "Бобоев", "Саидов")
    ids = [await enroll(admin, cohort, name) for name in names]
    manager = await login_as("mgr", "manager", branch="Душанбе")
    r = await manager.post(_url(cohort), json={"ids": ids, "reason": "stopped", "note": " уехали "})
    assert (r.status_code, r.json()) == (200, {"removed": 3, "skipped": []})
    # nothing deleted: the rows stay, hidden
    assert (await sql("SELECT count(*) FROM enrollment"))[0][0] == 3
    assert await _live() == set() and await _listed(admin, cohort) == set()
    assert sorted(tuple(row) for row in await sql(LOG)) == sorted(
        (i, "Больше не ходит", "уехали", name) for i, name in zip(ids, names, strict=True)
    )
    removed = await _removed(manager, cohort)
    assert {r["id"] for r in removed} == set(ids)
    first = removed[0]
    assert first["reason"] == "stopped" and first["reason_label"] == "Больше не ходит"
    assert first["note"] == "уехали" and first["removed_by_name"] and first["removed_at"]
    assert first["paid"] == "0.00"
    # the cohort's count drops with them
    assert (await admin.get(f"{C}/{cohort['id']}")).json()["fill"]["enrolled"] == 0


async def test_removing_a_removed_row_again_changes_nothing(admin: httpx.AsyncClient) -> None:
    cohort = await running_cohort(admin)
    a = await enroll(admin, cohort, "Алиев")
    b = await enroll(admin, cohort, "Бобоев")
    assert (await admin.delete(f"{E}/{a}", params={"reason": "duplicate"})).status_code == 204
    assert (await admin.delete(f"{E}/{a}", params={"reason": "mistake"})).status_code == 204
    r = await admin.post(_url(cohort), json={"ids": [a, b], "reason": "duplicate"})
    assert r.json() == {
        "removed": 1,
        "skipped": [{"id": a, "student_name": "Алиев", "code": "already_removed"}],
    }
    assert await _actions("enrollment.remove") == 2
    assert (await sql("SELECT remove_reason FROM enrollment WHERE id = :i", i=a)) == [
        ("duplicate",)
    ]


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
    for query in ("", "?reason=nope", "?reason=other"):
        assert (await admin.delete(f"{E}/{e}{query}")).status_code == 422, query
    assert await _live() == {e}


async def test_an_id_from_another_cohort_refuses_the_batch(admin: httpx.AsyncClient) -> None:
    cohort = await running_cohort(admin, name="A")
    other = await running_cohort(admin, name="B")
    mine = await enroll(admin, cohort, "Алиев")
    foreign = await enroll(admin, other, "Бобоев")
    for stray in (foreign, str(uuid.uuid4())):
        r = await admin.post(_url(cohort), json={"ids": [mine, stray], "reason": "mistake"})
        assert (r.status_code, r.json()["code"]) == (404, "not_found")
    assert await _live() == {mine, foreign}


# ---- money -----------------------------------------------------------------------------------


async def test_a_removed_student_owes_nothing_but_their_payment_stays_in_the_money(
    admin: httpx.AsyncClient,
) -> None:
    cohort = await running_cohort(admin)
    paid = await enroll(admin, cohort, "Алиев")
    other = await enroll(admin, cohort, "Бобоев")
    await pay(admin, paid, confirm=True)
    debtors = (await admin.get(f"{P}/debtors")).json()
    assert {r["enrollment_id"] for r in debtors["items"]} == {paid, other}
    month = (await admin.get("/api/v1/dashboard/cards/month")).json()
    income = Decimal(month["income"])

    r = await admin.post(_url(cohort), json={"ids": [paid], "reason": "stopped"})
    assert r.json() == {"removed": 1, "skipped": []}

    after = (await admin.get(f"{P}/debtors")).json()
    assert {r["enrollment_id"] for r in after["items"]} == {other}
    assert Decimal(after["total_debt"]) == sum(Decimal(r["debt"]) for r in after["items"])
    assert Decimal(after["total_debt"]) < Decimal(debtors["total_debt"])
    now = (await admin.get("/api/v1/dashboard/cards/month")).json()
    assert Decimal(now["debt"]) == Decimal(after["total_debt"])
    assert Decimal(now["expected"]) < Decimal(month["expected"])
    # the money that came in stays: income, the payments list and its totals
    assert Decimal(now["income"]) == income
    payments = (await admin.get(P)).json()
    assert payments["summary"]["confirmed"] == "500.00"
    assert [(i["enrollment_id"], i["enrollment_removed"]) for i in payments["items"]] == [
        (paid, True)
    ]
    by_cohort = (await admin.get(f"{P}/by-cohort/{cohort['id']}")).json()
    assert [i["enrollment_id"] for i in by_cohort["items"]] == [other]
    assert by_cohort["enrolled"] == 1 and by_cohort["payers"] == 0
    assert (await _removed(admin, cohort))[0]["paid"] == "500.00"
    # no new money for a removed student
    r = await admin.post(
        P,
        json={
            "idempotency_key": str(uuid.uuid4()),
            "enrollment_id": paid,
            "month_no": 2,
            "amount": "500",
            "method": "alif",
            "paid_at": "2026-01-01",
        },
    )
    assert (r.status_code, r.json()["code"]) == (409, "payment_enrollment_removed")
    # and the form never offers them
    options = (await admin.get(f"{P}/options", params={"cohort_id": cohort["id"]})).json()
    assert [o["enrollment_id"] for o in options] == [other]


# ---- attendance, grade, restore --------------------------------------------------------------


async def test_removed_leaves_attendance_and_restore_brings_marks_and_grade_back(
    admin: httpx.AsyncClient,
) -> None:
    cohort, lessons = await past_cohort(admin)
    a = await enroll_early(admin, cohort, "Алиев")
    b = await enroll_early(admin, cohort, "Бобоев")
    r = await admin.put(f"/api/v1/lessons/{lessons[0]}/attendance/{a}", json={"present": True})
    assert r.status_code == 200, r.text
    await grade(admin, a, 20, 20)

    async def lesson() -> dict[str, Any]:
        return (await admin.get(f"/api/v1/lessons/{lessons[0]}/attendance")).json()  # type: ignore[no-any-return]

    async def unfilled_total() -> int:
        today = (await admin.get("/api/v1/me/today")).json()
        return next(i["total"] for i in today["unfilled"] if i["lesson_id"] == lessons[0])

    assert (await lesson())["total"] == 2 and await unfilled_total() == 2
    assert (await admin.delete(f"{E}/{a}", params={"reason": "mistake"})).status_code == 204

    assert [s["enrollment_id"] for s in (await lesson())["students"]] == [b]
    assert await unfilled_total() == 1
    grid = (await admin.get(f"{C}/{cohort['id']}/attendance")).json()
    assert [s["enrollment_id"] for s in grid["students"]] == [b]
    grades = (await admin.get(f"{C}/{cohort['id']}/grades")).json()
    assert [r["enrollment_id"] for r in grades["rows"]] == [b]
    # a removed row takes no mark, no grade, no status change
    r = await admin.put(f"/api/v1/lessons/{lessons[1]}/attendance/{a}", json={"present": True})
    assert r.status_code == 404
    assert (await admin.patch(f"{E}/{a}/grade", json={"scores": {"final": 1}})).status_code == 404
    assert (await admin.patch(f"{E}/{a}", json={"status": "отчислен"})).status_code == 404
    # the marks and the grade are still stored
    assert (await sql("SELECT count(*) FROM attendance WHERE enrollment_id = :e", e=a)) == [(1,)]

    r = await admin.post(f"{E}/{a}/restore")
    assert r.status_code == 200, r.text
    assert r.json()["id"] == a and r.json()["status"] == "активный"
    assert {s["enrollment_id"]: s["present"] for s in (await lesson())["students"]} == {
        a: True,
        b: None,
    }
    back = {
        r["enrollment_id"]: r
        for r in (await admin.get(f"{C}/{cohort['id']}/grades")).json()["rows"]
    }
    assert back[a]["scores"] == {"homework": 20, "final": 20}
    assert await _removed(admin, cohort) == []
    logged = await sql(
        "SELECT diff->'reason'->>0, diff->'student'->>1 FROM audit_log "
        "WHERE action = 'enrollment.restore'"
    )
    assert logged == [("Добавлен по ошибке", "Алиев")]
    # a second restore has nothing to do
    assert (await admin.post(f"{E}/{a}/restore")).status_code == 200
    assert await _actions("enrollment.restore") == 1


async def test_restore_is_refused_in_a_closed_cohort(admin: httpx.AsyncClient) -> None:
    cohort = await running_cohort(admin)
    e = await enroll(admin, cohort)
    await admin.delete(f"{E}/{e}", params={"reason": "stopped"})
    assert (await admin.post(f"{C}/{cohort['id']}/cancel")).status_code == 200
    r = await admin.post(f"{E}/{e}/restore")
    assert (r.status_code, r.json()["code"]) == (409, "restore_cohort_closed")
    assert await _live() == set()


async def test_enrolling_a_removed_student_brings_the_old_row_back(
    admin: httpx.AsyncClient,
) -> None:
    cohort = await running_cohort(admin)
    e = await enroll(admin, cohort, "Алиев")
    await pay(admin, e, confirm=True)
    await admin.delete(f"{E}/{e}", params={"reason": "moved"})
    student = (await sql("SELECT student_id FROM enrollment WHERE id = :i", i=e))[0][0]
    r = await admin.post(f"{C}/{cohort['id']}/enrollments", json={"student_id": str(student)})
    assert r.status_code == 201, r.text
    assert r.json()["id"] == e and r.json()["restored"] is True
    assert (await sql("SELECT count(*) FROM enrollment"))[0][0] == 1
    assert await _live() == {e} and await _actions("enrollment.restore") == 1


# ---- graduates and certificates --------------------------------------------------------------


async def test_a_removed_graduate_leaves_the_graduates_and_the_certificate_check(
    admin: httpx.AsyncClient,
) -> None:
    tid = await make_template()
    cohort, ids = await graduates(admin, 2)
    gone, stays = list(ids.values())
    assert (await admin.get("/api/v1/graduates/students")).json()["total"] == 2
    await admin.delete(f"{E}/{gone}", params={"reason": "duplicate"})
    assert (await admin.get("/api/v1/graduates/students")).json()["total"] == 1
    check = (await admin.get(f"{C}/{cohort['id']}/certificates/check")).json()
    assert [i["enrollment_id"] for i in check["items"]] == [stays]
    r = await issue(admin, cohort, tid, [gone])
    assert (r.status_code, r.json()["code"]) == (404, "not_found")
    r = await admin.post(f"{E}/{gone}/certificate", json={"template_id": tid})
    assert r.status_code == 404
    # a finished cohort keeps it removed until it is reopened
    assert (await admin.post(f"{E}/{gone}/restore")).json()["code"] == "restore_cohort_closed"
    await sql("ALTER SEQUENCE certificate_no_seq RESTART")


# ---- students --------------------------------------------------------------------------------


async def test_the_student_card_shows_the_removal_and_a_duplicate_can_be_deleted(
    admin: httpx.AsyncClient,
) -> None:
    cohort = await running_cohort(admin)
    dup = await enroll(admin, cohort, "Дубль")
    paid = await enroll(admin, cohort, "Платил")
    await pay(admin, paid)
    r = await admin.post(_url(cohort), json={"ids": [dup, paid], "reason": "duplicate"})
    assert r.json()["removed"] == 2
    dup_student, paid_student = [
        (await sql("SELECT student_id FROM enrollment WHERE id = :i", i=i))[0][0]
        for i in (dup, paid)
    ]
    card = (await admin.get(f"/api/v1/students/{dup_student}")).json()
    assert card["status"] == "без зачисления" and card["enrollments_count"] == 0
    assert card["enrollments"][0]["remove_reason"] == "Дубликат"
    # the duplicate goes with its removed row; a student with a payment stays
    assert (await admin.delete(f"/api/v1/students/{dup_student}")).status_code == 204
    r = await admin.delete(f"/api/v1/students/{paid_student}")
    assert (r.status_code, r.json()["code"]) == (409, "student_in_use")
    assert await sql("SELECT id FROM enrollment") == [(uuid.UUID(paid),)]


# ---- the instructor --------------------------------------------------------------------------


async def test_instructor_takes_back_only_their_own_fresh_rows_and_restores_nothing(
    admin: httpx.AsyncClient, login_as: SignedIn
) -> None:
    ins = await login_as("ins", "instructor", branch="Душанбе")
    me = (await ins.get("/api/v1/auth/me")).json()["id"]
    cohort, _ = await past_cohort(admin, instructor_id=me)
    own = (await ins.post(f"{C}/{cohort['id']}/enrollments", json=NEW)).json()["id"]
    theirs = await enroll_early(admin, cohort, "Бобоев")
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
    # their own mistaken add is deleted for good, with the student they created
    assert await sql("SELECT id FROM enrollment WHERE id = :i", i=own) == []
    assert await sql("SELECT count(*) FROM student WHERE full_name = 'Новиков Нур'") == [(0,)]
    assert await _actions("enrollment.delete") == 1
    await admin.delete(f"{E}/{theirs}", params={"reason": "stopped"})
    assert (await ins.post(f"{E}/{theirs}/restore")).status_code == 403
    assert await _live() == {graduated}


# ---- the log ---------------------------------------------------------------------------------


def test_the_log_sentences_say_why() -> None:
    diff = {
        "student": [None, "Алиев"],
        "cohort": [None, "G-1"],
        "reason": [None, "Дубликат"],
        "note": [None, "второй раз"],
        "payments": [None, 2],
    }
    text = sentence(Entry("К", "enrollment.remove", "enrollment", "Алиев (G-1)", diff))
    assert text == (
        "К: студент Алиев убран из потока G-1; причина: Дубликат («второй раз»); "
        "оплаты сохранены: 2"
    )
    back = {"student": [None, "Алиев"], "cohort": [None, "G-1"], "reason": ["Дубликат", None]}
    text = sentence(Entry(None, "enrollment.restore", "enrollment", "Алиев (G-1)", back))
    assert text == "Система: студент Алиев возвращён в поток G-1"
    # entries written before the removal was soft still read
    old = {"student": ["Алиев", None], "cohort": ["G-1", None], "reason": [None, "Дубликат"]}
    text = sentence(Entry("К", "enrollment.delete", "enrollment", "Алиев (G-1)", old))
    assert text == "К: студент Алиев убран из потока G-1; причина: Дубликат"


# ---- migration -------------------------------------------------------------------------------


async def test_migration_0044_up_down_up() -> None:
    cfg = Config("alembic.ini")
    name = f"{TEST_DB}_mig_rm"
    url = SERVER_URL.set(database=name)
    server = create_async_engine(SERVER_URL.set(database="postgres"), isolation_level="AUTOCOMMIT")
    async with server.connect() as conn:
        await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        await conn.execute(text(f'CREATE DATABASE "{name}"'))
    cfg.set_main_option("sqlalchemy.url", url.render_as_string(hide_password=False))
    engine = create_async_engine(url)

    async def columns() -> set[str]:
        async with engine.connect() as conn:
            rows = await conn.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'enrollment' AND column_name LIKE 'remove%'"
                )
            )
            return set(rows.scalars())

    try:
        await asyncio.to_thread(command.upgrade, cfg, "head")
        assert await columns() == {"removed_at", "removed_by", "remove_reason", "remove_note"}
        async with engine.connect() as conn:
            check = await conn.execute(
                text(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conname = 'enrollment_removed_reason_check'"
                )
            )
            assert "removed_at IS NULL" in check.scalar_one()
        await asyncio.to_thread(command.downgrade, cfg, "0043")
        assert await columns() == set()
        await asyncio.to_thread(command.upgrade, cfg, "head")
        assert len(await columns()) == 4
    finally:
        await engine.dispose()
        async with server.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        await server.dispose()

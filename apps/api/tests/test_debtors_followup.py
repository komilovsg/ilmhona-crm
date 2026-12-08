"""Debtors tab: cohort-status / work-status filters, groups, follow-up log, export columns."""

import asyncio
from datetime import timedelta
from io import BytesIO
from typing import Any

import httpx
import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from openpyxl import load_workbook
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.audit.sentences import Entry, sentence
from app.cohorts.status import today
from tests.conftest import SERVER_URL, TEST_DB, SignedIn, make_role, sql
from tests.money import P, enroll, manager_role, pay, running_cohort


def F(enrollment: str) -> str:
    return f"{P}/debtors/{enrollment}/followups"


async def _finish(cohort: dict[str, Any]) -> None:
    await sql("UPDATE cohort SET status = 'завершён' WHERE id = :i", i=cohort["id"])


async def _setup(admin: httpx.AsyncClient) -> dict[str, Any]:
    """Two active cohorts (A owes more) and one finished one, each with debtors."""
    a = await running_cohort(admin, name="A", back=1, weeks=20, price=500)
    b = await running_cohort(admin, name="B", back=1, weeks=20, price=300)
    old = await running_cohort(admin, name="Old", back=1, weeks=20, price=200)
    ids = {
        "a1": await enroll(admin, a, "Азизов"),
        "a2": await enroll(admin, a, "Бахтиёров"),
        "b1": await enroll(admin, b, "Вахобов"),
        "old1": await enroll(admin, old, "Давлатов"),
    }
    await _finish(old)
    return {"a": a, "b": b, "old": old, **ids}


async def test_cohort_state_filter_matches_sql_and_default_is_active(
    admin: httpx.AsyncClient,
) -> None:
    s = await _setup(admin)
    codes = {k: s[k]["code"] for k in ("a", "b", "old")}

    async def seen(**params: str) -> set[str]:
        items = (await admin.get(f"{P}/debtors", params={"page_size": 100, **params})).json()
        return {g["cohort_code"] for g in items["groups"]}

    active = {
        r[0] for r in await sql("SELECT code FROM cohort WHERE status IN ('набор','активный')")
    }
    done = {r[0] for r in await sql("SELECT code FROM cohort WHERE status = 'завершён'")}
    assert await seen() == await seen(state="active") == active & set(codes.values())
    assert await seen(state="done") == done & set(codes.values()) == {codes["old"]}
    assert await seen(state="all") == set(codes.values())
    # the export follows the same default
    x = load_workbook(BytesIO((await admin.get(f"{P}/debtors/export")).content))
    assert {r[0].value for r in list(x["По потокам"].iter_rows())[1:-1]} == set(
        codes[k] for k in ("a", "b")
    )


async def test_groups_sum_to_rows_and_list_total_biggest_first(admin: httpx.AsyncClient) -> None:
    s = await _setup(admin)
    body = (await admin.get(f"{P}/debtors", params={"page_size": 100})).json()
    groups, items = body["groups"], body["items"]
    assert [g["cohort_code"] for g in groups] == [s["a"]["code"], s["b"]["code"]]
    assert [g["debtors"] for g in groups] == [2, 1]
    for g in groups:
        mine = [i for i in items if i["cohort_id"] == g["cohort_id"]]
        assert g["debtors"] == len(mine)
        assert float(g["debt"]) == pytest.approx(sum(float(i["debt"]) for i in mine))
    assert sum(g["debtors"] for g in groups) == body["total"]
    assert sum(float(g["debt"]) for g in groups) == pytest.approx(float(body["total_debt"]))
    # rows come grouped, in the groups' order
    assert [i["cohort_id"] for i in items] == [
        g["cohort_id"] for g in groups for _ in range(g["debtors"])
    ]


async def test_followup_chip_overdue_and_work_filter(admin: httpx.AsyncClient) -> None:
    s = await _setup(admin)
    day = today()
    r = await admin.post(
        F(s["a1"]),
        json={
            "result": "обещал оплатить",
            "promised_date": str(day - timedelta(days=1)),
            "note": "завтра",
        },
    )
    assert r.status_code == 201, r.text
    await admin.post(
        F(s["a2"]),
        json={"result": "обещал оплатить", "promised_date": str(day + timedelta(days=3))},
    )
    await admin.post(F(s["b1"]), json={"result": "не ответил"})

    async def names(work: str) -> list[str]:
        r = await admin.get(f"{P}/debtors", params={"work": work, "page_size": 100})
        return sorted(i["student_name"] for i in r.json()["items"])

    assert await names("all") == ["Азизов", "Бахтиёров", "Вахобов"]
    assert await names("overdue") == ["Азизов"]
    assert await names("promised") == ["Бахтиёров"]
    assert await names("unreachable") == ["Вахобов"]
    assert await names("none") == []
    rows = {
        i["student_name"]: i
        for i in (await admin.get(f"{P}/debtors", params={"page_size": 100})).json()["items"]
    }
    assert rows["Азизов"]["work_state"] == "overdue"
    assert rows["Азизов"]["followup"]["note"] == "завтра"
    # a later contact replaces the promise: the newest one is the status
    await admin.post(F(s["a1"]), json={"result": "дозвонился"})
    assert await names("overdue") == []
    log = (await admin.get(F(s["a1"]))).json()
    assert [f["result"] for f in log] == ["дозвонился", "обещал оплатить"]
    # a paid-up student is no debtor any more, so no overdue promise either
    await pay(admin, s["a2"], month=1, amount=500, confirm=True)
    await pay(admin, s["a2"], month=2, amount=500, confirm=True)
    assert "Бахтиёров" not in await names("all")
    assert (await admin.get(f"{P}/debtors", params={"work": "bad"})).status_code == 422


async def test_followup_validation(admin: httpx.AsyncClient) -> None:
    s = await _setup(admin)
    for body in (
        {"result": "обещал оплатить"},
        {"result": "не ответил", "promised_date": str(today())},
        {"result": "что-то"},
        {"result": "другое", "note": "x" * 501},
    ):
        assert (await admin.post(F(s["a1"]), json=body)).status_code == 422, body


async def test_followup_rights_and_scope(login_as: SignedIn, admin: httpx.AsyncClient) -> None:
    dushanbe = await running_cohort(admin, name="D", back=1, weeks=20)
    istar = await running_cohort(admin, name="I", back=1, weeks=20, branch="Истаравшан")
    ed = await enroll(admin, dushanbe, "Душанбинец")
    ei = await enroll(admin, istar, "Истаравшанец", branch="Истаравшан")
    anna = await login_as("anna", await manager_role(), branch="Душанбе")
    assert (await anna.post(F(ed), json={"result": "дозвонился"})).status_code == 201
    assert (await anna.get(F(ed))).status_code == 200
    assert (await anna.post(F(ei), json={"result": "дозвонился"})).status_code == 404
    assert (await anna.get(F(ei))).status_code == 404
    ins = await login_as("ins", "instructor")
    assert (await ins.post(F(ed), json={"result": "дозвонился"})).status_code == 403
    assert (await ins.get(F(ed))).status_code == 403
    viewer = await login_as("view", await make_role("Бухгалтер", {"payments": "view"}))
    assert (await viewer.get(F(ed))).status_code == 200
    assert (await viewer.post(F(ed), json={"result": "дозвонился"})).status_code == 403
    # a manager sees only the follow-ups of her own branch's debtors
    row = (await anna.get(f"{P}/debtors", params={"state": "all"})).json()["items"]
    assert [i["student_name"] for i in row] == ["Душанбинец"]
    assert row[0]["followup"]["user_name"]


async def test_followup_audit_sentence_and_export_columns(admin: httpx.AsyncClient) -> None:
    s = await _setup(admin)
    until = today() + timedelta(days=5)
    await admin.post(
        F(s["a1"]),
        json={"result": "обещал оплатить", "promised_date": str(until), "note": "позвонит =SUM(1)"},
    )
    rows = await sql(
        "SELECT action, entity, label, diff FROM audit_log WHERE entity = 'debt_followup'"
    )
    assert len(rows) == 1
    a, en, lab, d = rows[0]
    assert lab == f"Азизов ({s['a']['code']})"
    assert sentence(Entry("Анна", a, en, lab, d)) == (
        f"Анна: отметил звонок должнику {lab}: обещал оплатить до {until:%d.%m}"
    )
    assert (await admin.get("/api/v1/audit", params={"section": "payments"})).json()["total"] == 1
    x = load_workbook(BytesIO((await admin.get(f"{P}/debtors/export")).content))["Должники"]
    table = [tuple(c.value for c in row) for row in x.iter_rows()]
    assert table[0][-4:] == ("Последний контакт", "Результат", "Обещал до", "Заметка")
    mine = next(r for r in table if r[0] == "Азизов")
    assert mine[-3] == "обещал оплатить" and mine[-2].date() == until
    assert mine[-1] == "'" + "позвонит =SUM(1)" or mine[-1] == "позвонит =SUM(1)"
    assert mine[-4] is not None
    other = next(r for r in table if r[0] == "Бахтиёров")
    assert other[-4:] == (None, None, None, None)
    # the work filter narrows the export too
    only = load_workbook(
        BytesIO((await admin.get(f"{P}/debtors/export", params={"work": "none"})).content)
    )["Должники"]
    assert {r[0].value for r in list(only.iter_rows())[1:]} == {"Бахтиёров", "Вахобов"}


async def test_dashboard_debtor_tile_equals_both_linked_lists(admin: httpx.AsyncClient) -> None:
    await _setup(admin)
    r = await admin.get("/api/v1/dashboard/cards/queues")
    assert r.status_code == 200, r.text
    tile = next(t for t in r.json()["tiles"] if t["key"] == "debtors")
    every = (await admin.get(f"{P}/debtors", params={"state": "all", "page_size": 1})).json()
    active = (await admin.get(f"{P}/debtors", params={"page_size": 1})).json()
    assert tile["count"] == every["total"] == 4
    assert float(tile["sum"]) == pytest.approx(float(every["total_debt"]))
    assert tile["active_count"] == active["total"] == 3
    assert float(tile["active_sum"]) == pytest.approx(float(active["total_debt"]))


async def test_sort_by_debt_puts_the_biggest_debtor_first(admin: httpx.AsyncClient) -> None:
    s = await _setup(admin)  # A: 2 x 1000, B: 1 x 600
    big = await running_cohort(admin, name="Big", back=1, weeks=20, price=600)  # owes 1200 alone
    rich = await enroll(admin, big, "Крупнов")
    grouped = (await admin.get(f"{P}/debtors", params={"page_size": 5})).json()["items"]
    assert grouped[0]["enrollment_id"] != rich  # the biggest group comes first by default
    top = (await admin.get(f"{P}/debtors", params={"sort": "debt", "page_size": 5})).json()
    debts = [float(i["debt"]) for i in top["items"]]
    assert top["items"][0]["enrollment_id"] == rich and debts == sorted(debts, reverse=True)
    assert top["total"] == 4 and s["a"]["code"]  # the finished cohort's debtor is not active
    assert (await admin.get(f"{P}/debtors", params={"sort": "x"})).status_code == 422


async def test_migration_0040_up_down_up_and_single_head() -> None:
    cfg = Config("alembic.ini")
    assert ScriptDirectory.from_config(cfg).get_heads() == ["0040"]
    name = f"{TEST_DB}_mig_fu"
    url = SERVER_URL.set(database=name)
    server = create_async_engine(SERVER_URL.set(database="postgres"), isolation_level="AUTOCOMMIT")
    async with server.connect() as conn:
        await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        await conn.execute(text(f'CREATE DATABASE "{name}"'))
    cfg.set_main_option("sqlalchemy.url", url.render_as_string(hide_password=False))
    engine = create_async_engine(url)

    async def exists() -> bool:
        async with engine.connect() as conn:
            return bool(
                (await conn.execute(text("SELECT to_regclass('public.debt_followup')"))).scalar()
            )

    try:
        await asyncio.to_thread(command.upgrade, cfg, "head")
        assert await exists()
        await asyncio.to_thread(command.downgrade, cfg, "0039")
        assert not await exists()
        await asyncio.to_thread(command.upgrade, cfg, "head")
        assert await exists()
    finally:
        await engine.dispose()
        async with server.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        await server.dispose()

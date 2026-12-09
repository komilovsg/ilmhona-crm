"""A student's standing discount: the month costs the cohort's price minus the percent, every
month, in every number; a payment's own discount never takes more than what is left of the month,
and a month covered by a discount alone is «Бесплатно»."""

import asyncio
import uuid
from decimal import Decimal
from io import BytesIO
from typing import Any

import httpx
import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from openpyxl import load_workbook
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from app.cohorts.status import today
from app.core.db import sessionmaker
from app.metrics.money import discounted
from tests.conftest import SERVER_URL, TEST_DB, SignedIn, make_role, sql
from tests.edu import C, make_student
from tests.money import P, cohort_money, enroll, manager_role, money_of, pay, running_cohort
from tests.test_donors import donor, enroll_donor, last_sentence, mixed

D = "/api/v1/dashboard"


async def discount(
    c: httpx.AsyncClient,
    e: str,
    percent: int | None,
    note: str | None = "сотрудник",
    version: int | None = None,
    **kw: Any,
) -> httpx.Response:
    body: dict[str, Any] = {"donor_id": None, "discount_percent": percent, "discount_note": note}
    headers = {"X-Record-Version": str(version)} if version is not None else {}
    return await c.patch(f"/api/v1/enrollments/{e}/funding", json={**body, **kw}, headers=headers)


async def month(c: httpx.AsyncClient, e: str, month_no: int = 1) -> dict[str, Any]:
    r = await c.get(f"{P}/month", params={"enrollment_id": e, "month_no": month_no})
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


def payment(e: str, **kw: Any) -> dict[str, Any]:
    return {
        "idempotency_key": str(uuid.uuid4()),
        "enrollment_id": e,
        "month_no": 1,
        "amount": "0",
        "method": "наличные",
        "paid_at": today().isoformat(),
        **kw,
    }


async def debtor_ids(c: httpx.AsyncClient) -> set[str]:
    r = await c.get(f"{P}/debtors", params={"page_size": 100, "state": "all"})
    assert r.status_code == 200, r.text
    return {x["enrollment_id"] for x in r.json()["items"]}


# ---- the standing discount in the money ----------------------------------------------------


async def test_800_with_50_percent_pays_400_and_owes_nothing(admin: httpx.AsyncClient) -> None:
    cohort = await running_cohort(admin, price=800, back=0)
    e = await enroll(admin, cohort, "Со скидкой")
    full = await enroll(admin, cohort, "Без скидки")
    r = await discount(admin, e, 50)
    assert r.status_code == 200, r.text
    assert (r.json()["discount_percent"], r.json()["discount_note"]) == (50, "сотрудник")
    assert r.json()["price_month"] == "400.00"
    await pay(admin, e, amount=400, confirm=True)
    await pay(admin, full, amount=400, confirm=True)
    money = await cohort_money(admin, cohort)
    m, other = money_of(money, e), money_of(money, full)
    assert (m["price_month"], m["discount_percent"]) == ("400.00", 50)
    assert (m["expected"], m["paid"], m["debt"], m["paid_months"]) == (
        "400.00",
        "400.00",
        "0.00",
        [1],
    )
    state = m["month_states"][0]
    assert (state["state"], state["price"], state["remaining"], state["free"]) == (
        "оплачен",
        "400.00",
        "0.00",
        False,
    )
    # the same 400 without a discount is a part of the month
    assert (other["debt"], other["month_states"][0]["state"]) == ("400.00", "частично")
    assert await debtor_ids(admin) == {full}
    s = await month(admin, e)
    assert (s["price"], s["cohort_price"], s["student_discount_percent"], s["full"]) == (
        "400.00",
        "800.00",
        50,
        True,
    )
    r = await admin.get(f"{P}/enrollment/{e}")
    assert (r.json()["price_month"], r.json()["cohort_price_month"]) == ("400.00", "800.00")
    assert (r.json()["discount_percent"], r.json()["debt"]) == (50, "0.00")
    # nothing more fits the month, and the dashboard's debt is the other student's
    r = await admin.post(P, json=payment(e, amount="1"))
    assert (r.status_code, r.json()["code"]) == (409, "month_already_paid")
    listed = (await admin.get(f"{C}/{cohort['id']}/enrollments")).json()
    assert {x["id"]: x["price_month"] for x in listed} == {e: "400.00", full: "800.00"}
    assert (await admin.get(f"{P}/debtors")).json()["total_debt"] == "400.00"


async def test_the_form_offers_the_discounted_price_and_caps_at_it(
    admin: httpx.AsyncClient,
) -> None:
    cohort = await running_cohort(admin, price=800, back=0)
    e = await enroll(admin, cohort)
    assert (await discount(admin, e, 50)).status_code == 200
    option = (await admin.get(f"{P}/options", params={"enrollment_id": e})).json()[0]
    assert (option["price_month"], option["cohort_price_month"], option["discount_percent"]) == (
        "400.00",
        "800.00",
        50,
    )
    assert option["due_months"] == [{"month_no": 1, "remaining": "400.00", "awaiting": False}]
    r = await admin.post(P, json=payment(e, amount="401"))
    assert (r.status_code, r.json()["code"]) == (409, "month_overpaid")
    assert r.json()["params"]["remaining"] == "400.00"
    await pay(admin, e, amount=400)
    option = (await admin.get(f"{P}/options", params={"enrollment_id": e})).json()[0]
    assert option["full_months"] == [1]


async def test_33_percent_rounds_to_the_cent_the_same_in_sql_and_python(
    admin: httpx.AsyncClient,
) -> None:
    assert discounted(Decimal("1000.00"), 33) == Decimal("670.00")
    assert discounted(Decimal("333.33"), 33) == Decimal("223.33")  # 109.9989 -> 110.00 off
    assert discounted(Decimal("0.50"), 1) == Decimal("0.49")  # 0.005 -> 0.01 off (half up)
    assert discounted(Decimal("800.00"), None) == Decimal("800.00")
    cohort = await running_cohort(admin, price=1000, back=0)
    e = await enroll(admin, cohort)
    assert (await discount(admin, e, 33)).json()["price_month"] == "670.00"
    for price, want in (("1000.00", "670.00"), ("333.33", "223.33"), ("0.50", "0.49")):
        await sql(
            "UPDATE cohort SET price_month = :p WHERE id = :i", p=Decimal(price), i=cohort["id"]
        )
        percent = 1 if price == "0.50" else 33
        await sql("UPDATE enrollment SET discount_percent = :n WHERE id = :i", n=percent, i=e)
        # the debtors list reads the price in SQL, the cohort's money in Python
        row = (await admin.get(f"{P}/debtors", params={"page_size": 100})).json()["items"][0]
        m = money_of(await cohort_money(admin, cohort), e)
        assert row["price_month"] == m["price_month"] == want, price
        assert row["debt"] == m["debt"] == row["expected"] == m["expected"] == want, price


async def test_a_discount_set_after_payments_leaves_them_and_never_goes_negative(
    admin: httpx.AsyncClient,
) -> None:
    cohort = await running_cohort(admin, price=800, back=1)  # months 1 and 2 are owed
    e = await enroll(admin, cohort)
    first = await pay(admin, e, month=1, amount=800, confirm=True)
    await pay(admin, e, month=2, amount=300, confirm=True)
    assert (await discount(admin, e, 50)).status_code == 200
    m = money_of(await cohort_money(admin, cohort), e)
    one, two = m["month_states"][:2]
    assert (one["state"], one["remaining"], one["overpaid"], one["paid"]) == (
        "оплачен",
        "0.00",
        "400.00",
        "800.00",
    )
    assert (two["state"], two["remaining"]) == ("частично", "100.00")
    assert (m["expected"], m["paid"], m["debt"]) == ("800.00", "1100.00", "0.00")
    stored = (await admin.get(f"{P}/{first['id']}")).json()
    assert (stored["amount"], stored["status"]) == ("800.00", "подтверждено")
    s = await month(admin, e)
    assert (s["remaining"], s["overpaid"], s["full"]) == ("0.00", "400.00", True)
    assert e not in await debtor_ids(admin)
    over = (await admin.get(f"{D}/cards/queues")).status_code
    assert over == 200
    # removing the discount brings the full price back
    assert (await discount(admin, e, None, None)).json()["price_month"] == "800.00"
    m = money_of(await cohort_money(admin, cohort), e)
    assert (m["debt"], m["month_states"][0]["overpaid"]) == ("500.00", "0.00")


async def test_a_payment_discount_counts_from_the_students_price(
    admin: httpx.AsyncClient,
) -> None:
    cohort = await running_cohort(admin, price=800, back=0)
    e = await enroll(admin, cohort)
    assert (await discount(admin, e, 50)).status_code == 200
    r = await admin.post(P, json=payment(e, amount="320", discount_percent=20, note="акция"))
    assert r.status_code == 201, r.text
    assert (r.json()["amount"], r.json()["discount_amount"]) == ("320.00", "80.00")  # 20 % of 400
    s = await month(admin, e)
    assert (s["paid"], s["discount"], s["remaining"], s["full"], s["free"]) == (
        "320.00",
        "80.00",
        "0.00",
        True,
        False,
    )
    await admin.post(f"{P}/{r.json()['id']}/confirm")
    m = money_of(await cohort_money(admin, cohort), e)
    assert (m["paid"], m["discount"], m["debt"], m["paid_months"]) == (
        "320.00",
        "80.00",
        "0.00",
        [1],
    )


# ---- setting it: rules, rights, version, audit ---------------------------------------------


async def test_100_percent_is_free_not_a_discount_and_a_reason_is_required(
    admin: httpx.AsyncClient,
) -> None:
    cohort = await running_cohort(admin, price=800)
    e = await enroll(admin, cohort)
    r = await discount(admin, e, 100)
    assert (r.status_code, r.json()["code"]) == (422, "enrollment_discount_full")
    assert r.json()["errors"] == [
        {"loc": ["body", "discount_percent"], "code": "enrollment_discount_full"}
    ]
    for bad in (-1, 101):
        assert (await discount(admin, e, bad)).status_code == 422, bad
    for note in (None, "", "   "):
        r = await discount(admin, e, 30, note)
        assert (r.status_code, r.json()["code"]) == (422, "enrollment_discount_reason"), note
        assert r.json()["errors"][0]["loc"] == ["body", "discount_note"]
    assert (await discount(admin, e, 30, "x" * 501)).status_code == 422
    assert await sql("SELECT discount_percent FROM enrollment WHERE id = :i", i=e) == [(None,)]
    # 0 is «no discount»
    assert (await discount(admin, e, 30)).status_code == 200
    r = await discount(admin, e, 0, None)
    assert (r.status_code, r.json()["discount_percent"], r.json()["discount_note"]) == (
        200,
        None,
        None,
    )
    async with sessionmaker() as db:
        with pytest.raises(IntegrityError):
            await db.execute(
                text("UPDATE enrollment SET discount_percent = 100 WHERE id = :i"), {"i": e}
            )


async def test_no_discount_with_a_donor_free_or_where_nobody_pays(
    admin: httpx.AsyncClient,
) -> None:
    d = await donor(admin, "Фонд")
    cohort = await mixed(admin, d, name="M", price=800)
    funded = await enroll_donor(admin, cohort, "Донорский", d)
    r = await discount(admin, funded, 50, donor_id=d)
    assert (r.status_code, r.json()["code"]) == (422, "enrollment_discount_payer")
    assert r.json()["errors"][0]["loc"] == ["body", "discount_percent"]
    e = await enroll(admin, cohort, "Платник")
    r = await discount(admin, e, 50, not_paying=True)
    assert (r.status_code, r.json()["code"]) == (422, "enrollment_discount_payer")
    async with sessionmaker() as db:
        with pytest.raises(IntegrityError):
            await db.execute(
                text("UPDATE enrollment SET discount_percent = 50 WHERE id = :i"), {"i": funded}
            )
    # a donor's student moved to paying with a discount: one step, the debt from this month
    r = await discount(admin, funded, 25)
    assert r.status_code == 200, r.text
    assert (r.json()["donor_id"], r.json()["price_month"]) == (None, "600.00")
    assert r.json()["pays_from"] is not None
    text_ = await last_sentence("enrollment.funding")
    assert "Донор: Фонд → Платит сам; поставил скидку 25 % (причина: сотрудник)" in text_
    # marking the student free, or giving a donor, removes the discount
    r = await admin.patch(
        f"/api/v1/enrollments/{funded}/funding", json={"donor_id": None, "not_paying": True}
    )
    assert (r.status_code, r.json()["discount_percent"]) == (200, None)
    assert "учится бесплатно; убрал скидку" in await last_sentence("enrollment.funding")
    free = await running_cohort(admin, name="F", funding="бесплатный")
    r = await discount(admin, await enroll(admin, free, "В бесплатном"), 50)
    assert (r.status_code, r.json()["code"]) == (422, "enrollment_discount_funding")
    # a cohort that becomes «донор» drops the discounts with the «Бесплатно» marks
    assert (await discount(admin, e, 50)).status_code == 200
    r = await admin.patch(f"{C}/{cohort['id']}", json={"funding": "донор"})
    assert r.status_code == 200, r.text
    rows = await sql(
        "SELECT donor_id, discount_percent, discount_note FROM enrollment WHERE id = :i", i=e
    )
    assert (str(rows[0][0]), rows[0][1], rows[0][2]) == (d, None, None)


async def test_enroll_with_a_discount(admin: httpx.AsyncClient, login_as: SignedIn) -> None:
    ins = await login_as("ins", "instructor", branch="Душанбе")
    me = (await ins.get("/api/v1/auth/me")).json()["id"]
    cohort = await running_cohort(admin, price=800, back=0, instructor_id=me, capacity=30)
    url = f"{C}/{cohort['id']}/enrollments"
    sid = await make_student("Сразу со скидкой")
    body = {"student_id": str(sid), "discount_percent": 50, "discount_note": "брат студента"}
    r = await admin.post(url, json={**body, "discount_note": " "})
    assert (r.status_code, r.json()["code"]) == (422, "enrollment_discount_reason")
    r = await admin.post(url, json={**body, "discount_percent": 100})
    assert (r.status_code, r.json()["code"]) == (422, "enrollment_discount_full")
    r = await admin.post(url, json={**body, "not_paying": True})
    assert (r.status_code, r.json()["code"]) == (422, "enrollment_discount_payer")
    r = await admin.post(url, json=body)
    assert r.status_code == 201, r.text
    assert (r.json()["discount_percent"], r.json()["price_month"]) == (50, "400.00")
    assert "(скидка 50 %, причина: брат студента)" in await last_sentence("enrollment.create")
    m = money_of(await cohort_money(admin, cohort), r.json()["id"])
    assert (m["expected"], m["debt"]) == ("400.00", "400.00")
    # an instructor adds students to their own cohort, but never decides the price
    new = {"new_student": {"full_name": "Новичок Инструктора"}}
    r = await ins.post(url, json={**new, "discount_percent": 50, "discount_note": "друг"})
    assert r.status_code == 403, r.text
    assert (await ins.post(url, json=new)).status_code == 201
    assert await sql("SELECT count(*) FROM enrollment WHERE discount_percent IS NOT NULL") == [(1,)]


async def test_rights_scope_and_stale_version(admin: httpx.AsyncClient, login_as: SignedIn) -> None:
    ins = await login_as("ins", "instructor", branch="Душанбе")
    me = (await ins.get("/api/v1/auth/me")).json()["id"]
    cohort = await running_cohort(admin, price=800, instructor_id=me)
    e = await enroll(admin, cohort)
    assert (await discount(ins, e, 50)).status_code == 403
    istar = await running_cohort(admin, name="I", branch="Истаравшан", price=800)
    ei = await enroll(admin, istar, "Чужой Студент", branch="Истаравшан")
    anna = await login_as("anna", await manager_role(), branch="Душанбе")
    assert (await discount(anna, ei, 50)).status_code == 404
    role = await make_role("Просмотр потоков", {"cohorts": "view", "payments": "change"})
    viewer = await login_as("vera", role, branch="Душанбе")
    assert (await discount(viewer, e, 50)).status_code == 403
    assert await sql("SELECT count(*) FROM enrollment WHERE discount_percent IS NOT NULL") == [(0,)]
    # the manager of the branch may; a second save from the old version is a conflict
    version = (await sql("SELECT version FROM enrollment WHERE id = :i", i=e))[0][0]
    assert (await discount(anna, e, 30)).status_code == 200
    r = await discount(anna, e, 50, version=version)
    assert (r.status_code, r.json()["code"]) == (409, "stale_version")
    # also when the stale request «only» keeps the payer: it would have removed the discount
    r = await anna.patch(
        f"/api/v1/enrollments/{e}/funding",
        json={"donor_id": None},
        headers={"X-Record-Version": str(version)},
    )
    assert (r.status_code, r.json()["code"]) == (409, "stale_version")
    r = await anna.patch(
        f"/api/v1/enrollments/{e}/funding", json={"donor_id": None}, no_version=True
    )
    assert (r.status_code, r.json()["code"]) == (428, "version_required")
    assert await sql("SELECT discount_percent FROM enrollment WHERE id = :i", i=e) == [(30,)]


async def test_audit_sentences(admin: httpx.AsyncClient) -> None:
    cohort = await running_cohort(admin, price=800)
    e = await enroll(admin, cohort, "Алиев Алишер")
    whom = f"студенту Алиев Алишер в потоке {cohort['code']}"
    assert (await discount(admin, e, 30, "многодетная семья")).status_code == 200
    text_ = await last_sentence("enrollment.funding")
    assert text_.endswith(f": поставил скидку 30 % (причина: многодетная семья) {whom}"), text_
    count = await sql("SELECT count(*) FROM audit_log WHERE action = 'enrollment.funding'")
    assert (await discount(admin, e, 30, "многодетная семья")).status_code == 200  # no change
    assert await sql("SELECT count(*) FROM audit_log WHERE action = 'enrollment.funding'") == count
    assert (await discount(admin, e, 50, "решение директора")).status_code == 200
    text_ = await last_sentence("enrollment.funding")
    assert text_.endswith(f": изменил скидку с 30 % на 50 % (причина: решение директора) {whom}"), (
        text_
    )
    assert (await discount(admin, e, 50, "приказ № 7")).status_code == 200
    text_ = await last_sentence("enrollment.funding")
    assert text_.endswith(f": изменил причину скидки: приказ № 7 {whom}"), text_
    # «Платит сам» (a request without the discount) clears it
    r = await admin.patch(f"/api/v1/enrollments/{e}/funding", json={"donor_id": None})
    assert (r.status_code, r.json()["discount_percent"], r.json()["price_month"]) == (
        200,
        None,
        "800.00",
    )
    text_ = await last_sentence("enrollment.funding")
    assert text_.endswith(f": убрал скидку {whom}"), text_


# ---- a payment's discount: capped at what is left, «Бесплатно» ---------------------------------


async def test_100_percent_with_1_entered_takes_799_and_no_money(admin: httpx.AsyncClient) -> None:
    cohort = await running_cohort(admin, price=800, back=1)
    e = await enroll(admin, cohort)
    await pay(admin, e, amount=1, confirm=True)
    income = (await admin.get(D + "/overview")).json()["income"]
    assert income == "1.00"
    # no money without a discount is no payment; nor is a discount that leaves a part unpaid
    r = await admin.post(P, json=payment(e))
    assert (r.status_code, r.json()["code"]) == (422, "payment_amount_zero")
    r = await admin.post(P, json=payment(e, discount_percent=50, note="половина"))
    assert (r.status_code, r.json()["code"]) == (422, "payment_amount_zero")
    r = await admin.post(P, json=payment(e, discount_percent=100))
    assert (r.status_code, r.json()["code"]) == (422, "discount_reason_required")
    r = await admin.post(P, json=payment(e, discount_percent=100, note="сотрудник"))
    assert r.status_code == 201, r.text
    p = r.json()
    assert (p["amount"], p["discount_percent"], p["discount_amount"]) == ("0.00", 100, "799.00")
    assert p["note"] == "сотрудник"
    s = await month(admin, e)
    assert (s["paid"], s["discount"], s["remaining"], s["full"], s["free"]) == (
        "1.00",
        "799.00",
        "0.00",
        True,
        False,  # 1 TJS of money is in the month: «оплачен»
    )
    assert (await admin.post(f"{P}/{p['id']}/confirm")).status_code == 200
    assert (await admin.get(D + "/overview")).json()["income"] == income
    m = money_of(await cohort_money(admin, cohort), e)
    assert (m["paid"], m["discount"], m["paid_months"]) == ("1.00", "799.00", [1])
    # a month covered by the discount alone is «Бесплатно»
    r = await admin.post(P, json=payment(e, month_no=2, discount_percent=100, note="сотрудник"))
    assert (r.status_code, r.json()["discount_amount"]) == (201, "800.00")
    assert (await month(admin, e, 2))["free"] is True
    assert (await admin.post(f"{P}/{r.json()['id']}/confirm")).status_code == 200
    m = money_of(await cohort_money(admin, cohort), e)
    assert [x["free"] for x in m["month_states"][:2]] == [False, True]
    assert (m["paid"], m["debt"], m["paid_months"]) == ("1.00", "0.00", [1, 2])
    assert (await admin.get(D + "/overview")).json()["income"] == income
    assert e not in await debtor_ids(admin)
    # a full month takes no discount
    r = await admin.post(P, json=payment(e, discount_percent=10, note="ещё"))
    assert (r.status_code, r.json()["code"]) == (409, "month_discount_exists")


async def test_an_edit_caps_the_discount_and_keeps_the_zero_rule(admin: httpx.AsyncClient) -> None:
    cohort = await running_cohort(admin, price=800, back=0)
    e = await enroll(admin, cohort)
    await pay(admin, e, amount=300)
    p = await pay(admin, e, amount=100)
    r = await admin.patch(f"{P}/{p['id']}", json={"discount_percent": 100, "note": "сотрудник"})
    assert (r.status_code, r.json()["code"]) == (409, "month_overpaid")  # 100 + 500 > 500 left
    r = await admin.patch(
        f"{P}/{p['id']}", json={"amount": "0", "discount_percent": 100, "note": "сотрудник"}
    )
    assert r.status_code == 200, r.text
    assert (r.json()["amount"], r.json()["discount_amount"]) == ("0.00", "500.00")
    assert (await month(admin, e))["full"] is True
    # a smaller discount would leave the payment without money and the month unpaid
    r = await admin.patch(f"{P}/{p['id']}", json={"discount_percent": 10})
    assert (r.status_code, r.json()["code"]) == (422, "payment_amount_zero")
    r = await admin.patch(f"{P}/{p['id']}", json={"discount_percent": None})
    assert (r.status_code, r.json()["code"]) == (422, "payment_amount_zero")
    # a full month takes no new discount
    full = await enroll(admin, cohort, "Оплатил")
    await pay(admin, full, amount=800)
    r = await admin.post(P, json=payment(full, discount_percent=100, note="поздно"))
    assert (r.status_code, r.json()["code"]) == (409, "month_already_paid")


# ---- Excel -------------------------------------------------------------------------------------


def _table(content: bytes, sheet: str | None = None) -> list[tuple[Any, ...]]:
    wb = load_workbook(BytesIO(content))
    ws = wb[sheet] if sheet else wb.active
    assert ws is not None
    return [tuple(c.value for c in row) for row in ws.iter_rows()]


def _cell(table: list[tuple[Any, ...]], name: str, column: str) -> Any:
    head = next(r for r in table if column in r)
    return next(r for r in table if r[0] == name)[head.index(column)]


async def test_exports_show_the_discount(admin: httpx.AsyncClient) -> None:
    cohort = await running_cohort(admin, price=800, back=0)
    e = await enroll(admin, cohort, "Скидкин")
    await enroll(admin, cohort, "Полный")
    free = await enroll(admin, cohort, "Подарков")
    assert (await discount(admin, e, 50)).status_code == 200
    r = await admin.post(P, json=payment(free, discount_percent=100, note="сотрудник"))
    assert r.status_code == 201, r.text
    assert (await admin.post(f"{P}/{r.json()['id']}/confirm")).status_code == 200
    debtors = _table((await admin.get(f"{P}/debtors/export")).content, "Должники")
    head = debtors[0]
    assert head[head.index("Цена в месяц") : head.index("Цена в месяц") + 3] == (
        "Цена в месяц",
        "Скидка, %",
        "Должен был оплатить",
    )
    assert _cell(debtors, "Скидкин", "Скидка, %") == 50
    assert Decimal(str(_cell(debtors, "Скидкин", "Цена в месяц"))) == Decimal(400)
    assert Decimal(str(_cell(debtors, "Скидкин", "Долг"))) == Decimal(400)
    assert _cell(debtors, "Полный", "Скидка, %") is None
    sheet = _table((await admin.get(f"{P}/by-cohort/export")).content, cohort["code"])
    head = sheet[0]
    assert head[head.index("Скидка, %") + 1] == "Должен был"
    assert _cell(sheet, "Скидкин", "Скидка, %") == 50
    assert Decimal(str(_cell(sheet, "Скидкин", "Должен был"))) == Decimal(400)
    assert _cell(sheet, "Полный", "Скидка, %") is None
    assert _cell(sheet, "Подарков", "1 мес") == "бесплатно"
    assert _cell(sheet, "Итого", "Скидка, %") is None
    students = _table((await admin.get(f"{C}/{cohort['id']}/enrollments/export")).content)
    assert _cell(students, "Скидкин", "Скидка, %") == 50
    assert _cell(students, "Скидкин", "Финансирование") == "Платит сам"


async def test_free_is_the_word_for_a_student_who_does_not_pay(admin: httpx.AsyncClient) -> None:
    cohort = await running_cohort(admin, price=800)
    e = await enroll(admin, cohort, "Бесплатник")
    r = await admin.patch(
        f"/api/v1/enrollments/{e}/funding", json={"donor_id": None, "not_paying": True}
    )
    assert r.status_code == 200, r.text
    students = _table((await admin.get(f"{C}/{cohort['id']}/enrollments/export")).content)
    assert _cell(students, "Бесплатник", "Финансирование") == "Бесплатно"
    diff = (await sql("SELECT diff FROM audit_log WHERE action = 'enrollment.funding'"))[-1][0]
    assert diff["funding"] == ["Платит сам", "Бесплатно"]
    assert "учится бесплатно" in await last_sentence("enrollment.funding")
    r = await admin.patch(f"/api/v1/enrollments/{e}/funding", json={"donor_id": None})
    assert "снова платит" in await last_sentence("enrollment.funding")


def test_older_audit_entries_read_with_the_new_word() -> None:
    from app.audit.sentences import Entry, sentence

    def entry(old: str, new: str) -> Entry:
        diff = {"funding": [old, new]}
        return Entry("Анна", "enrollment.funding", "enrollment", "Алиев (G-1)", diff)

    text_ = sentence(entry("Платит сам", "Не платит"))
    assert text_ == "Анна: отмечено: Алиев в потоке G-1 учится бесплатно"
    assert sentence(entry("Не платит", "Донор: Фонд")).endswith("Бесплатно → Донор: Фонд")


# ---- migration -----------------------------------------------------------------------------


async def test_migration_0042_up_down_up_and_single_head() -> None:
    cfg = Config("alembic.ini")
    assert ScriptDirectory.from_config(cfg).get_heads() == ["0042"]
    name = f"{TEST_DB}_mig_ed"
    url = SERVER_URL.set(database=name)
    server = create_async_engine(SERVER_URL.set(database="postgres"), isolation_level="AUTOCOMMIT")
    async with server.connect() as conn:
        await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        await conn.execute(text(f'CREATE DATABASE "{name}"'))
    cfg.set_main_option("sqlalchemy.url", url.render_as_string(hide_password=False))
    engine = create_async_engine(url)

    async def columns() -> int:
        async with engine.connect() as conn:
            found = await conn.execute(
                text(
                    "SELECT count(*) FROM information_schema.columns WHERE table_name = "
                    "'enrollment' AND column_name IN ('discount_percent', 'discount_note')"
                )
            )
            return int(found.scalar_one())

    try:
        await asyncio.to_thread(command.upgrade, cfg, "head")
        assert await columns() == 2
        await asyncio.to_thread(command.downgrade, cfg, "0041")
        assert await columns() == 0
        await asyncio.to_thread(command.upgrade, cfg, "head")
        assert await columns() == 2
    finally:
        await engine.dispose()
        async with server.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        await server.dispose()

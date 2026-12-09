"""«Excel по потокам»: a sheet per cohort with every student, totals equal the existing numbers."""

from decimal import Decimal
from io import BytesIO
from typing import Any

import httpx
from openpyxl import load_workbook

from tests.conftest import SignedIn, sql
from tests.money import P, cohort_money, enroll, manager_role, pay, running_cohort
from tests.test_donors import donor, enroll_donor

URL = f"{P}/by-cohort/export"


async def book(c: httpx.AsyncClient, **params: str) -> dict[str, list[tuple[Any, ...]]]:
    r = await c.get(URL, params=params)
    assert r.status_code == 200, r.text
    wb = load_workbook(BytesIO(r.content))
    return {ws.title: [tuple(x.value for x in row) for row in ws.iter_rows()] for ws in wb}


def dec(value: Any) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"))


async def setup(admin: httpx.AsyncClient) -> dict[str, Any]:
    d = await donor(admin, "Фонд Х")
    a = await running_cohort(admin, name="A", back=1, weeks=20, price=500)
    b = await running_cohort(admin, name="B", back=1, weeks=20, price=300)
    f = await running_cohort(
        admin, name="F", back=1, weeks=20, price=500, funding="донор", donor_ids=[d], capacity=30
    )
    old = await running_cohort(admin, name="Old", back=1, weeks=20, price=200)
    s = {
        "a": a,
        "b": b,
        "f": f,
        "old": old,
        "a_debtor": await enroll(admin, a, "Азизов"),
        "a_paid": await enroll(admin, a, "Бахтиёров"),
        "a_part": await enroll(admin, a, "Вахобов"),
        "a_gone": await enroll(admin, a, "Гулов"),
        "a_gone_paid": await enroll(admin, a, "Давлатов"),
        "b1": await enroll(admin, b, "=Эшонов"),
        "donor1": await enroll_donor(admin, f, "Фарходов", d),
        "old1": await enroll(admin, old, "Холов"),
    }
    await pay(admin, s["a_paid"], month=1, amount=500, confirm=True)
    await pay(admin, s["a_paid"], month=2, amount=500, confirm=True)
    await pay(admin, s["a_part"], month=1, amount=300, confirm=True)
    await pay(admin, s["a_gone_paid"], month=1, amount=500, confirm=True)
    await sql(
        "UPDATE enrollment SET status = 'отчислен' WHERE id IN (:x, :y)",
        x=s["a_gone"],
        y=s["a_gone_paid"],
    )
    await sql("UPDATE cohort SET status = 'завершён' WHERE id = :i", i=old["id"])
    return s


def code(s: dict[str, Any], key: str) -> str:
    return str(s[key]["code"])


async def test_sheet_per_cohort_rows_and_cells(admin: httpx.AsyncClient) -> None:
    s = await setup(admin)
    wb = await book(admin)
    mine = {code(s, k) for k in ("a", "b", "f")}
    active = {
        r[0] for r in await sql("SELECT code FROM cohort WHERE status IN ('набор','активный')")
    }
    assert set(wb) == {"Сводка"} | active and mine <= active
    assert list(wb)[1:] == sorted(active)
    sheet = wb[code(s, "a")]
    names = [r[0] for r in sheet[1:-1]]
    # debtors first by debt desc, then the rest by name; expelled without payment is gone,
    # expelled with a payment stays
    assert "Гулов" not in names
    assert set(names) == {"Азизов", "Бахтиёров", "Вахобов", "Давлатов"}
    assert names[0] == "Азизов" and names[1] == "Вахобов"
    assert names[2:] == ["Бахтиёров", "Давлатов"]
    head = sheet[0]
    assert head[:5] == ("Студент", "Телефон", "Статус", "Финансирование", "1 мес")
    assert head[-5:] == ("Должен был", "Оплачено", "Долг", "Последний контакт", "Обещал до")
    row = {r[0]: r for r in sheet[1:-1]}
    assert row["Бахтиёров"][3] == "платит сам"
    assert row["Бахтиёров"][4] == "оплачен 500" and row["Бахтиёров"][5] == "оплачен 500"
    assert row["Вахобов"][4] == "частично 300"
    assert row["Азизов"][4] == "не оплачен"
    assert row["Давлатов"][2] == "отчислен" and row["Давлатов"][4] == "оплачен 500"
    assert dec(row["Азизов"][-3]) > 0 and dec(row["Бахтиёров"][-3]) == 0
    assert sheet[-1][0] == "Итого" and sheet[-1][3] is None


async def test_totals_equal_by_cohort_debtors_and_summary(admin: httpx.AsyncClient) -> None:
    s = await setup(admin)
    wb = await book(admin, state="all")
    debtors = (await admin.get(f"{P}/debtors", params={"state": "all", "page_size": 100})).json()
    by_cohort_debt: dict[str, Decimal] = {}
    for g in debtors["groups"]:
        by_cohort_debt[g["cohort_code"]] = dec(g["debt"])
    sums = {"expected": Decimal(0), "paid": Decimal(0), "debt": Decimal(0)}
    for key in ("a", "b", "f", "old"):
        cohort = s[key]
        sheet = wb[cohort["code"]]
        rows, total = sheet[1:-1], sheet[-1]
        api = await cohort_money(admin, cohort)
        n = len(api["items"])
        got = {
            k: sum((dec(r[i]) for r in rows), Decimal(0))
            for k, i in zip(sums, (-5, -4, -3), strict=True)
        }
        assert got == {k: dec(total[i]) for k, i in zip(sums, (-5, -4, -3), strict=True)}
        assert got["paid"] == sum((dec(i["paid"]) for i in api["items"]), Decimal(0))
        # the by-cohort total also counts expelled students without a payment (left out here)
        left = {
            str(r[0])
            for r in await sql(
                "SELECT e.id FROM enrollment e WHERE e.cohort_id = :c AND e.status = 'отчислен' "
                "AND NOT EXISTS (SELECT 1 FROM payment p WHERE p.enrollment_id = e.id)",
                c=cohort["id"],
            )
        }
        assert len(rows) == n - len(left)
        assert got["expected"] == sum(
            (dec(i["expected"]) for i in api["items"] if str(i["enrollment_id"]) not in left),
            Decimal(0),
        )
        assert got["debt"] == sum((dec(i["debt"]) for i in api["items"]), Decimal(0))
        assert got["debt"] == by_cohort_debt.get(cohort["code"], Decimal(0))
        for k in sums:
            sums[k] += got[k]
    summary = wb["Сводка"]
    assert summary[0][0] == "Поток" and summary[-1][0] == "Итого"
    body = summary[1:-1]
    assert [r[0] for r in body] == list(wb)[1:]
    last = summary[-1]
    assert sum(dec(r[-1]) for r in body) == dec(last[-1]) == dec(debtors["total_debt"])
    assert sum(r[7] for r in body) == last[7] == debtors["total"]
    for col in range(4, 8):
        assert sum(r[col] for r in body) == last[col]
    line = {r[0]: r for r in body}[code(s, "a")]
    # 4 listed students, one expelled: 3 live, all pay; Бахтиёров settled; 2 debtors
    assert line[4:8] == (3, 3, 1, 2)
    free = {r[0]: r for r in body}[code(s, "f")]
    assert free[4:8] == (1, 0, 0, 0) and dec(free[-1]) == 0


async def test_donor_student_shows_no_debt(admin: httpx.AsyncClient) -> None:
    s = await setup(admin)
    sheet = (await book(admin))[code(s, "f")]
    r = sheet[1]
    assert r[0] == "Фарходов" and r[3] == "донор Фонд Х"
    assert all(v == "—" for v in r[4:-6]) and r[-6] is None  # the months, then «Скидка, %»
    assert dec(r[-3]) == 0 and dec(r[-5]) == 0


async def test_filters_and_state(admin: httpx.AsyncClient) -> None:
    s = await setup(admin)
    done = await book(admin, state="done")
    assert code(s, "old") in done and code(s, "a") not in done
    one = await book(admin, state="all", cohort_id=s["b"]["id"])
    assert list(one) == ["Сводка", code(s, "b")]
    assert (await book(admin, state="all"))[code(s, "old")]
    branch = (await sql("SELECT id FROM branch WHERE name = 'Истаравшан'"))[0][0]
    assert list(await book(admin, branch_id=str(branch))) == ["Сводка"]
    assert (await admin.get(URL, params={"state": "bad"})).status_code == 422


async def test_branch_scope_rights_and_formula(
    admin: httpx.AsyncClient, login_as: SignedIn
) -> None:
    s = await setup(admin)
    far = await running_cohort(admin, name="Far", back=1, weeks=20, branch="Истаравшан")
    await enroll(admin, far, "Дальний", branch="Истаравшан")
    anna = await login_as("anna", await manager_role(), branch="Душанбе")
    mine = await book(anna)
    assert code(s, "a") in mine and far["code"] not in mine
    ins = await login_as("ins", "instructor")
    assert (await ins.get(URL)).status_code == 403
    # a student named like a formula is neutralised
    cell = (await book(admin))[code(s, "b")][1][0]
    assert cell == "'=Эшонов"


async def test_audit_counts_student_rows(admin: httpx.AsyncClient) -> None:
    s = await setup(admin)
    wb = await book(admin, state="all")
    rows = sum(len(v) - 2 for k, v in wb.items() if k != "Сводка")
    entry = await sql(
        "SELECT diff FROM audit_log WHERE action = 'export' AND entity = 'payment_by_cohort'"
    )
    assert len(entry) == 1 and entry[0][0]["rows"] == rows
    assert entry[0][0]["filters"]["state"] == "all"
    assert rows >= 6 and s


async def test_too_many_cohorts(admin: httpx.AsyncClient, monkeypatch: Any) -> None:
    import app.payments.cohort_export as module

    await setup(admin)
    monkeypatch.setattr(module, "MAX_COHORTS", 2)
    r = await admin.get(URL)
    assert r.status_code == 422 and r.json()["code"] == "export_too_many_cohorts"

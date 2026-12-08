"""A cohort's months are counted from its start date (not by the calendar), a month is owed from
the day it begins, and the cohort's «месяцев к оплате» replaces the count."""

import asyncio
from datetime import date, datetime, time, timedelta
from typing import Any

import httpx
import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from app.audit.sentences import Entry, sentence
from app.cohorts.status import today
from app.metrics.money import (
    TAIL_DAYS,
    TZ,
    auto_months,
    billing_month_of,
    billing_month_start,
    calendar_month_no,
    cohort_months,
    cohort_periods,
    expected_months,
    owed_month_numbers,
)
from tests.conftest import SERVER_URL, TEST_DB, sql
from tests.edu import C
from tests.money import P, cohort_money, enroll, money_of, pay, running_cohort

D = date


def at(day: date) -> datetime:
    return datetime.combine(day, time(12, 0), tzinfo=TZ)


@pytest.mark.parametrize(
    ("start", "end", "months"),
    [
        (D(2026, 11, 4), D(2026, 12, 4), 1),  # two calendar months, one month of study
        (D(2026, 11, 4), D(2026, 12, 3), 1),
        (D(2026, 11, 4), D(2026, 12, 20), 2),
        (D(2026, 9, 1), D(2026, 11, 30), 3),
        (D(2026, 9, 15), D(2026, 12, 14), 3),
        (D(2026, 1, 31), D(2026, 2, 28), 1),
        (D(2026, 11, 4), D(2026, 11, 4), 1),  # start == end
        (D(2026, 11, 4), D(2026, 12, 10), 1),  # a 6-day tail is not a month
        (D(2026, 11, 4), D(2026, 12, 11), 2),  # a week is
        (D(2026, 11, 20), D(2027, 2, 19), 3),  # over the new year
    ],
)
def test_months_are_counted_from_the_start_date(start: date, end: date, months: int) -> None:
    assert auto_months(start, end) == months
    assert cohort_months(start, end) == months
    assert TAIL_DAYS == 7


def test_a_month_begins_on_the_start_day_clamped_to_the_month() -> None:
    start = D(2026, 1, 31)
    assert [billing_month_start(start, k) for k in (1, 2, 3, 4, 13)] == [
        D(2026, 1, 31),
        D(2026, 2, 28),
        D(2026, 3, 31),  # from the start date, never from the clamped 28th
        D(2026, 4, 30),
        D(2027, 1, 31),
    ]
    assert billing_month_start(D(2024, 1, 31), 2) == D(2024, 2, 29)
    assert billing_month_start(D(2026, 11, 4), 3) == D(2027, 1, 4)


def test_the_month_of_a_day() -> None:
    start = D(2026, 11, 4)
    assert billing_month_of(start, D(2026, 10, 1)) == 1  # before the start
    assert billing_month_of(start, D(2026, 11, 4)) == 1
    assert billing_month_of(start, D(2026, 12, 3)) == 1
    assert billing_month_of(start, D(2026, 12, 4)) == 2
    assert billing_month_of(start, D(2027, 1, 3)) == 2
    assert billing_month_of(D(2026, 1, 31), D(2026, 2, 27)) == 1
    assert billing_month_of(D(2026, 1, 31), D(2026, 2, 28)) == 2
    assert billing_month_of(D(2026, 1, 31), D(2026, 3, 30)) == 2


def test_the_manual_count_replaces_the_dates() -> None:
    start, end = D(2026, 11, 4), D(2026, 12, 20)
    assert cohort_months(start, end, None) == 2
    assert cohort_months(start, end, 1) == 1
    assert cohort_months(start, end, 5) == 5
    late = D(2027, 6, 1)
    assert list(owed_month_numbers(at(start), start, end, late, 1)) == [1]
    assert list(owed_month_numbers(at(start), start, end, late, 5)) == [1, 2, 3, 4, 5]
    assert cohort_periods(start, end, 3) == [D(2026, 11, 1), D(2026, 12, 1), D(2027, 1, 1)]


def test_a_month_is_owed_from_its_anniversary_not_the_first() -> None:
    start, end = D(2026, 11, 4), D(2027, 2, 3)  # 3 months
    since = at(start)

    def owed(on: date) -> list[int]:
        return list(owed_month_numbers(since, start, end, on))

    assert owed(D(2026, 11, 3)) == []  # not started
    assert owed(D(2026, 11, 4)) == [1]
    assert owed(D(2026, 12, 1)) == [1]  # the calendar month changed, the cohort's did not
    assert owed(D(2026, 12, 3)) == [1]  # the day before the anniversary
    assert owed(D(2026, 12, 4)) == [1, 2]  # the anniversary
    assert owed(D(2027, 1, 4)) == [1, 2, 3]
    assert owed(D(2028, 1, 1)) == [1, 2, 3]  # never past the count
    # a cohort of two calendar months and one month of study is charged once
    assert list(owed_month_numbers(since, start, D(2026, 12, 4), D(2027, 3, 1))) == [1]


def test_a_late_enrollee_does_not_owe_the_months_before() -> None:
    start, end = D(2026, 9, 15), D(2026, 12, 14)  # 3 months: 15.09, 15.10, 15.11
    on = D(2027, 1, 1)
    assert list(owed_month_numbers(at(D(2026, 10, 14)), start, end, on)) == [1, 2, 3]
    assert list(owed_month_numbers(at(D(2026, 10, 15)), start, end, on)) == [2, 3]
    assert list(owed_month_numbers(at(D(2026, 12, 1)), start, end, on)) == [3]
    assert list(owed_month_numbers(at(D(2026, 8, 1)), start, end, on)) == [1, 2, 3]  # early
    # billed since a day past the last counted month: owes nothing
    assert list(owed_month_numbers(at(D(2026, 12, 15)), start, end, on)) == []
    assert list(owed_month_numbers(at(D(2026, 12, 5)), D(2026, 11, 4), D(2026, 12, 4), on)) == []
    # enrolled, but the day asked about is earlier
    assert list(owed_month_numbers(at(D(2026, 11, 20)), start, end, D(2026, 10, 20))) == []


def test_expected_months_is_the_owed_months() -> None:
    start, end = D(2026, 9, 15), D(2026, 12, 14)
    day = D(2026, 8, 1)
    while day < D(2027, 2, 1):
        for since in (D(2026, 9, 1), D(2026, 10, 15), D(2026, 12, 20)):
            for manual in (None, 1, 4):
                owed = owed_month_numbers(at(since), start, end, day, manual)
                assert expected_months(at(since), start, end, day, manual) == len(owed)
                assert all(1 <= m <= cohort_months(start, end, manual) for m in owed)
        day += timedelta(days=1)


def test_calendar_reports_take_a_month_where_it_begins() -> None:
    start, end = D(2026, 11, 4), D(2026, 12, 20)  # months begin 04.11 and 04.12
    assert cohort_periods(start, end) == [D(2026, 11, 1), D(2026, 12, 1)]
    # one month of study touching two calendar months is one period
    assert cohort_periods(start, D(2026, 12, 4)) == [D(2026, 11, 1)]
    since = at(start)
    assert calendar_month_no(since, start, end, D(2026, 11, 30)) == 1
    assert calendar_month_no(since, start, end, D(2026, 12, 1)) == 2  # expected in December
    assert calendar_month_no(since, start, end, D(2027, 1, 10)) is None
    assert calendar_month_no(since, start, D(2026, 12, 4), D(2026, 12, 10)) is None
    assert calendar_month_no(since, start, end, D(2026, 10, 10)) is None
    # billed since December: November's month is not theirs
    assert calendar_month_no(at(D(2026, 12, 5)), start, end, D(2026, 11, 10)) is None


def test_the_audit_names_the_field() -> None:
    e = Entry("Курбон", "cohort.update", "cohort", "G-012", {"billing_months": [None, 2]})
    assert sentence(e) == "Курбон: изменён поток G-012 — месяцев к оплате по датам → 2"


# ---- through the API ------------------------------------------------------------------------


async def test_cohort_payload_and_manual_field(admin: httpx.AsyncClient) -> None:
    cohort = await running_cohort(admin, back=1, weeks=13, price=500)
    auto = cohort["months"]
    assert (cohort["billing_months"], cohort["auto_months"]) == (None, auto)
    url = f"{C}/{cohort['id']}"
    for bad in (0, 37, 1.5):
        assert (await admin.patch(url, json={"billing_months": bad})).status_code == 422
    r = await admin.patch(url, json={"billing_months": 1})
    assert r.status_code == 200, r.text
    assert (r.json()["billing_months"], r.json()["auto_months"], r.json()["months"]) == (1, auto, 1)
    assert (await cohort_money(admin, cohort))["months"] == 1
    # a stale version is refused like for any other field
    stale = await admin.patch(
        url, json={"billing_months": 2}, headers={"X-Record-Version": str(cohort["version"])}
    )
    assert stale.status_code == 409
    log = await admin.get("/api/v1/audit", params={"entity": "cohort"})
    assert any("месяцев к оплате по датам → 1" in i["text"] for i in log.json()["items"])
    # null clears it: by the dates again
    r = await admin.patch(url, json={"billing_months": None})
    assert (r.json()["billing_months"], r.json()["months"]) == (None, auto)
    # the form's hint before the cohort is saved
    r = await admin.get(
        f"{C}/billing-months", params={"start_date": "2026-11-04", "end_date": "2026-12-04"}
    )
    assert (r.status_code, r.json()) == (200, {"months": 1})
    # created with the field
    made = await running_cohort(admin, name="B", billing_months=4)
    assert (made["billing_months"], made["months"]) == (4, 4)
    # the database refuses what the API would
    for bad in (0, 37):
        with pytest.raises(IntegrityError):
            await sql("UPDATE cohort SET billing_months = :n WHERE id = :i", n=bad, i=made["id"])


async def test_a_month_long_cohort_over_two_calendar_months_is_charged_once(
    admin: httpx.AsyncClient,
) -> None:
    cohort = await running_cohort(admin, back=3, weeks=6, price=500)
    # started 40 days ago and ran 30 days: one month of study, two (or three) calendar months
    start = today() - timedelta(days=40)
    await sql(
        "UPDATE cohort SET start_date = :s, end_date = :e WHERE id = :i",
        s=start,
        e=start + timedelta(days=30),
        i=cohort["id"],
    )
    e = await enroll(admin, cohort)
    await sql("UPDATE enrollment SET enrolled_at = :d WHERE id = :i", d=at(start), i=e)
    m = await cohort_money(admin, cohort)
    assert m["months"] == 1
    mine = money_of(m, e)
    assert (mine["expected"], mine["debt"]) == ("500.00", "500.00")
    assert [s["month_no"] for s in mine["month_states"]] == [1]
    body: dict[str, Any] = {
        "idempotency_key": "6f1f0e0e-0000-4000-8000-000000000001",
        "enrollment_id": e,
        "month_no": 2,
        "amount": "500",
        "method": "alif",
        "paid_at": today().isoformat(),
    }
    r = await admin.post(P, json=body)
    assert (r.status_code, r.json()["params"]["months"]) == (422, 1)
    await pay(admin, e, month=1, confirm=True)
    assert money_of(await cohort_money(admin, cohort), e)["debt"] == "0.00"


async def test_a_stored_payment_above_the_new_count_still_computes(
    admin: httpx.AsyncClient,
) -> None:
    cohort = await running_cohort(admin, back=1, weeks=13, price=500)  # months 1 and 2 are owed
    both = await enroll(admin, cohort, "Оба месяца")
    second = await enroll(admin, cohort, "Только второй")
    await pay(admin, both, month=1, confirm=True)
    kept = await pay(admin, both, month=2, confirm=True)
    await pay(admin, second, month=2, confirm=True)
    pending = await pay(admin, second, month=3, amount=200)
    stored = "SELECT id, month_no, amount, status FROM payment ORDER BY id"
    before = await sql(stored)
    r = await admin.patch(f"{C}/{cohort['id']}", json={"billing_months": 1})
    assert r.status_code == 200, r.text

    m = await cohort_money(admin, cohort)
    assert m["months"] == 1
    a, b = money_of(m, both), money_of(m, second)
    # the second month's money is an overpayment now: counted as paid, never a negative debt
    assert (a["expected"], a["paid"], a["debt"]) == ("500.00", "1000.00", "0.00")
    # paid for month 2 only: that money covers the one month that is owed
    assert (b["expected"], b["paid"], b["debt"]) == ("500.00", "500.00", "0.00")
    assert [s["month_no"] for s in a["month_states"]] == [1]
    # nothing stored changed, and the screens that read these payments still answer
    assert await sql(stored) == before
    for url, params in (
        (f"{P}/enrollment/{both}", {}),
        (f"{P}/debtors", {}),
        (P, {"cohort_id": cohort["id"]}),
        (f"{P}/{kept['id']}", {}),
        (f"{P}/options", {"enrollment_id": both}),
        (f"{P}/month", {"enrollment_id": second, "month_no": 1}),
    ):
        got = await admin.get(url, params=params)
        assert got.status_code == 200, (url, got.text)
    # the stored pending payment keeps its month when it is edited; a new month is checked
    r = await admin.patch(f"{P}/{pending['id']}", json={"amount": "300", "month_no": 3})
    assert r.status_code == 200, r.text
    r = await admin.patch(f"{P}/{pending['id']}", json={"month_no": 2})
    assert (r.status_code, r.json()["params"]["months"]) == (422, 1)
    # and its confirmed money counts once confirmed
    assert (await admin.post(f"{P}/{pending['id']}/confirm")).status_code == 200
    assert money_of(await cohort_money(admin, cohort), second)["paid"] == "800.00"


async def test_migration_0041_up_down_up_and_single_head() -> None:
    cfg = Config("alembic.ini")
    assert ScriptDirectory.from_config(cfg).get_heads() == ["0041"]
    name = f"{TEST_DB}_mig_bm"
    url = SERVER_URL.set(database=name)
    server = create_async_engine(SERVER_URL.set(database="postgres"), isolation_level="AUTOCOMMIT")
    async with server.connect() as conn:
        await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        await conn.execute(text(f'CREATE DATABASE "{name}"'))
    cfg.set_main_option("sqlalchemy.url", url.render_as_string(hide_password=False))
    engine = create_async_engine(url)

    async def exists() -> bool:
        async with engine.connect() as conn:
            found = await conn.execute(
                text(
                    "SELECT 1 FROM information_schema.columns "
                    "WHERE table_name = 'cohort' AND column_name = 'billing_months'"
                )
            )
            return found.first() is not None

    try:
        await asyncio.to_thread(command.upgrade, cfg, "head")
        assert await exists()
        await asyncio.to_thread(command.downgrade, cfg, "0040")
        assert not await exists()
        await asyncio.to_thread(command.upgrade, cfg, "head")
        assert await exists()
    finally:
        await engine.dispose()
        async with server.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        await server.dispose()

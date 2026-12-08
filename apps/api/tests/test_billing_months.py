"""A cohort's months are counted from its start date (not by the calendar), a month is owed from
the day it begins, and the cohort's «месяцев к оплате» replaces the count."""

import asyncio
from collections.abc import Callable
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
from tests.money import (
    PO,
    P,
    S,
    add_months,
    cohort_money,
    enroll,
    make_payout,
    money_of,
    pay,
    running_cohort,
    this_month,
)
from tests.test_salaries import instructor, schedule_of, set_default_rate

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
    assert [(s["month_no"], s["extra"]) for s in a["month_states"]] == [(1, False), (2, True)]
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


# ---- what was stored under the old count stays manageable -------------------------------------


async def test_a_stored_month_above_the_count_is_listed_and_readable(
    admin: httpx.AsyncClient,
) -> None:
    cohort = await running_cohort(admin, back=1, weeks=13, price=500)
    e = await enroll(admin, cohort)
    await pay(admin, e, month=1, confirm=True)
    await pay(admin, e, month=2, amount=200)
    r = await admin.patch(f"{C}/{cohort['id']}", json={"billing_months": 1})
    assert r.status_code == 200, r.text

    mine = money_of(await cohort_money(admin, cohort), e)
    states = [(s["month_no"], s["extra"], s["started"], s["state"]) for s in mine["month_states"]]
    assert states == [(1, False, True, "оплачен"), (2, True, False, "частично")]
    # never owed, never a «paid month», not in what is expected
    assert (mine["expected"], mine["debt"], mine["due_months"]) == ("500.00", "0.00", [])
    assert mine["paid_months"] == [1]
    await sql("UPDATE payment SET amount = 500 WHERE enrollment_id = :e AND month_no = 2", e=e)
    again = money_of(await cohort_money(admin, cohort), e)
    assert (again["paid_months"], again["due_months"]) == ([1], [])
    opt = (await admin.get(f"{P}/options", params={"enrollment_id": e})).json()[0]
    assert (opt["months"], [s["month_no"] for s in opt["month_states"] if s["extra"]]) == (1, [2])

    # the stored month answers and can be held; a month with nothing stored is still refused
    month = await admin.get(f"{P}/month", params={"enrollment_id": e, "month_no": 2})
    assert (month.status_code, month.json()["month_no"]) == (200, 2)
    hold = await admin.post(f"{P}/month/hold", json={"enrollment_id": e, "month_no": 2})
    assert (hold.status_code, hold.json()["acquired"]) == (200, True)
    r = await admin.get(f"{P}/month", params={"enrollment_id": e, "month_no": 3})
    assert (r.status_code, r.json()["params"]["months"]) == (422, 1)
    r = await admin.post(f"{P}/month/hold", json={"enrollment_id": e, "month_no": 3})
    assert (r.status_code, r.json()["params"]["months"]) == (422, 1)
    # a new payment for the month above the count stays refused, also next to a stored one
    body: dict[str, Any] = {
        "idempotency_key": "6f1f0e0e-0000-4000-8000-000000000002",
        "enrollment_id": e,
        "month_no": 2,
        "amount": "1",
        "method": "alif",
        "paid_at": today().isoformat(),
    }
    r = await admin.post(P, json=body)
    assert (r.status_code, r.json()["params"]["months"]) == (422, 1)


async def test_a_cohort_without_stored_extras_has_none(admin: httpx.AsyncClient) -> None:
    cohort = await running_cohort(admin, back=1, weeks=13, price=500)
    e = await enroll(admin, cohort)
    await pay(admin, e, month=1, confirm=True)
    mine = money_of(await cohort_money(admin, cohort), e)
    assert len(mine["month_states"]) == cohort["months"]
    assert not any(s["extra"] for s in mine["month_states"])


async def test_a_payout_outside_the_shorter_schedule_keeps_its_row(
    admin: httpx.AsyncClient, browser: Callable[[], httpx.AsyncClient]
) -> None:
    uid, _ = await instructor(browser, "ins-bm")
    await set_default_rate(admin, uid, 1000)
    cohort = await running_cohort(admin, back=1, weeks=13, instructor_id=str(uid))
    first, second = add_months(this_month(), -1), this_month()
    assert (await make_payout(admin, cohort, first)).status_code == 201
    made = await make_payout(admin, cohort, second, amount="700")
    assert made.status_code == 201, made.text
    before = (await admin.get(S, params={"month": "all"})).json()["summary"]
    r = await admin.patch(f"{C}/{cohort['id']}", json={"billing_months": 1})
    assert r.status_code == 200, r.text

    data = (await admin.get(S, params={"month": "all"})).json()
    rows = schedule_of(data, cohort["code"])
    assert [(x["period"], x["extra"], x["state"]) for x in rows] == [
        (first.isoformat(), False, "выплачено"),
        (second.isoformat(), True, "вне графика"),
    ]
    extra = rows[1]
    # nothing is expected for it, the money paid is the same as before
    assert (extra["rate"], extra["paid"], extra["due"]) == ("0.00", "700.00", "0.00")
    assert extra["payout"]["id"] == made.json()["id"]
    s = data["summary"]
    assert (s["paid_total"], s["paid_month"]) == (before["paid_total"], before["paid_month"])
    assert (s["total_schedule"], s["fund_month"], s["due_month"]) == ("1000.00", "0.00", "0.00")
    # a new payout outside the schedule is refused; the stored one is edited and deleted
    assert (await make_payout(admin, cohort, add_months(this_month(), 1))).status_code == 422
    url = f"{PO}/{extra['payout']['id']}"
    assert (await admin.patch(url, json={"amount": "650"})).status_code == 200
    again = schedule_of((await admin.get(S, params={"month": "all"})).json(), cohort["code"])
    assert again[1]["paid"] == "650.00"
    assert (await admin.delete(url)).status_code == 204
    left = schedule_of((await admin.get(S, params={"month": "all"})).json(), cohort["code"])
    assert [x["period"] for x in left] == [first.isoformat()]


async def test_billing_months_endpoint_refuses_an_end_before_the_start(
    admin: httpx.AsyncClient,
) -> None:
    url = f"{C}/billing-months"
    r = await admin.get(url, params={"start_date": "2026-12-04", "end_date": "2026-11-04"})
    cohort = await running_cohort(admin)
    form = await admin.post(
        C, json={**_body_of(cohort), "start_date": "2026-12-04", "end_date": "2026-11-04"}
    )
    assert form.status_code == 422
    assert (r.status_code, r.json()["code"]) == (422, form.json()["code"])
    same = await admin.get(url, params={"start_date": "2026-11-04", "end_date": "2026-11-04"})
    assert (same.status_code, same.json()) == (200, {"months": 1})
    assert (await admin.get(url, params={"start_date": "2026-11-04"})).status_code == 422


async def test_billing_months_is_a_strict_integer(admin: httpx.AsyncClient) -> None:
    cohort = await running_cohort(admin)
    url = f"{C}/{cohort['id']}"
    for bad in (True, False, "2", 2.5, [2]):
        r = await admin.patch(url, json={"billing_months": bad})
        assert r.status_code == 422, (bad, r.text)
    for bad in (True, "2"):
        r = await admin.post(C, json={**_body_of(cohort), "billing_months": bad})
        assert r.status_code == 422, (bad, r.text)
    assert (await admin.get(url)).json()["billing_months"] is None
    assert (await admin.patch(url, json={"billing_months": 2})).json()["billing_months"] == 2


def _body_of(cohort: dict[str, Any]) -> dict[str, Any]:
    keys = ("course_id", "branch_id", "room_id", "start_date", "end_date", "weekdays")
    return {
        **{k: cohort[k] for k in keys},
        "start_time": "07:00",
        "end_time": "08:00",
        "capacity": 5,
    }

"""Money numbers (SPEC «Метрики»): the one place that computes them.

- A cohort's months are counted from its start date, not by the calendar: month k begins on
  `billing_month_start` (the start date + k−1 months, the day clamped to the month's length), and
  a tail shorter than `TAIL_DAYS` is not a month, so 04.11–04.12 is one month (`auto_months`).
  The cohort's «месяцев к оплате» replaces the count when it is set (`cohort_months`). Payment
  `month_no` is 1..cohort_months; the salary period of a month is the first day of the calendar
  month it begins in.
- Only a confirmed payment counts. Per enrollment: paid = confirmed sum (money received),
  discount = discounts of the confirmed payments, paid months = months whose pending + confirmed
  payments and their discounts reach the price (the payment cap's «full»), expected =
  price_month × months owed (`owed_month_numbers`: from the month the student is billed since to
  the month today is in, a month being owed from the day it begins, never past the cohort's
  count), debt = max(expected − paid − discount, 0). A payment stored for a month past the count
  (the count was larger once) still counts as money paid; its month is listed after the cohort's
  months as `extra` («вне графика»): never owed, never «paid months». An expelled student owes
  nothing more: debt 0.
- Donors (`app.donors.funding`): a donor-funded enrollment, and one marked «не платит», owes
  nothing (its price is 0) and is never a debtor, nor in this month's expected money, nor in the
  payment form's choices. After a move from either to paying themself (`pays_from`) the months
  count from that month.
- Standing discount (`Enrollment.discount_percent`, 1..99): the student's month costs the cohort's
  price minus that percent (`month_price` / `MONTH_PRICE`), every month; expected, the debt, the
  payment cap and a payment's own discount all count from that price. Payments stored before the
  discount was set are not rewritten: a month holding more than the new price is «оплачен» with
  `overpaid`.
- Discount: a payment may take `discount_percent` of the month's price off (`discount_amount`,
  rounded to the cent, half up, never more than what is left of the month; one discount per
  enrollment month). A month is covered by what is paid plus the discount (`COVERED`); income
  stays the money received, discounts are their own sum. A month covered by a discount alone (no
  money) is `free` («Бесплатно»).
- «Оплатили» (#5) = enrollments with ≥ 1 confirmed payment among the enrolled (not expelled), so
  it can never exceed «записались».
- Income = confirmed payments; payroll (расходы ЗП, #9) = the sum of instructor payouts, never the
  schedule; ads = budgets of the campaigns that started in the period (stage 3); profit = income −
  ads − payroll. With a period: income by payment date, payroll by payout date, ads by start date.
  Discounts (confirmed payments, by payment date) are reported next to income, never inside it.
- Salary schedule: every month of a cohort (not cancelled, with an instructor) × the cohort's
  rate. Paid = payouts actually made; due = max(rate − paid, 0).
- Instructor card (#17): cohorts, students, income from own cohorts, payouts. No «efficiency %».
"""

import uuid
from calendar import monthrange
from collections.abc import Sequence
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, case, func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import clock
from app.donors.funding import owes_nothing, owes_nothing_clause
from app.models import (
    AppUser,
    Campaign,
    Cohort,
    Course,
    Enrollment,
    InstructorPayout,
    Payment,
    Student,
)

TZ = ZoneInfo("Asia/Dushanbe")
CONFIRMED = "подтверждено"
PENDING = "ожидает"
EXPELLED = "отчислен"
CANCELLED = "отменён"
ZERO = Decimal("0.00")
CENT = Decimal("0.01")
# what a payment covers of its month: the money plus the discount
COVERED = Payment.amount + Payment.discount_amount


def discount_of(price: Decimal, percent: int) -> Decimal:
    """The discount `percent` takes off the month's `price` (cents, half up): 20 % of 500 = 100."""
    return (price * percent / 100).quantize(CENT, rounding=ROUND_HALF_UP)


def money(value: Any) -> Decimal:
    """A sum from the database as money: two decimals, also for an empty sum (0 -> 0.00)."""
    return Decimal(value).quantize(CENT)


def today() -> date:
    return clock.today()


def month_index(d: date) -> int:
    return d.year * 12 + d.month - 1


def first_of_month(d: date) -> date:
    return d.replace(day=1)


# a tail shorter than a week is not a new payable month
TAIL_DAYS = 7


def billing_month_start(start: date, k: int) -> date:
    """The day month `k` (from 1) of a cohort begins: the start date + k−1 calendar months, the
    day clamped to the month's last day (31.01 -> 28.02 -> 31.03: always from the start date)."""
    index = month_index(start) + k - 1
    year, month = index // 12, index % 12 + 1
    return date(year, month, min(start.day, monthrange(year, month)[1]))


def auto_months(start: date, end: date) -> int:
    """A cohort's months by its dates: the months that begin at least `TAIL_DAYS` before the end,
    never less than one (04.11–04.12 is 1, 04.11–20.12 is 2)."""
    n = 0
    while (end - billing_month_start(start, n + 1)).days >= TAIL_DAYS:
        n += 1
    return max(n, 1)


def cohort_months(start: date, end: date, manual: int | None = None) -> int:
    """How many months a student of the cohort pays for: the cohort's «месяцев к оплате»
    (`Cohort.billing_months`) when set, else by the dates."""
    return manual if manual is not None else auto_months(start, end)


def billing_month_of(start: date, d: date) -> int:
    """The month of the cohort `d` is in: the last one that has begun by `d` (1 before the
    start)."""
    k = month_index(d) - month_index(start) + 1
    if k > 1 and billing_month_start(start, k) > d:
        k -= 1
    return max(k, 1)


def cohort_periods(start: date, end: date, manual: int | None = None) -> list[date]:
    """The calendar month (its first day) each month of the cohort begins in."""
    return [
        first_of_month(billing_month_start(start, k))
        for k in range(1, cohort_months(start, end, manual) + 1)
    ]


def owed_month_numbers(
    since: datetime, start: date, end: date, on: date, manual: int | None = None
) -> range:
    """`month_no`s owed on the day `on` by a student billed since `since` (`BILLED_SINCE`): from
    the month `since` is in to the month `on` is in, within the cohort's count. A month is owed
    from the day it begins, so nothing is owed before the start; a student billed since a day
    past the last month owes nothing."""
    if on < start:
        return range(0)
    first = billing_month_of(start, since.astimezone(TZ).date())
    last = min(billing_month_of(start, on), cohort_months(start, end, manual))
    return range(first, max(last, first - 1) + 1)


def expected_months(
    since: datetime, start: date, end: date, on: date, manual: int | None = None
) -> int:
    """How many months `owed_month_numbers` holds."""
    return len(owed_month_numbers(since, start, end, on, manual))


def calendar_month_no(
    since: datetime, start: date, end: date, on: date, manual: int | None = None
) -> int | None:
    """The `month_no` that begins in the calendar month of `on`, when the student owes it by the
    end of that calendar month («ожидается в этом месяце»); None when there is none."""
    k = month_index(on) - month_index(start) + 1
    month_last = on.replace(day=monthrange(on.year, on.month)[1])
    return k if k in owed_month_numbers(since, start, end, month_last, manual) else None


def debtor_where() -> list[ColumnElement[bool]]:
    """Enrollments that can owe: not expelled, not funded by a donor nor «не платит», in a cohort
    that is not cancelled. The debtors list, the dashboard's total debt, this month's expected
    money and the payment form's choices share it."""
    return [
        Enrollment.status != EXPELLED,
        ~owes_nothing_clause(),
        Cohort.status != CANCELLED,
    ]


def discounted(price: Decimal, percent: int | None) -> Decimal:
    """The month's `price` after a standing discount of `percent` (None: no discount)."""
    return price - discount_of(price, percent) if percent else price


def month_price(e: Enrollment, c: Cohort) -> Decimal:
    """What one month costs this student: the cohort's price minus the standing discount."""
    return discounted(c.price_month, e.discount_percent)


# `month_price` as SQL (numeric `round` is half away from zero: half up for a price)
MONTH_PRICE = case(
    (
        Enrollment.discount_percent.is_not(None),
        Cohort.price_month
        - func.round(Cohort.price_month * Enrollment.discount_percent / literal(100), 2),
    ),
    else_=Cohort.price_month,
)

# what the debt counts from and the price of a month for one enrollment (columns of a MoneyRow):
# a donor-funded or «Бесплатно» student has no price, a student with a standing discount the
# discounted one; after a move to paying themself, months count from then
BILLED_SINCE = func.greatest(Enrollment.enrolled_at, Enrollment.pays_from)
BILLED_PRICE = case((owes_nothing_clause(), literal(ZERO)), else_=MONTH_PRICE)


def billed(e: Enrollment, c: Cohort) -> tuple[datetime, Decimal]:
    """`BILLED_SINCE` and `BILLED_PRICE` of a loaded enrollment."""
    since = max(e.enrolled_at, e.pays_from) if e.pays_from else e.enrolled_at
    return since, (ZERO if owes_nothing(e) else month_price(e, c))


async def debt_summary(
    db: AsyncSession, cohort_where: Sequence[ColumnElement[bool]], on: date | None = None
) -> tuple[int, Decimal]:
    """(debtors, total debt) in the given cohort scope: enrollments owing more than 0 and their
    sum. The debtors list shows the same rows."""
    rows = (
        await db.execute(
            select(
                Enrollment.id,
                BILLED_SINCE,
                Enrollment.status,
                BILLED_PRICE,
                Cohort.start_date,
                Cohort.end_date,
                Cohort.billing_months,
            )
            .select_from(Enrollment)
            .join(Cohort, Cohort.id == Enrollment.cohort_id)
            .where(*cohort_where, *debtor_where())
        )
    ).all()
    by = await enrollment_money_rows(db, [tuple(r) for r in rows], on)
    return (
        sum(1 for m in by.values() if m["debt"] > 0),
        money(sum((m["debt"] for m in by.values()), ZERO)),
    )


async def total_debt(
    db: AsyncSession, cohort_where: Sequence[ColumnElement[bool]], on: date | None = None
) -> Decimal:
    """The sum of every enrollment's debt in the given cohort scope (= the debtors total)."""
    return (await debt_summary(db, cohort_where, on))[1]


def debt_of(expected: Decimal, paid: Decimal, status: str) -> Decimal:
    return ZERO if status == EXPELLED else max(expected - paid, ZERO)


# ---- payments ----------------------------------------------------------------------------


def payment_joined(query: Any) -> Any:
    """Payment -> enrollment -> cohort -> student: the joins every payment list and total shares."""
    return (
        query.select_from(Payment)
        .join(Enrollment, Enrollment.id == Payment.enrollment_id)
        .join(Cohort, Cohort.id == Enrollment.cohort_id)
        .join(Student, Student.id == Enrollment.student_id)
    )


async def payment_totals(db: AsyncSession, where: Sequence[ColumnElement[bool]]) -> dict[str, Any]:
    """Confirmed / pending sums (money received) and counts of the payments matching `where`,
    with the discounts of each."""
    rows = await db.execute(
        payment_joined(
            select(
                Payment.status,
                func.count(),
                func.coalesce(func.sum(Payment.amount), 0),
                func.coalesce(func.sum(Payment.discount_amount), 0),
            )
        )
        .where(*where)
        .group_by(Payment.status)
    )
    by = {s: (n, money(total), money(off)) for s, n, total, off in rows.all()}
    confirmed, pending = by.get(CONFIRMED, (0, ZERO, ZERO)), by.get(PENDING, (0, ZERO, ZERO))
    return {
        "confirmed": confirmed[1],
        "pending": pending[1],
        "confirmed_discount": confirmed[2],
        "pending_discount": pending[2],
        "confirmed_count": confirmed[0],
        "pending_count": pending[0],
        "count": confirmed[0] + pending[0],
    }


# (enrollment id, billed since, status, billed price, cohort start, cohort end, the cohort's
# «месяцев к оплате» or None): BILLED_SINCE / BILLED_PRICE (`billed`), never the raw
# enrolled_at / price_month
MoneyRow = tuple[uuid.UUID, datetime, str, Decimal, date, date, int | None]
MONEY_ROW = 7  # a select that starts with these columns gives its MoneyRow as `row[:MONEY_ROW]`


async def enrollment_money(
    db: AsyncSession, rows: Sequence[tuple[Enrollment, Cohort]], on: date | None = None
) -> dict[uuid.UUID, dict[str, Any]]:
    """paid, paid months, expected and debt per enrollment (every given enrollment is present)."""
    plain: list[MoneyRow] = []
    for e, c in rows:
        since, price = billed(e, c)
        plain.append((e.id, since, e.status, price, c.start_date, c.end_date, c.billing_months))
    return await enrollment_money_rows(db, plain, on)


async def enrollment_money_rows(
    db: AsyncSession, rows: Sequence[MoneyRow], on: date | None = None
) -> dict[uuid.UUID, dict[str, Any]]:
    """Same as `enrollment_money` from plain columns: lists of hundreds of enrollments (debtors)
    skip building the ORM objects."""
    on = on or today()
    ids = [r[0] for r in rows]
    # one statement: per enrollment and month, what is covered (money + discount) entered /
    # confirmed / pending, the discount of the month, and the confirmed money and discount
    entered: dict[uuid.UUID, dict[int, Decimal]] = {i: {} for i in ids}
    confirmed: dict[uuid.UUID, dict[int, Decimal]] = {i: {} for i in ids}
    pending: dict[uuid.UUID, dict[int, Decimal]] = {i: {} for i in ids}
    discount: dict[uuid.UUID, dict[int, Decimal]] = {i: {} for i in ids}
    confirmed_off: dict[uuid.UUID, dict[int, Decimal]] = {i: {} for i in ids}
    received: dict[uuid.UUID, Decimal] = {i: ZERO for i in ids}
    if ids:
        is_confirmed = Payment.status == CONFIRMED
        result = await db.execute(
            select(
                Payment.enrollment_id,
                Payment.month_no,
                func.sum(COVERED),
                func.coalesce(func.sum(COVERED).filter(is_confirmed), 0),
                func.coalesce(func.sum(COVERED).filter(Payment.status == PENDING), 0),
                func.sum(Payment.discount_amount),
                func.coalesce(func.sum(Payment.amount).filter(is_confirmed), 0),
                func.coalesce(func.sum(Payment.discount_amount).filter(is_confirmed), 0),
            )
            .where(Payment.enrollment_id.in_(ids))
            .group_by(Payment.enrollment_id, Payment.month_no)
        )
        for i, m, total_m, confirmed_m, pending_m, off_m, got_m, got_off_m in result.all():
            entered[i][m] = money(total_m)
            pending[i][m] = money(pending_m)
            discount[i][m] = money(off_m)
            confirmed_off[i][m] = money(got_off_m)
            received[i] += money(got_m)
            if confirmed_m:
                confirmed[i][m] = money(confirmed_m)
    out: dict[uuid.UUID, dict[str, Any]] = {}
    for eid, since, status, raw_price, start, end, manual in rows:
        price = money(raw_price)
        # every confirmed payment counts, also one for a month past the cohort's count
        total, off = received[eid], money(sum(confirmed_off[eid].values(), ZERO))
        owed = owed_month_numbers(since, start, end, on, manual)
        expected = price * len(owed)
        count = cohort_months(start, end, manual)
        states = [
            month_info(
                m,
                entered[eid].get(m, ZERO),
                pending[eid].get(m, ZERO),
                price,
                confirmed[eid].get(m, ZERO),
                m in owed,
                discount[eid].get(m, ZERO),
                confirmed_off[eid].get(m, ZERO),
            )
            for m in range(1, count + 1)
        ]
        # months past the count that hold a payment: shown, never owed
        states += [
            month_info(
                m,
                entered[eid][m],
                pending[eid].get(m, ZERO),
                price,
                confirmed[eid].get(m, ZERO),
                False,
                discount[eid].get(m, ZERO),
                confirmed_off[eid].get(m, ZERO),
                extra=True,
            )
            for m in sorted(entered[eid])
            if m > count
        ]
        out[eid] = {
            "paid": total,
            "discount": off,
            # one definition with the payment cap: pending + confirmed reach the price
            "paid_months": [
                st["month_no"] for st in states if st["state"] == MONTH_PAID and not st["extra"]
            ],
            "expected": expected,
            "debt": debt_of(expected, total + off, status),
            "month_states": states,
            # months started so far that are not covered yet, with what is left of each
            "due_months": []
            if status == EXPELLED
            else [
                {
                    "month_no": st["month_no"],
                    "remaining": st["due_remaining"],
                    "awaiting": st["awaiting"],
                }
                for st in states
                if st["month_no"] in owed and (st["state"] != MONTH_PAID or st["awaiting"])
            ],
        }
    return out


MONTH_UNPAID, MONTH_PARTIAL, MONTH_PAID = "не оплачен", "частично", "оплачен"


def month_info(
    month_no: int,
    entered: Decimal,
    pending: Decimal,
    price: Decimal,
    confirmed: Decimal | None = None,
    started: bool = True,
    discount: Decimal = ZERO,
    confirmed_discount: Decimal = ZERO,
    *,
    extra: bool = False,
) -> dict[str, Any]:
    """The state of one month of an enrollment (pending + confirmed count, like the payment rule):
    оплачен (reaches the price), частично (something, less than the price), не оплачен.
    `entered` / `pending` / `confirmed` are what the payments cover (money + discount); `paid` in
    the result is the money only, `discount` what the month's discount takes off
    (`confirmed_discount`: of the confirmed payments).
    `awaiting`: «оплачен» only thanks to pending payments: the debt (confirmed only) still counts
    the month, `due_remaining` is what the debt counts for it. `started`: the month has begun.
    `extra`: a month past the cohort's count that holds a payment («вне графика»). `free`: the
    month is covered by a discount alone, no money («Бесплатно»)."""
    if confirmed is None:
        confirmed = entered - pending
    if month_full(entered, price) or (price <= 0 and entered > 0):
        state = MONTH_PAID
    elif entered > 0:
        state = MONTH_PARTIAL
    else:
        state = MONTH_UNPAID
    awaiting = state == MONTH_PAID and price > 0 and confirmed < price
    return {
        "month_no": month_no,
        "awaiting": awaiting,
        "started": started,
        "extra": extra,
        "confirmed": confirmed,
        "due_remaining": max(price - confirmed, ZERO) if awaiting else max(price - entered, ZERO),
        "paid": entered - discount,
        "discount": discount,
        "confirmed_discount": confirmed_discount,
        "pending": pending,
        "price": price,
        "remaining": max(price - entered, ZERO),
        # historic overpayments (the old system had no cap): shown, never a negative remaining
        "overpaid": max(entered - price, ZERO) if price > 0 else ZERO,
        "state": state,
        "free": month_free(state == MONTH_PAID, entered, discount),
    }


async def month_sums(
    db: AsyncSession,
    enrollment_ids: Sequence[uuid.UUID],
    *,
    exclude: uuid.UUID | None = None,
    status: str | None = None,
) -> dict[uuid.UUID, dict[int, Decimal]]:
    """What is covered per enrollment and month (money + discount): pending + confirmed (a month
    is «taken» as soon as a payment for it exists, confirmed or not). `exclude` leaves one payment
    out (an edit); `status` sums only that status."""
    if not enrollment_ids:
        return {}
    where: list[ColumnElement[bool]] = [Payment.enrollment_id.in_(enrollment_ids)]
    if exclude is not None:
        where.append(Payment.id != exclude)
    if status is not None:
        where.append(Payment.status == status)
    rows = await db.execute(
        select(Payment.enrollment_id, Payment.month_no, func.sum(COVERED))
        .where(*where)
        .group_by(Payment.enrollment_id, Payment.month_no)
    )
    out: dict[uuid.UUID, dict[int, Decimal]] = {i: {} for i in enrollment_ids}
    for eid, month_no, total in rows.all():
        out[eid][month_no] = money(total)
    return out


def month_free(paid: bool, entered: Decimal, discount: Decimal) -> bool:
    """«Бесплатно»: a paid month that holds a discount and no money."""
    return paid and discount > 0 and entered <= discount


def month_full(entered: Decimal, price: Decimal) -> bool:
    """A month is full when what is entered for it reaches the price. A cohort without a price
    (0, an imported one waiting for review) has no cap: nothing is ever full."""
    return price > 0 and entered >= price


async def cohort_payers(db: AsyncSession, cohort_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
    """«Оплатили» per cohort (#5): enrolled students with a confirmed payment."""
    if not cohort_ids:
        return {}
    rows = await db.execute(
        select(Enrollment.cohort_id, func.count(func.distinct(Enrollment.id)))
        .join(Payment, Payment.enrollment_id == Enrollment.id)
        .where(
            Enrollment.cohort_id.in_(cohort_ids),
            Enrollment.status != EXPELLED,
            Payment.status == CONFIRMED,
        )
        .group_by(Enrollment.cohort_id)
    )
    counts = dict(rows.all())
    return {c: counts.get(c, 0) for c in cohort_ids}


async def cohort_income(db: AsyncSession, cohort_ids: list[uuid.UUID]) -> dict[uuid.UUID, Decimal]:
    if not cohort_ids:
        return {}
    rows = await db.execute(
        select(Enrollment.cohort_id, func.coalesce(func.sum(Payment.amount), 0))
        .join(Payment, Payment.enrollment_id == Enrollment.id)
        .where(Enrollment.cohort_id.in_(cohort_ids), Payment.status == CONFIRMED)
        .group_by(Enrollment.cohort_id)
    )
    got = {c: money(t) for c, t in rows.all()}
    return {c: got.get(c, ZERO) for c in cohort_ids}


# ---- profit ------------------------------------------------------------------------------


def _income_stmt(cohort_where: Sequence[ColumnElement[bool]], *extra: ColumnElement[bool]) -> Any:
    return (
        select(func.coalesce(func.sum(Payment.amount), 0))
        .select_from(Payment)
        .join(Enrollment, Enrollment.id == Payment.enrollment_id)
        .join(Cohort, Cohort.id == Enrollment.cohort_id)
        .where(Payment.status == CONFIRMED, *cohort_where, *extra)
    )


def _discount_stmt(cohort_where: Sequence[ColumnElement[bool]], *extra: ColumnElement[bool]) -> Any:
    return (
        select(func.coalesce(func.sum(Payment.discount_amount), 0))
        .select_from(Payment)
        .join(Enrollment, Enrollment.id == Payment.enrollment_id)
        .join(Cohort, Cohort.id == Enrollment.cohort_id)
        .where(Payment.status == CONFIRMED, *cohort_where, *extra)
    )


def _payroll_stmt(cohort_where: Sequence[ColumnElement[bool]], *extra: ColumnElement[bool]) -> Any:
    return (
        select(func.coalesce(func.sum(InstructorPayout.amount), 0))
        .select_from(InstructorPayout)
        .join(Cohort, Cohort.id == InstructorPayout.cohort_id)
        .where(*cohort_where, *extra)
    )


def _ads_stmt(
    campaign_where: Sequence[ColumnElement[bool]],
    since: date | None = None,
    until: date | None = None,
) -> Any:
    where = list(campaign_where)
    if since:
        where.append(Campaign.start_date >= since)
    if until:
        where.append(Campaign.start_date <= until)
    return select(func.coalesce(func.sum(Campaign.budget), 0)).select_from(Campaign).where(*where)


async def income_total(
    db: AsyncSession,
    cohort_where: Sequence[ColumnElement[bool]],
    *extra: ColumnElement[bool],
) -> Decimal:
    return money((await db.execute(_income_stmt(cohort_where, *extra))).scalar_one())


async def payroll_total(
    db: AsyncSession,
    cohort_where: Sequence[ColumnElement[bool]],
    *extra: ColumnElement[bool],
) -> Decimal:
    """Расходы ЗП (#9): the payouts actually made."""
    return money((await db.execute(_payroll_stmt(cohort_where, *extra))).scalar_one())


async def ads_total(
    db: AsyncSession,
    campaign_where: Sequence[ColumnElement[bool]],
    since: date | None = None,
    until: date | None = None,
) -> Decimal:
    """Реклама: the budgets of the campaigns that started in the period (all, with no period)."""
    return money((await db.execute(_ads_stmt(campaign_where, since, until))).scalar_one())


async def finance(
    db: AsyncSession,
    cohort_where: Sequence[ColumnElement[bool]],
    campaign_where: Sequence[ColumnElement[bool]] = (),
    since: date | None = None,
    until: date | None = None,
) -> dict[str, Any]:
    paid: list[ColumnElement[bool]] = []
    payouts: list[ColumnElement[bool]] = []
    if since:
        paid.append(Payment.paid_at >= since)
        payouts.append(InstructorPayout.paid_at >= since)
    if until:
        paid.append(Payment.paid_at <= until)
        payouts.append(InstructorPayout.paid_at <= until)
    # the four sums in one round trip
    row = (
        await db.execute(
            select(
                _income_stmt(cohort_where, *paid).scalar_subquery(),
                _payroll_stmt(cohort_where, *payouts).scalar_subquery(),
                _ads_stmt(campaign_where, since, until).scalar_subquery(),
                _discount_stmt(cohort_where, *paid).scalar_subquery(),
            )
        )
    ).one()
    income, payroll, ads, discounts = (money(v) for v in row)
    return {
        "income": income,
        "discounts": discounts,
        "payroll": payroll,
        "ads": ads,
        "profit": income - ads - payroll,
    }


# ---- instructors and salaries -----------------------------------------------------------


async def instructor_stats(
    db: AsyncSession, instructor_ids: list[uuid.UUID], cohort_where: Sequence[ColumnElement[bool]]
) -> dict[uuid.UUID, dict[str, Any]]:
    """Cohorts, students, income of own cohorts and payouts per instructor (#17: no efficiency)."""
    stats: dict[Any, dict[str, Any]] = {
        i: {"cohorts": 0, "active_cohorts": 0, "students": 0, "income": ZERO, "paid_out": ZERO}
        for i in instructor_ids
    }
    if not instructor_ids:
        return stats
    own = [Cohort.instructor_id.in_(instructor_ids), Cohort.status != CANCELLED, *cohort_where]
    r_cohorts = await db.execute(
        select(
            Cohort.instructor_id,
            func.count(),
            func.count().filter(Cohort.status == "активный"),
        )
        .where(*own)
        .group_by(Cohort.instructor_id)
    )
    for i, n, active in r_cohorts.all():
        stats[i]["cohorts"], stats[i]["active_cohorts"] = n, active
    r_students = await db.execute(
        select(Cohort.instructor_id, func.count(func.distinct(Enrollment.student_id)))
        .join(Enrollment, Enrollment.cohort_id == Cohort.id)
        .where(*own, Enrollment.status != EXPELLED)
        .group_by(Cohort.instructor_id)
    )
    for i, n in r_students.all():
        stats[i]["students"] = n
    r_income = await db.execute(
        select(Cohort.instructor_id, func.coalesce(func.sum(Payment.amount), 0))
        .join(Enrollment, Enrollment.cohort_id == Cohort.id)
        .join(Payment, Payment.enrollment_id == Enrollment.id)
        .where(*own, Payment.status == CONFIRMED)
        .group_by(Cohort.instructor_id)
    )
    for i, total in r_income.all():
        stats[i]["income"] = money(total)
    r_paid = await db.execute(
        select(InstructorPayout.instructor_id, func.coalesce(func.sum(InstructorPayout.amount), 0))
        .join(Cohort, Cohort.id == InstructorPayout.cohort_id)
        .where(InstructorPayout.instructor_id.in_(instructor_ids), *cohort_where)
        .group_by(InstructorPayout.instructor_id)
    )
    for i, total in r_paid.all():
        stats[i]["paid_out"] = money(total)
    return stats


def _payout_out(po: InstructorPayout) -> dict[str, Any]:
    return {
        "id": po.id,
        "version": po.version,
        "amount": po.amount,
        "paid_at": po.paid_at,
        "method": po.method,
        "note": po.note,
    }


async def salary_rows(
    db: AsyncSession,
    cohort_where: Sequence[ColumnElement[bool]],
    *,
    instructor_id: uuid.UUID | None = None,
    on: date | None = None,
) -> list[dict[str, Any]]:
    """The payout schedule: one row per cohort × month of it (cohorts without an instructor or
    cancelled have none), with the payout made for it, if any. A payout stored for a month that
    is not in the schedule (the cohort got shorter) keeps a row of its own, `extra` («вне
    графика», nothing expected), so it can still be edited or deleted."""
    on = on or today()
    this_month = first_of_month(on)
    where = [Cohort.instructor_id.is_not(None), Cohort.status != CANCELLED, *cohort_where]
    if instructor_id is not None:
        where.append(Cohort.instructor_id == instructor_id)
    cohorts = (
        await db.execute(
            select(Cohort, AppUser.full_name, Course.name)
            .join(AppUser, AppUser.id == Cohort.instructor_id)
            .join(Course, Course.id == Cohort.course_id)
            .where(*where)
            .order_by(AppUser.full_name, Cohort.code)
        )
    ).all()
    payouts: dict[tuple[uuid.UUID, uuid.UUID, date], InstructorPayout] = {}
    if cohorts:
        found = await db.execute(
            select(InstructorPayout).where(
                InstructorPayout.cohort_id.in_([c.id for c, _, _ in cohorts])
            )
        )
        payouts = {(po.instructor_id, po.cohort_id, po.period): po for po in found.scalars()}
    rows: list[dict[str, Any]] = []
    for c, instructor, course in cohorts:
        planned = cohort_periods(c.start_date, c.end_date, c.billing_months)
        stored = {k[2] for k in payouts if k[:2] == (c.instructor_id, c.id)}
        for period in sorted({*planned, *stored}):
            po = payouts.get((c.instructor_id, c.id, period))  # type: ignore[arg-type]
            extra = period not in planned
            rate = ZERO if extra else c.instructor_rate
            paid = po.amount if po else ZERO
            due = max(rate - paid, ZERO)
            if extra:
                state = "вне графика"
            elif po and due == 0:
                state = "выплачено"
            elif po:
                state = "частично"
            else:
                state = "к выплате" if period <= this_month else "запланировано"
            rows.append(
                {
                    "instructor_id": c.instructor_id,
                    "instructor_name": instructor,
                    "cohort_id": c.id,
                    "cohort_version": c.version,
                    "cohort_code": c.code,
                    "course_name": course,
                    "branch_id": c.branch_id,
                    "period": period,
                    "extra": extra,
                    "rate": rate,
                    "paid": paid,
                    "due": due,
                    "state": state,
                    "payout": _payout_out(po) if po else None,
                }
            )
    return rows


async def salary_summary(
    db: AsyncSession,
    cohort_where: Sequence[ColumnElement[bool]],
    rows: list[dict[str, Any]],
    *,
    instructor_id: uuid.UUID | None = None,
    on: date | None = None,
) -> dict[str, Any]:
    """Fund per month, total by schedule, paid (all payouts made, scheduled or not), due."""
    this_month = first_of_month(on or today())
    extra = [InstructorPayout.instructor_id == instructor_id] if instructor_id else []
    paid_total = await payroll_total(db, cohort_where, *extra)
    paid_month = await payroll_total(
        db, cohort_where, InstructorPayout.period == this_month, *extra
    )
    now = [r for r in rows if r["period"] == this_month]
    return {
        "month": this_month,
        "fund_month": sum((r["rate"] for r in now), ZERO),
        "total_schedule": sum((r["rate"] for r in rows), ZERO),
        "paid_total": paid_total,
        "paid_month": paid_month,
        "due_month": sum((r["due"] for r in now), ZERO),
        "overdue": sum((r["due"] for r in rows if r["period"] < this_month), ZERO),
    }


__all__ = [
    "auto_months",
    "billing_month_of",
    "billing_month_start",
    "calendar_month_no",
    "cohort_income",
    "cohort_months",
    "cohort_payers",
    "cohort_periods",
    "debt_of",
    "discount_of",
    "discounted",
    "enrollment_money",
    "enrollment_money_rows",
    "expected_months",
    "finance",
    "income_total",
    "instructor_stats",
    "month_free",
    "month_full",
    "month_price",
    "month_sums",
    "owed_month_numbers",
    "payment_totals",
    "payroll_total",
    "salary_rows",
    "salary_summary",
]

"""«Excel по потокам»: one workbook, a sheet per cohort with every student (payers and not).

No money rule lives here: every number is `enrollment_money_rows` (the same call as the debtors
list and `/payments/by-cohort/{id}`); this module only lays it out. A student who pays nothing
(donor, «Бесплатно», free cohort) shows «—» in the months and never a debt; a month covered by a
discount alone reads «бесплатно». Cancelled cohorts are left out, as in the debtors list.
"""

import re
import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.deps import Principal
from app.cohorts.status import CANCELLED as COHORT_CANCELLED
from app.core.errors import DomainError
from app.education.scope import cohort_filters
from app.export import MAX_ROWS, Col, Sheet, check_cap
from app.metrics.money import (
    BILLED_PRICE,
    BILLED_SINCE,
    EXPELLED,
    MONEY_ROW,
    MONTH_PAID,
    MONTH_PARTIAL,
    ZERO,
    cohort_months,
    enrollment_money_rows,
)
from app.models import AppUser, Branch, Cohort, Course, Donor, Enrollment, Payment, Student
from app.payments.errors import EXPORT_TOO_MANY_COHORTS
from app.payments.followup import latest_followups

MAX_COHORTS = 200
SUMMARY = "Сводка"
TOTAL = "Итого"
_BAD_NAME = re.compile(r"[\[\]:*?/\\]")
_SUMS = ("expected", "paid", "debt")
_COUNTS = ("students", "payers", "settled", "debtors")


def _sheet_names(codes: list[str]) -> list[str]:
    """Excel-safe, ≤ 31 characters, unique (case-insensitive) tab names."""
    taken = {SUMMARY.lower()}
    out = []
    for code in codes:
        base = (_BAD_NAME.sub("-", code).strip("' ") or "Поток")[:31]
        name, n = base, 1
        while name.lower() in taken:
            n += 1
            tail = f" ({n})"
            name = base[: 31 - len(tail)] + tail
        taken.add(name.lower())
        out.append(name)
    return out


def _amount(value: Decimal) -> str:
    return f"{value:.2f}".removesuffix(".00")


def _month_text(m: dict[str, Any], pays: bool, expelled: bool) -> str:
    if not pays:
        return "—"
    got = m["paid"] + m["discount"]
    if m["free"] and not m["awaiting"]:
        return "бесплатно"
    if m["state"] == MONTH_PAID:
        return f"ожидает {_amount(m['pending'])}" if m["awaiting"] else f"оплачен {_amount(got)}"
    if m["state"] == MONTH_PARTIAL:
        return f"частично {_amount(got)}"
    if expelled:
        return "—"
    return "не оплачен" if m["started"] else "не наступил"


def _funding(r: dict[str, Any]) -> str:
    if r["donor_name"]:
        return f"донор {r['donor_name']}"
    if r["not_paying"] or r["cohort_funding"] == "бесплатный":
        return "бесплатно"
    return "платит сам"


def _select(
    p: Principal,
    branch_id: uuid.UUID | None,
    cohort_id: uuid.UUID | None,
    statuses: tuple[str, ...] | None,
) -> Any:
    where = [*cohort_filters(p), Cohort.status != COHORT_CANCELLED]
    if statuses:
        where.append(Cohort.status.in_(statuses))
    if branch_id:
        where.append(Cohort.branch_id == branch_id)
    if cohort_id:
        where.append(Cohort.id == cohort_id)
    # an expelled student stays only when they have any payment
    where.append(
        or_(Enrollment.status != EXPELLED, exists().where(Payment.enrollment_id == Enrollment.id))
    )
    return (
        select(
            Enrollment.id,
            BILLED_SINCE,
            Enrollment.status,
            BILLED_PRICE,
            Cohort.start_date,
            Cohort.end_date,
            Cohort.billing_months,
            Cohort.id,
            Cohort.code,
            Cohort.funding,
            Enrollment.not_paying,
            Student.full_name,
            Student.phone,
            Course.name,
            Branch.name,
            AppUser.full_name,
            Donor.name,
            Enrollment.discount_percent,
        )
        .select_from(Enrollment)
        .join(Cohort, Cohort.id == Enrollment.cohort_id)
        .join(Student, Student.id == Enrollment.student_id)
        .join(Course, Course.id == Cohort.course_id)
        .join(Branch, Branch.id == Cohort.branch_id)
        .outerjoin(AppUser, AppUser.id == Cohort.instructor_id)
        .outerjoin(Donor, Donor.id == Enrollment.donor_id)
        .where(*where)
        .order_by(Cohort.code, Cohort.id, Enrollment.id)
        .limit(MAX_ROWS + 1)
    )


def _month_col(n: int) -> Col[dict[str, Any]]:
    def cell(r: dict[str, Any]) -> str | None:
        if r.get("total"):
            return None
        return _month_text(r["month_states"][n - 1], r["pays"], r["status"] == EXPELLED)

    return Col(f"{n} мес", cell)


def _student_columns(months: int) -> list[Col[dict[str, Any]]]:
    return [
        Col("Студент", lambda r: r["name"]),
        Col("Телефон", lambda r: r["phone"]),
        Col("Статус", lambda r: r["status"]),
        Col("Финансирование", lambda r: None if r.get("total") else _funding(r)),
        *[_month_col(n) for n in range(1, months + 1)],
        Col("Скидка, %", lambda r: r.get("discount_percent"), "int"),
        Col("Должен был", lambda r: r["expected"], "money"),
        Col("Оплачено", lambda r: r["paid"], "money"),
        Col("Долг", lambda r: r["debt"], "money"),
        Col("Последний контакт", lambda r: (r.get("followup") or {}).get("at"), "datetime"),
        Col("Обещал до", lambda r: (r.get("followup") or {}).get("promised_date"), "date"),
    ]


SUMMARY_COLUMNS: list[Col[dict[str, Any]]] = [
    Col("Поток", lambda r: r["code"]),
    Col("Курс", lambda r: r["course"]),
    Col("Филиал", lambda r: r["branch"]),
    Col("Инструктор", lambda r: r["instructor"]),
    Col("Студентов", lambda r: r["students"], "int"),
    Col("Платят", lambda r: r["payers"], "int"),
    Col("Оплатили полностью (нет долга)", lambda r: r["settled"], "int"),
    Col("Должников", lambda r: r["debtors"], "int"),
    Col("Должны были", lambda r: r["expected"], "money"),
    Col("Оплачено", lambda r: r["paid"], "money"),
    Col("Долг", lambda r: r["debt"], "money"),
]


async def cohort_sheets(
    db: AsyncSession,
    p: Principal,
    branch_id: uuid.UUID | None,
    cohort_id: uuid.UUID | None,
    statuses: tuple[str, ...] | None,
) -> list[Sheet[Any]]:
    rows = (await db.execute(_select(p, branch_id, cohort_id, statuses))).all()
    check_cap(rows)
    money = await enrollment_money_rows(db, [r[:MONEY_ROW] for r in rows])
    last = await latest_followups(db, [r[0] for r in rows])
    cohorts: dict[uuid.UUID, dict[str, Any]] = {}
    for r in rows:
        eid, _, status, price, start, end, manual, cid, code, funding, not_paying = r[:11]
        c = cohorts.setdefault(
            cid,
            {
                "id": cid,
                "code": code,
                "course": r[13],
                "branch": r[14],
                "instructor": r[15],
                "months": cohort_months(start, end, manual),
                "rows": [],
            },
        )
        c["rows"].append(
            {
                "name": r[11],
                "phone": r[12],
                "status": status,
                "pays": price > 0,
                "donor_name": r[16],
                "discount_percent": r[17],
                "not_paying": not_paying,
                "cohort_funding": funding,
                "followup": last.get(eid),
                **money[eid],
            }
        )
    if len(cohorts) > MAX_COHORTS:
        raise DomainError(EXPORT_TOO_MANY_COHORTS, limit=MAX_COHORTS)
    ordered = sorted(cohorts.values(), key=lambda c: (c["code"], str(c["id"])))
    names = _sheet_names([c["code"] for c in ordered])

    summary: list[dict[str, Any]] = []
    sheets: list[Sheet[Any]] = []
    for c, name in zip(ordered, names, strict=True):
        rs = c["rows"]
        rs.sort(key=lambda r: (-r["debt"], r["name"]))
        live = [r for r in rs if r["status"] != EXPELLED]
        payers = [r for r in live if r["pays"]]
        line = {
            "code": c["code"],
            "course": c["course"],
            "branch": c["branch"],
            "instructor": c["instructor"],
            "students": len(live),
            "payers": len(payers),
            "settled": sum(1 for r in payers if r["debt"] <= 0),
            "debtors": sum(1 for r in rs if r["debt"] > 0),
            **{k: sum((r[k] for r in rs), ZERO) for k in _SUMS},
        }
        summary.append(line)
        total = {
            "name": TOTAL,
            "phone": None,
            "status": None,
            "total": True,
            **{k: line[k] for k in _SUMS},
        }
        sheets.append(Sheet(name, _student_columns(c["months"]), rs, footer=[total]))

    grand = {
        "code": TOTAL,
        "course": None,
        "branch": None,
        "instructor": None,
        **{k: sum((s[k] for s in summary), ZERO) for k in _SUMS},
        **{k: sum(s[k] for s in summary) for k in _COUNTS},
    }
    return [Sheet(SUMMARY, SUMMARY_COLUMNS, [*summary, grand], counted=False), *sheets]

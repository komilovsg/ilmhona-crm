"""Cohorts (потоки): CRUD, status, lessons, enrollments.

Rights: `cohorts` view to read, `cohorts` change to write (never for the instructor role: #24,
except adding new students to their own cohort and removing the ones they added: `enroller`).
Branch scope everywhere; an instructor sees only cohorts where they teach (others are 404, also
their lessons and enrollments). Numbers (fill, counts) come from `app.metrics`.
"""

import uuid
from collections.abc import Sequence
from datetime import date, datetime, time
from decimal import Decimal
from typing import Annotated, Any, Literal, Self

from fastapi import APIRouter, Depends, Query, Response
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)
from sqlalchemy import ColumnElement, delete, exists, func, or_, select, union, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.audit.log import diff_of, record
from app.auth.deps import Principal, require, require_csrf_header
from app.cohorts import status as st
from app.cohorts.removal import (
    ALREADY_REMOVED,
    REMOVE_REASONS,
    RemoveReason,
    reason_label,
    restore,
)
from app.cohorts.schedule import (
    check_instructor_free,
    check_room_free,
    generate_lessons,
    local_dt,
    reassign_instructor,
    settle_conflicts,
)
from app.core import clock
from app.core.db import DB
from app.core.errors import FORBIDDEN, NOT_FOUND, VALIDATION_FAILED, DomainError
from app.core.paging import Page, PageSize
from app.core.search import search_clause
from app.core.versioning import Version, check_version
from app.donors.errors import FUNDING_DONORS_INVALID
from app.donors.funding import (
    DONOR,
    FREE,
    WITH_DONORS,
    change_enrollment_funding,
    check_not_paying,
    cohort_donors,
    donor_names,
    enrollment_donor,
    funding_label,
    set_cohort_funding,
)
from app.education.errors import (
    COHORT_CLOSED,
    COHORT_IN_USE,
    COHORT_NOT_ACTIVE,
    COHORT_NOT_CANCELLED,
    COHORT_NOT_DONE,
    ENROLLED_ON_FUTURE,
    ENROLLED_ON_HAS_MARKS,
    ENROLLMENT_HAS_RECORDS,
    ENROLLMENT_NOT_YOURS,
    EXPEL_ALREADY_REQUESTED,
    EXPEL_NOT_REQUESTED,
    FINISH_CHANGED,
    INSTRUCTOR_INVALID,
    LESSON_CANCELLED,
    ROOM_ARCHIVED,
    ROOM_BRANCH_MISMATCH,
    STUDENT_BRANCH_MISMATCH,
)
from app.education.scope import (
    branch_for_write,
    check_cohort_visible,
    cohort_filters,
    enroller,
    is_instructor,
    writer,
)
from app.export import MAX_ROWS, Col, check_cap, xlsx_response
from app.graduates.errors import CERTIFICATE_ISSUED
from app.leads.hygiene import ManualPhone
from app.metrics import cohort_enrolled, cohort_fill, has_marks, over_capacity_of
from app.metrics.donors import cohort_funding_counts
from app.metrics.money import (
    CONFIRMED as PAYMENT_CONFIRMED,
)
from app.metrics.money import (
    ZERO,
    auto_months,
    billed,
    cohort_income,
    cohort_months,
    cohort_payers,
    debt_summary,
    enrollment_money_rows,
)
from app.metrics.stale import DAYS, warning_clause, warnings_for
from app.models import (
    AppUser,
    Attendance,
    Branch,
    Cohort,
    CohortDonor,
    Course,
    Employment,
    Enrollment,
    Grade,
    Lead,
    Lesson,
    Payment,
    Room,
    Student,
)
from app.payments.api import can_view_payments
from app.permissions import allows

router = APIRouter(prefix="/api/v1", tags=["cohorts"], dependencies=[Depends(require_csrf_header)])

View = Annotated[Principal, require("cohorts", "view")]
Change = Annotated[Principal, writer("cohorts")]
Enroller = Annotated[Principal, enroller()]

MIN_DATE, MAX_DATE = date(2020, 1, 1), date(2035, 12, 31)
OPEN_FROM, OPEN_TO = time(7, 0), time(22, 0)
Day = Annotated[date, Field(ge=MIN_DATE, le=MAX_DATE)]
Capacity = Annotated[int, Field(ge=1, le=100)]
Price = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)]
BillingMonths = Annotated[int, Field(ge=1, le=36, strict=True)]
Funding = Literal["платный", "бесплатный", "донор", "смешанный"]
DonorIds = Annotated[list[uuid.UUID], Field(max_length=20)]
WEEKDAY_NAMES = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
ENROLLMENT_STATUSES = ("активный", "завершил", "выпускник", "отчислен")
ENROLLED = ENROLLMENT_STATUSES[0]
EXPELLED = ENROLLMENT_STATUSES[3]


def window_problem(start: time, end: time) -> str | None:
    """#6: a lesson starts at 07:00 or later, ends by 22:00 and lasts 30-240 minutes."""
    minutes = (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)
    if start < OPEN_FROM or end > OPEN_TO:
        return "time outside 07:00-22:00"
    if not 30 <= minutes <= 240:
        return "duration must be 30-240 minutes"
    return None


def schedule_problem(
    start_date: date, end_date: date, weekdays: list[int], start: time, end: time
) -> str | None:
    if end_date <= start_date:
        return "end_date must be after start_date"
    if not weekdays or any(not 1 <= d <= 7 for d in weekdays):
        return "weekdays: 1..7, at least one"
    return window_problem(start, end)


def _minute(t: time) -> time:
    return t.replace(second=0, microsecond=0)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CohortCreate(Strict):
    course_id: uuid.UUID
    branch_id: uuid.UUID | None = None
    instructor_id: uuid.UUID | None = None
    room_id: uuid.UUID
    start_date: Day
    end_date: Day
    weekdays: list[Annotated[int, Field(ge=1, le=7)]] = Field(min_length=1, max_length=7)
    start_time: time
    end_time: time
    capacity: Capacity
    price_month: Price | None = None  # default: the course's price
    billing_months: BillingMonths | None = None  # «месяцев к оплате»; empty: by the dates
    funding: Funding = "платный"
    donor_ids: DonorIds = Field(default_factory=list)

    @model_validator(mode="after")
    def _check(self) -> Self:
        self.weekdays = sorted(set(self.weekdays))
        self.start_time, self.end_time = _minute(self.start_time), _minute(self.end_time)
        problem = schedule_problem(
            self.start_date, self.end_date, self.weekdays, self.start_time, self.end_time
        )
        if problem:
            raise ValueError(problem)
        return self


class CohortUpdate(Strict):
    """Only the fields present change (`instructor_id: null` clears the instructor)."""

    instructor_id: uuid.UUID | None = None
    room_id: uuid.UUID | None = None
    start_date: Day | None = None
    end_date: Day | None = None
    weekdays: list[Annotated[int, Field(ge=1, le=7)]] | None = Field(
        default=None, min_length=1, max_length=7
    )
    start_time: time | None = None
    end_time: time | None = None
    capacity: Capacity | None = None
    price_month: Price | None = None
    billing_months: BillingMonths | None = None  # `null` clears it: counted by the dates again
    # sent together or alone: the funding with the cohort's donors (all of them, not a delta)
    funding: Funding | None = None
    donor_ids: DonorIds | None = None


class LessonIn(Strict):
    date: Day
    start_time: time
    end_time: time
    room_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        self.start_time, self.end_time = _minute(self.start_time), _minute(self.end_time)
        problem = window_problem(self.start_time, self.end_time)
        if problem:
            raise ValueError(problem)
        return self


class LessonMove(Strict):
    date: Day | None = None
    start_time: time | None = None
    end_time: time | None = None
    room_id: uuid.UUID | None = None


class NewStudent(Strict):
    full_name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
    ]
    phone: ManualPhone = None
    gender: Annotated[str, StringConstraints(pattern=r"^(male|female)$")] | None = None


class EnrollIn(Strict):
    student_id: uuid.UUID | None = None
    new_student: NewStudent | None = None
    # «за счёт донора»: one of the cohort's donors (a «донор» cohort with one donor sets it itself)
    donor_id: uuid.UUID | None = None
    # «не платит»: studies for free in a «платный» / «смешанный» cohort, chosen by hand
    not_paying: bool = False
    # a student who joins a running cohort: the day they actually started (cohort start .. today)
    enrolled_on: Day | None = None

    @model_validator(mode="after")
    def _one(self) -> Self:
        if (self.student_id is None) == (self.new_student is None):
            raise ValueError("give student_id or new_student")
        return self


class EnrollmentDate(Strict):
    enrolled_on: Day


class EnrollmentDates(Strict):
    enrollment_ids: Annotated[list[uuid.UUID], Field(min_length=1, max_length=500)]
    enrolled_on: Day


RemoveNote = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]


class EnrollmentsRemove(Strict):
    ids: Annotated[list[uuid.UUID], Field(min_length=1, max_length=200)]
    reason: RemoveReason
    note: RemoveNote | None = None

    @field_validator("ids")
    @classmethod
    def _unique(cls, ids: list[uuid.UUID]) -> list[uuid.UUID]:
        if len(set(ids)) != len(ids):
            raise ValueError("ids repeat")
        return ids


class EnrollmentReview(Strict):
    needs_review: bool


class EnrollmentFunding(Strict):
    """`donor_id` null = the student pays themself (a «смешанный» cohort only); `not_paying` =
    nobody pays («не платит», a «платный» / «смешанный» cohort, never with a donor)."""

    donor_id: uuid.UUID | None
    not_paying: bool = False


class EnrollmentStatus(Strict):
    status: Annotated[str, StringConstraints(pattern=r"^(активный|завершил|выпускник|отчислен)$")]


class ExpelReject(Strict):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None


def _hm(t: time) -> str:
    return t.strftime("%H:%M")


def _snapshot(c: Cohort) -> dict[str, Any]:
    return {
        "code": c.code,
        "course_id": c.course_id,
        "instructor_id": c.instructor_id,
        "room_id": c.room_id,
        "start_date": c.start_date,
        "end_date": c.end_date,
        "weekdays": list(c.weekdays),
        "start_time": _hm(c.start_time),
        "end_time": _hm(c.end_time),
        "capacity": c.capacity,
        "price_month": str(c.price_month),
        "billing_months": c.billing_months,
        "funding": c.funding,
        "status": c.status,
    }


def _out(
    c: Cohort,
    course: str,
    branch: str,
    instructor: str | None,
    room: str,
    fill: dict[str, Any],
    donors: list[dict[str, Any]],
    seats: dict[str, int],
    stale: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "id": c.id,
        "version": c.version,
        "code": c.code,
        "course_id": c.course_id,
        "course_name": course,
        "branch_id": c.branch_id,
        "branch_name": branch,
        "instructor_id": c.instructor_id,
        "instructor_name": instructor,
        "room_id": c.room_id,
        "room_name": room,
        "start_date": c.start_date,
        "end_date": c.end_date,
        "weekdays": list(c.weekdays),
        "start_time": _hm(c.start_time),
        "end_time": _hm(c.end_time),
        "capacity": c.capacity,
        "price_month": c.price_month,
        # «месяцев к оплате»: set by hand (or null), by the dates, and the one that counts
        "billing_months": c.billing_months,
        "auto_months": auto_months(c.start_date, c.end_date),
        "months": cohort_months(c.start_date, c.end_date, c.billing_months),
        "funding": c.funding,
        "donors": donors,
        # enrolled students who pay / are paid for by a donor / study free
        "seats": seats,
        "status": c.status,
        "overdue": st.is_overdue(c),
        "stale": stale,
        "fill": fill,
    }


def _select() -> Any:
    return (
        select(Cohort, Course.name, Branch.name, AppUser.full_name, Room.name)
        .join(Course, Course.id == Cohort.course_id)
        .join(Branch, Branch.id == Cohort.branch_id)
        .join(Room, Room.id == Cohort.room_id)
        .outerjoin(AppUser, AppUser.id == Cohort.instructor_id)
    )


async def _outs(db: AsyncSession, rows: Sequence[Any]) -> list[dict[str, Any]]:
    fill = await cohort_fill(db, [r[0] for r in rows])
    stale = await warnings_for(db, [r[0].id for r in rows])
    ids = [r[0].id for r in rows]
    donors, seats = await cohort_donors(db, ids), await cohort_funding_counts(db, ids)
    return [
        _out(c, course, branch, ins, room, fill[c.id], donors[c.id], seats[c.id], stale.get(c.id))
        for c, course, branch, ins, room in rows
    ]


async def _load(
    db: AsyncSession, p: Principal, cohort_id: uuid.UUID, *, lock: bool = False
) -> Cohort:
    query = select(Cohort).where(Cohort.id == cohort_id)
    if lock:
        query = query.with_for_update()
    cohort = (await db.execute(query)).scalar_one_or_none()
    if cohort is None:
        raise DomainError(NOT_FOUND)
    check_cohort_visible(p, cohort)
    return cohort


async def _detail(db: AsyncSession, cohort_id: uuid.UUID) -> dict[str, Any]:
    rows = (await db.execute(_select().where(Cohort.id == cohort_id))).all()
    conflicts = await db.scalar(
        select(func.count())
        .select_from(Lesson)
        .where(Lesson.cohort_id == cohort_id, Lesson.instructor_conflict)
    )
    certificates = await db.scalar(
        select(func.count())
        .select_from(Enrollment)
        .where(Enrollment.cohort_id == cohort_id, Enrollment.certificate_no.is_not(None))
    )
    # lessons that came overlapping another lesson of the instructor (old data): to check;
    # issued certificates: while there are any, a finished cohort cannot be reopened
    return {
        **(await _outs(db, rows))[0],
        "instructor_conflicts": conflicts or 0,
        "certificates_issued": certificates or 0,
    }


async def _check_instructor(
    db: AsyncSession, instructor_id: uuid.UUID | None, branch_id: uuid.UUID
) -> None:
    """An active user who teaches (the flag, not the role), in the cohort's branch (or in all)."""
    if instructor_id is None:
        return
    row = (
        await db.execute(
            select(AppUser.is_active, AppUser.branch_id, AppUser.teaches).where(
                AppUser.id == instructor_id
            )
        )
    ).first()
    if row is None or not row[0] or not row[2] or row[1] not in (None, branch_id):
        raise DomainError(INSTRUCTOR_INVALID)


async def _default_rate(db: AsyncSession, instructor_id: uuid.UUID | None) -> Decimal:
    """A cohort starts with its instructor's default rate (editable per cohort afterwards)."""
    if instructor_id is None:
        return Decimal("0.00")
    rate = (
        await db.execute(select(AppUser.default_rate).where(AppUser.id == instructor_id))
    ).scalar_one()
    return Decimal(rate)


async def _room_in_branch(
    db: AsyncSession,
    p: Principal,
    room_id: uuid.UUID,
    branch_id: uuid.UUID,
    *,
    assign: bool = False,
) -> Room:
    """A room outside the user's scope is 404 like a missing one (no probing other branches).
    `assign`: the room becomes a cohort's room, which an archived room never does."""
    room = (await db.execute(select(Room).where(Room.id == room_id))).scalar_one_or_none()
    if room is None:
        raise DomainError(NOT_FOUND)
    p.check_scope(room.branch_id)
    if room.branch_id != branch_id:
        raise DomainError(ROOM_BRANCH_MISMATCH)
    if assign and room.archived_at is not None:
        raise DomainError(ROOM_ARCHIVED).for_field("room_id", "room_archived")
    return room


def _now() -> datetime:
    return clock.now()


# ---- cohorts -----------------------------------------------------------------------------


def _cohort_where(
    p: Principal,
    status: str | None,
    branch_id: uuid.UUID | None,
    q: str | None,
    overdue: bool = False,
    closing: bool = False,
    donor_id: uuid.UUID | None = None,
    funding: str | None = None,
) -> list[Any]:
    where: list[Any] = list(cohort_filters(p))
    if donor_id:
        where.append(
            exists().where(CohortDonor.cohort_id == Cohort.id, CohortDonor.donor_id == donor_id)
        )
    if funding:
        where.append(Cohort.funding == funding)
    if status:
        where.append(Cohort.status == status)
    if overdue:  # «Срок вышел, не завершён»
        where += [Cohort.status == st.ACTIVE, Cohort.end_date < st.today()]
    if closing:  # «Скоро закроется»: the last 15 days before the automatic close
        where.append(warning_clause(DAYS, st.today()))
    if branch_id:
        where.append(Cohort.branch_id == branch_id)
    if q and q.strip():
        where.append(search_clause(q, (Cohort.code, Course.name, AppUser.full_name)))
    return where


def _cohort_ordered(where: list[Any]) -> Any:
    return _select().where(*where).order_by(Cohort.start_date.desc(), Cohort.code)


@router.get("/cohorts")
async def list_cohorts(
    p: View,
    db: DB,
    status: str | None = None,
    branch_id: uuid.UUID | None = None,
    q: str | None = None,
    overdue: bool = False,
    closing: bool = False,
    donor_id: uuid.UUID | None = None,
    funding: str | None = None,
    page: Page = 1,
    page_size: PageSize = 24,
) -> dict[str, Any]:
    where = _cohort_where(p, status, branch_id, q, overdue, closing, donor_id, funding)
    total = (
        await db.execute(
            select(func.count())
            .select_from(Cohort)
            .join(Course, Course.id == Cohort.course_id)
            .outerjoin(AppUser, AppUser.id == Cohort.instructor_id)
            .where(*where)
        )
    ).scalar_one()
    rows = (
        await db.execute(_cohort_ordered(where).limit(page_size).offset((page - 1) * page_size))
    ).all()
    items = await _with_paid(db, p, await _outs(db, list(rows)))
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
    }


def _days(c: dict[str, Any]) -> str:
    return ", ".join(WEEKDAY_NAMES[d - 1] for d in sorted(c["weekdays"]))


COHORT_COLUMNS: list[Col[dict[str, Any]]] = [
    Col("Код", lambda c: c["code"]),
    Col("Курс", lambda c: c["course_name"]),
    Col("Филиал", lambda c: c["branch_name"]),
    Col("Инструктор", lambda c: c["instructor_name"]),
    Col("Аудитория", lambda c: c["room_name"]),
    Col("Начало", lambda c: c["start_date"], "date"),
    Col("Конец", lambda c: c["end_date"], "date"),
    Col("Дни", _days),
    Col("Время", lambda c: f"{c['start_time']}–{c['end_time']}"),
    Col("Студентов", lambda c: c["fill"]["enrolled"], "int"),
    Col("Мест", lambda c: c["fill"]["capacity"], "int"),
    Col("Цена за месяц", lambda c: c["price_month"], "money"),
    Col("Финансирование", lambda c: c["funding"]),
    Col("Доноры", lambda c: ", ".join(d["name"] for d in c["donors"])),
    Col("Платников", lambda c: c["seats"]["paying"], "int"),
    Col("За счёт доноров", lambda c: c["seats"]["donor"], "int"),
    Col("Бесплатно", lambda c: c["seats"]["free"], "int"),
    Col("Статус", lambda c: c["status"]),
]


PAID_COLUMNS: list[Col[dict[str, Any]]] = [
    Col("Оплатили", lambda c: c["payers"], "int"),
    Col("Оплачено, TJS", lambda c: c["income"], "money"),
]


async def _with_paid(
    db: AsyncSession, p: Principal, items: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Payers and income per cohort (metrics, one query each) for those who see payments."""
    if can_view_payments(p):
        ids = [i["id"] for i in items]
        payers, income = await cohort_payers(db, ids), await cohort_income(db, ids)
        for i in items:
            i["payers"], i["income"] = payers[i["id"]], income[i["id"]]
    return items


@router.get("/cohorts/export")
async def export_cohorts(
    p: View,
    db: DB,
    status: str | None = None,
    branch_id: uuid.UUID | None = None,
    q: str | None = None,
    overdue: bool = False,
    closing: bool = False,
    donor_id: uuid.UUID | None = None,
    funding: str | None = None,
) -> Response:
    where = _cohort_where(p, status, branch_id, q, overdue, closing, donor_id, funding)
    rows = (await db.execute(_cohort_ordered(where).limit(MAX_ROWS + 1))).all()
    check_cap(rows)
    columns = [*COHORT_COLUMNS, *PAID_COLUMNS] if can_view_payments(p) else COHORT_COLUMNS
    return await xlsx_response(
        db,
        p,
        entity="cohort",
        slug="potoki",
        title="Потоки",
        columns=columns,
        rows=await _with_paid(db, p, await _outs(db, list(rows))),
        filters={
            "status": status,
            "branch_id": branch_id,
            "q": q,
            "overdue": overdue or None,
            "closing": closing or None,
            "donor_id": donor_id,
            "funding": funding,
        },
    )


@router.get("/cohorts/instructors")
async def list_instructors(
    p: View, db: DB, branch_id: uuid.UUID | None = None
) -> list[dict[str, Any]]:
    """Active instructors who may teach in `branch_id` (their branch, or all branches): the
    choices of the cohort form. Not the users section: a manager needs no rights on it."""
    where: list[ColumnElement[bool]] = [AppUser.teaches.is_(True), AppUser.is_active.is_(True)]
    if p.branch_id is not None:
        branch_id = p.branch_id
    if branch_id:
        where.append(or_(AppUser.branch_id.is_(None), AppUser.branch_id == branch_id))
    rows = await db.execute(
        select(AppUser.id, AppUser.full_name, AppUser.branch_id)
        .where(*where)
        .order_by(AppUser.full_name)
    )
    return [{"id": i, "full_name": n, "branch_id": b} for i, n, b in rows.all()]


class BillingDates(Strict):
    start_date: Day
    end_date: Day

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.end_date < self.start_date:
            raise ValueError("end_date must be after start_date")
        return self


@router.get("/cohorts/billing-months")
async def billing_months_by_dates(
    p: View, dates: Annotated[BillingDates, Query()]
) -> dict[str, int]:
    """«Месяцев к оплате» as the dates give it: what the cohort form shows next to the empty
    field before the cohort is saved."""
    return {"months": auto_months(dates.start_date, dates.end_date)}


@router.post("/cohorts", status_code=201)
async def create_cohort(body: CohortCreate, p: Change, db: DB) -> dict[str, Any]:
    branch_id = branch_for_write(p, body.branch_id)
    course = (
        await db.execute(select(Course).where(Course.id == body.course_id))
    ).scalar_one_or_none()
    if course is None:
        raise DomainError(NOT_FOUND)
    await _room_in_branch(db, p, body.room_id, branch_id, assign=True)
    await _check_instructor(db, body.instructor_id, branch_id)
    cohort = Cohort(
        course_id=course.id,
        branch_id=branch_id,
        instructor_id=body.instructor_id,
        room_id=body.room_id,
        start_date=body.start_date,
        end_date=body.end_date,
        weekdays=body.weekdays,
        start_time=body.start_time,
        end_time=body.end_time,
        capacity=body.capacity,
        price_month=course.default_price_month if body.price_month is None else body.price_month,
        billing_months=body.billing_months,
        instructor_rate=await _default_rate(db, body.instructor_id),
        status=st.open_status(body.start_date, st.today()),
    )
    if body.funding == FREE:
        cohort.price_month = Decimal("0.00")
    db.add(cohort)
    await db.flush()
    await set_cohort_funding(db, cohort, body.funding, body.donor_ids)
    donors = [d["name"] for d in (await cohort_donors(db, [cohort.id]))[cohort.id]]
    await st.sync_status(db, cohort, p.id)
    count = await generate_lessons(db, cohort)
    await record(
        db,
        p.id,
        "cohort.create",
        "cohort",
        cohort.id,
        {
            **diff_of({}, _snapshot(cohort)),
            "instructor_rate": [None, str(cohort.instructor_rate)],
            "lessons": [0, count],
            **({"donors": [None, donors]} if donors else {}),
        },
        branch_id=cohort.branch_id,
    )
    return await _detail(db, cohort.id)


@router.get("/cohorts/{cohort_id}")
async def get_cohort(cohort_id: uuid.UUID, p: View, db: DB) -> dict[str, Any]:
    cohort = await _load(db, p, cohort_id)
    return await _detail(db, cohort.id)


_SCHEDULE_FIELDS = ("start_date", "end_date", "weekdays", "start_time", "end_time", "room_id")


@router.patch("/cohorts/{cohort_id}")
async def update_cohort(
    cohort_id: uuid.UUID, body: CohortUpdate, version: Version, p: Change, db: DB
) -> dict[str, Any]:
    cohort = await _load(db, p, cohort_id)
    await check_version(
        db,
        cohort,
        version,
        "cohort",
        lambda: _detail(db, cohort.id),
        changes=body.model_dump(exclude_unset=True),
    )
    if cohort.status == st.CANCELLED:
        raise DomainError(COHORT_CLOSED)
    before = _snapshot(cohort)
    rate_before = cohort.instructor_rate
    sent = body.model_fields_set
    schedule_before = {f: getattr(cohort, f) for f in _SCHEDULE_FIELDS}
    for field in ("start_date", "end_date", "capacity"):
        if field in sent and getattr(body, field) is not None:
            setattr(cohort, field, getattr(body, field))
    if "weekdays" in sent and body.weekdays is not None:
        cohort.weekdays = sorted(set(body.weekdays))
    if "start_time" in sent and body.start_time is not None:
        cohort.start_time = _minute(body.start_time)
    if "end_time" in sent and body.end_time is not None:
        cohort.end_time = _minute(body.end_time)
    if "price_month" in sent and body.price_month is not None:
        cohort.price_month = body.price_month
    if "billing_months" in sent:
        cohort.billing_months = body.billing_months
    funding_note: dict[str, Any] = {}
    donors_before = [d["name"] for d in (await cohort_donors(db, [cohort.id]))[cohort.id]]
    if sent & {"funding", "donor_ids"}:
        current = [
            d
            for (d,) in (
                await db.execute(
                    select(CohortDonor.donor_id).where(CohortDonor.cohort_id == cohort.id)
                )
            ).all()
        ]
        funding = body.funding or cohort.funding
        donor_ids = body.donor_ids if body.donor_ids is not None else current
        if funding not in WITH_DONORS and body.donor_ids is None:
            donor_ids = []  # «платный» / «бесплатный» drop the donors (refused while in use)
        funding_note = await set_cohort_funding(db, cohort, funding, donor_ids)
    if cohort.funding == FREE and cohort.price_month > 0:
        raise DomainError(FUNDING_DONORS_INVALID).for_field("price_month", "free_has_price")
    if schedule_problem(
        cohort.start_date, cohort.end_date, cohort.weekdays, cohort.start_time, cohort.end_time
    ):
        raise DomainError(VALIDATION_FAILED)
    if "room_id" in sent and body.room_id is not None:
        await _room_in_branch(
            db, p, body.room_id, cohort.branch_id, assign=body.room_id != cohort.room_id
        )
        cohort.room_id = body.room_id
    instructor_before = cohort.instructor_id
    if "instructor_id" in sent and body.instructor_id != cohort.instructor_id:
        await _check_instructor(db, body.instructor_id, cohort.branch_id)
        cohort.instructor_id = body.instructor_id
        cohort.instructor_rate = await _default_rate(db, body.instructor_id)
    lessons_note: list[int] | None = None
    now = _now()
    rebuild = {f: getattr(cohort, f) for f in _SCHEDULE_FIELDS} != schedule_before
    if rebuild:
        # Past lessons stay, and so does any lesson with marks; the rest ahead is rebuilt.
        removed = (
            await db.execute(
                delete(Lesson).where(
                    Lesson.cohort_id == cohort.id,
                    Lesson.starts_at > now,
                    Lesson.source == "generated",
                    ~has_marks(),
                )
            )
        ).rowcount  # type: ignore[attr-defined]
        await db.flush()
    if cohort.instructor_id != instructor_before:
        # the lessons ahead that stay (manual, with marks) go to the new instructor, checked
        await reassign_instructor(db, cohort, after=now)
    if rebuild:
        lessons_note = [removed, await generate_lessons(db, cohort, after=now)]
    await settle_conflicts(db, {instructor_before, cohort.instructor_id})
    await st.sync_status(db, cohort, p.id)
    cohort.updated_at = _now()
    await db.flush()
    diff = diff_of(before, _snapshot(cohort))
    donors_after = [d["name"] for d in (await cohort_donors(db, [cohort.id]))[cohort.id]]
    if donors_after != donors_before:
        diff["donors"] = [donors_before, donors_after]
    if funding_note.get("auto"):
        diff["donors_assigned"] = [None, funding_note["auto"]]
    if rate_before != cohort.instructor_rate:
        diff["instructor_rate"] = [str(rate_before), str(cohort.instructor_rate)]
    if lessons_note:
        diff["future_lessons"] = lessons_note
    await record(db, p.id, "cohort.update", "cohort", cohort.id, diff, branch_id=cohort.branch_id)
    return await _detail(db, cohort.id)


@router.post("/cohorts/{cohort_id}/cancel")
async def cancel_cohort(cohort_id: uuid.UUID, p: Change, db: DB) -> dict[str, Any]:
    """«Отменён» is manual and sticky; the lessons still ahead are cancelled with it."""
    cohort = await _load(db, p, cohort_id)
    if cohort.status == st.CANCELLED:
        raise DomainError(COHORT_CLOSED)
    before = cohort.status
    cohort.status = st.CANCELLED
    cohort.updated_at = _now()
    cancelled = (
        await db.execute(
            update(Lesson)
            .where(Lesson.cohort_id == cohort.id, Lesson.starts_at > _now(), ~Lesson.cancelled)
            .values(cancelled=True)
        )
    ).rowcount  # type: ignore[attr-defined]
    await settle_conflicts(db, {cohort.instructor_id})
    await record(
        db,
        p.id,
        "cohort.cancel",
        "cohort",
        cohort.id,
        {"status": [before, st.CANCELLED], "lessons_cancelled": [0, cancelled]},
        branch_id=cohort.branch_id,
    )
    return await _detail(db, cohort.id)


@router.post("/cohorts/{cohort_id}/restore")
async def restore_cohort(cohort_id: uuid.UUID, p: Change, db: DB) -> dict[str, Any]:
    cohort = await _load(db, p, cohort_id)
    if cohort.status != st.CANCELLED:
        raise DomainError(COHORT_NOT_CANCELLED)
    now = _now()
    await db.execute(
        delete(Lesson).where(
            Lesson.cohort_id == cohort.id,
            Lesson.starts_at > now,
            Lesson.source == "generated",
            ~has_marks(),
        )
    )
    await db.flush()
    cohort.status = st.open_status(cohort.start_date, st.today())
    await generate_lessons(db, cohort, after=now)
    await settle_conflicts(db, {cohort.instructor_id})
    await st.sync_status(db, cohort, p.id)
    cohort.updated_at = now
    await record(
        db,
        p.id,
        "cohort.restore",
        "cohort",
        cohort.id,
        {"status": [st.CANCELLED, cohort.status]},
        branch_id=cohort.branch_id,
    )
    return await _detail(db, cohort.id)


class FinishIn(Strict):
    graduates: int = Field(ge=0)
    completed: int = Field(ge=0)


@router.get("/cohorts/{cohort_id}/finish-preview")
async def finish_preview(cohort_id: uuid.UUID, p: Change, db: DB) -> dict[str, Any]:
    """Who the finish would make выпускник / завершил, and who is left out. Writes nothing."""
    cohort = await _load(db, p, cohort_id)
    if cohort.status != st.ACTIVE:
        raise DomainError(COHORT_NOT_ACTIVE)
    out = await st.finish_preview(db, cohort)
    # a finish keeps the debts (they stay in the debtors list); shown to who may see payments
    if can_view_payments(p):
        debtors, debt = await debt_summary(db, [Cohort.id == cohort.id])
        out["debtors"], out["debt"] = debtors, debt
    return out


@router.post("/cohorts/{cohort_id}/finish")
async def finish_cohort(
    cohort_id: uuid.UUID, body: FinishIn, version: Version, p: Change, db: DB
) -> dict[str, Any]:
    """Finish by hand (also before end_date): «завершён», the активный students close by the
    pass rule, all under row locks. The counts are what the user saw in the preview: other
    numbers now = 409 `finish_changed` with the fresh preview, nothing written."""
    cohort = await _load(db, p, cohort_id)
    await check_version(db, cohort, version, "cohort", lambda: _detail(db, cohort.id))
    if cohort.status != st.ACTIVE:
        raise DomainError(COHORT_NOT_ACTIVE)
    preview = await st.finish_preview(db, cohort, lock=True)
    if (preview["graduates"], preview["completed"]) != (body.graduates, body.completed):
        raise DomainError(FINISH_CHANGED, preview=preview)
    await st.finish(db, cohort, p.id, preview)
    cohort.updated_at = _now()
    return await _detail(db, cohort.id)


@router.post("/cohorts/{cohort_id}/reopen")
async def reopen_cohort(
    cohort_id: uuid.UUID, version: Version, p: Change, db: DB
) -> dict[str, Any]:
    """Superadmin only, and only while no certificate was issued in the cohort."""
    if not p.is_superadmin:
        raise DomainError(FORBIDDEN, section="cohorts", level="superadmin")
    cohort = await _load(db, p, cohort_id)
    await check_version(db, cohort, version, "cohort", lambda: _detail(db, cohort.id))
    if cohort.status != st.DONE:
        raise DomainError(COHORT_NOT_DONE)
    if await st.has_certificates(db, cohort):
        raise DomainError(CERTIFICATE_ISSUED)
    _, busy = await st.reopen(db, cohort, p.id)
    cohort.updated_at = _now()
    return {**await _detail(db, cohort.id), "lessons_busy": busy}


@router.delete("/cohorts/{cohort_id}", status_code=204)
async def delete_cohort(cohort_id: uuid.UUID, p: Change, db: DB) -> None:
    cohort = await _load(db, p, cohort_id)
    snapshot, branch_id = _snapshot(cohort), cohort.branch_id
    try:
        async with db.begin_nested():
            await db.delete(cohort)
            await db.flush()
    except IntegrityError as exc:
        raise DomainError(COHORT_IN_USE) from exc
    await settle_conflicts(db, {snapshot["instructor_id"]})
    await record(
        db, p.id, "cohort.delete", "cohort", cohort_id, diff_of(snapshot, {}), branch_id=branch_id
    )


# ---- lessons -----------------------------------------------------------------------------


def _lesson_out(le: Lesson, room: str) -> dict[str, Any]:
    return {
        "id": le.id,
        "version": le.version,
        "cohort_id": le.cohort_id,
        "room_id": le.room_id,
        "room_name": room,
        "date": le.lesson_date,
        "start": le.starts_at.astimezone(st.TZ).strftime("%H:%M"),
        "end": le.ends_at.astimezone(st.TZ).strftime("%H:%M"),
        "cancelled": le.cancelled,
        "source": le.source,
        "instructor_conflict": le.instructor_conflict,
    }


async def _lesson_detail(db: AsyncSession, lesson_id: uuid.UUID) -> dict[str, Any]:
    row = (
        await db.execute(
            select(Lesson, Room.name)
            .join(Room, Room.id == Lesson.room_id)
            .where(Lesson.id == lesson_id)
        )
    ).one()
    return _lesson_out(*row)


def _lesson_snapshot(le: Lesson) -> dict[str, Any]:
    return {
        "date": le.lesson_date,
        "start": le.starts_at.astimezone(st.TZ).strftime("%H:%M"),
        "end": le.ends_at.astimezone(st.TZ).strftime("%H:%M"),
        "room_id": le.room_id,
        "cancelled": le.cancelled,
    }


def _lesson_select(cohort_id: uuid.UUID) -> Any:
    return (
        select(Lesson, Room.name)
        .join(Room, Room.id == Lesson.room_id)
        .where(Lesson.cohort_id == cohort_id)
        .order_by(Lesson.starts_at)
    )


@router.get("/cohorts/{cohort_id}/lessons")
async def list_lessons(cohort_id: uuid.UUID, p: View, db: DB) -> list[dict[str, Any]]:
    cohort = await _load(db, p, cohort_id)
    rows = await db.execute(_lesson_select(cohort.id))
    return [_lesson_out(le, room) for le, room in rows.all()]


LESSON_COLUMNS: list[Col[dict[str, Any]]] = [
    Col("Дата", lambda r: r["date"], "date"),
    Col("Начало", lambda r: r["start"]),
    Col("Конец", lambda r: r["end"]),
    Col("Аудитория", lambda r: r["room_name"]),
    Col("Отменён", lambda r: r["cancelled"], "bool"),
    Col("Источник", lambda r: "Вручную" if r["source"] == "manual" else "Из расписания"),
]


@router.get("/cohorts/{cohort_id}/lessons/export")
async def export_lessons(cohort_id: uuid.UUID, p: View, db: DB) -> Response:
    cohort = await _load(db, p, cohort_id)
    rows = (await db.execute(_lesson_select(cohort.id).limit(MAX_ROWS + 1))).all()
    check_cap(rows)
    return await xlsx_response(
        db,
        p,
        entity="lesson",
        slug=f"uroki_{cohort.code}",
        title="Уроки",
        columns=LESSON_COLUMNS,
        rows=[_lesson_out(le, room) for le, room in rows],
        filters={"cohort": cohort.code},
    )


@router.post("/cohorts/{cohort_id}/lessons", status_code=201)
async def add_lesson(cohort_id: uuid.UUID, body: LessonIn, p: Change, db: DB) -> dict[str, Any]:
    cohort = await _load(db, p, cohort_id)
    if cohort.status in (st.CANCELLED, st.DONE):
        raise DomainError(COHORT_CLOSED)
    room_id = body.room_id or cohort.room_id
    await _room_in_branch(db, p, room_id, cohort.branch_id)
    starts, ends = local_dt(body.date, body.start_time), local_dt(body.date, body.end_time)
    await check_room_free(db, room_id, [(starts, ends)])
    await check_instructor_free(
        db, cohort.instructor_id, [(starts, ends)], branch_id=cohort.branch_id
    )
    lesson = Lesson(
        cohort_id=cohort.id,
        room_id=room_id,
        instructor_id=cohort.instructor_id,
        lesson_date=body.date,
        starts_at=starts,
        ends_at=ends,
        source="manual",
    )
    db.add(lesson)
    await db.flush()
    await record(
        db,
        p.id,
        "lesson.create",
        "lesson",
        lesson.id,
        diff_of({}, {"cohort": cohort.code, **_lesson_snapshot(lesson)}),
        branch_id=cohort.branch_id,
    )
    return await _lesson_detail(db, lesson.id)


async def _lesson(db: AsyncSession, p: Principal, lesson_id: uuid.UUID) -> tuple[Lesson, Cohort]:
    row = (
        await db.execute(
            select(Lesson, Cohort)
            .join(Cohort, Cohort.id == Lesson.cohort_id)
            .where(Lesson.id == lesson_id)
        )
    ).first()
    if row is None:
        raise DomainError(NOT_FOUND)
    check_cohort_visible(p, row[1])
    return row[0], row[1]


@router.patch("/lessons/{lesson_id}")
async def move_lesson(
    lesson_id: uuid.UUID, body: LessonMove, version: Version, p: Change, db: DB
) -> dict[str, Any]:
    lesson, cohort = await _lesson(db, p, lesson_id)
    await check_version(db, lesson, version, "lesson", lambda: _lesson_detail(db, lesson.id))
    if lesson.cancelled:
        raise DomainError(LESSON_CANCELLED)
    if cohort.status == st.CANCELLED:
        raise DomainError(COHORT_CLOSED)
    before = _lesson_snapshot(lesson)
    day = body.date or lesson.lesson_date
    start = body.start_time or lesson.starts_at.astimezone(st.TZ).time()
    end = body.end_time or lesson.ends_at.astimezone(st.TZ).time()
    start, end = _minute(start), _minute(end)
    if window_problem(start, end) or not MIN_DATE <= day <= MAX_DATE:
        raise DomainError(VALIDATION_FAILED)
    room_id = body.room_id or lesson.room_id
    await _room_in_branch(db, p, room_id, cohort.branch_id)
    starts, ends = local_dt(day, start), local_dt(day, end)
    await check_room_free(db, room_id, [(starts, ends)], ignore_lesson=lesson.id)
    await check_instructor_free(
        db, lesson.instructor_id, [(starts, ends)], branch_id=cohort.branch_id,
        ignore_lesson=lesson.id,
    )  # fmt: skip
    lesson.source = "manual"  # a moved lesson is no longer the schedule's to rebuild
    lesson.instructor_conflict = False  # checked like any other lesson now
    lesson.room_id, lesson.lesson_date, lesson.starts_at, lesson.ends_at = (
        room_id,
        day,
        starts,
        ends,
    )
    await db.flush()
    await settle_conflicts(db, {lesson.instructor_id})
    await record(
        db,
        p.id,
        "lesson.move",
        "lesson",
        lesson.id,
        diff_of(before, _lesson_snapshot(lesson)),
        branch_id=cohort.branch_id,
    )
    return await _lesson_detail(db, lesson.id)


@router.post("/lessons/{lesson_id}/cancel")
async def cancel_lesson(lesson_id: uuid.UUID, p: Change, db: DB) -> dict[str, Any]:
    lesson, cohort = await _lesson(db, p, lesson_id)
    if lesson.cancelled:
        raise DomainError(LESSON_CANCELLED)
    lesson.cancelled = True
    await db.flush()
    await settle_conflicts(db, {lesson.instructor_id})
    await record(
        db,
        p.id,
        "lesson.cancel",
        "lesson",
        lesson.id,
        {"cancelled": [False, True], "date": [None, lesson.lesson_date]},
        branch_id=cohort.branch_id,
    )
    return await _lesson_detail(db, lesson.id)


# ---- enrollments -------------------------------------------------------------------------


def _enrollment_out(
    e: Enrollment,
    s: Student,
    me: uuid.UUID | None = None,
    records: bool = True,
    debt: Decimal | None = None,
) -> dict[str, Any]:
    """`created_by_me` / `deletable` are hints for the instructor's UI: their own row, still
    active, with no payments, marks, grades or job. The DELETE endpoint decides again.
    `has_debt` is the yes / no only (the amount is for who sees payments, elsewhere)."""
    mine = me is not None and e.created_by == me
    return {
        "id": e.id,
        "version": e.version,
        "cohort_id": e.cohort_id,
        "student_id": s.id,
        "student_name": s.full_name,
        "phone": s.phone,
        "status": e.status,
        "status_manual": e.status_manual,
        "certificate_no": e.certificate_no,
        "enrolled_at": e.enrolled_at,
        "needs_review": e.needs_review,
        "review_reason": e.review_reason,
        # None: pays themself (or a free cohort) unless `not_paying`; `pays_from`: moved from a
        # donor or «не платит» to paying then
        "donor_id": e.donor_id,
        "not_paying": e.not_paying,
        "pays_from": e.pays_from,
        "created_by_me": mine,
        "deletable": mine and not records and e.status == ENROLLED,
        "has_debt": debt is not None and debt > 0,
        "expel_requested_at": e.expel_requested_at,
        "expel_rejected_at": e.expel_rejected_at,
        "expel_reject_reason": e.expel_reject_reason,
    }


async def _debts(
    db: AsyncSession, rows: Sequence[tuple[Enrollment, Cohort]]
) -> dict[uuid.UUID, Decimal]:
    """The debt now of each enrollment, in one pass (a cancelled cohort owes nothing)."""
    money_rows = []
    for e, c in rows:
        since, price = billed(e, c)
        if c.status != st.CANCELLED:
            money_rows.append(
                (e.id, since, e.status, price, c.start_date, c.end_date, c.billing_months)
            )
    return {i: m["debt"] for i, m in (await enrollment_money_rows(db, money_rows)).items()}


async def _row_out(
    db: AsyncSession, p: Principal, e: Enrollment, s: Student, c: Cohort
) -> dict[str, Any]:
    busy = await _with_records(db, [e.id])
    debt = (await _debts(db, [(e, c)])).get(e.id)
    return _enrollment_out(e, s, p.id, e.id in busy, debt)


def _enrollment_select(cohort_id: uuid.UUID) -> Any:
    return (
        select(Enrollment, Student)
        .join(Student, Student.id == Enrollment.student_id)
        .where(Enrollment.cohort_id == cohort_id, Enrollment.live())
        .order_by(Student.full_name, Enrollment.id)
    )


@router.get("/cohorts/{cohort_id}/enrollments")
async def list_enrollments(cohort_id: uuid.UUID, p: View, db: DB) -> list[dict[str, Any]]:
    cohort = await _load(db, p, cohort_id)
    rows = (await db.execute(_enrollment_select(cohort.id))).all()
    busy = await _with_records(db, [e.id for e, _ in rows])
    debts = await _debts(db, [(e, cohort) for e, _ in rows])
    return [_enrollment_out(e, s, p.id, e.id in busy, debts.get(e.id)) for e, s in rows]


async def _with_records(db: AsyncSession, ids: list[uuid.UUID]) -> set[uuid.UUID]:
    """The enrollments among `ids` that have a payment (any status), a mark, a grade or a job."""
    if not ids:
        return set()
    query: Any = union(
        select(Payment.enrollment_id).where(Payment.enrollment_id.in_(ids)),
        select(Attendance.enrollment_id).where(Attendance.enrollment_id.in_(ids)),
        select(Grade.enrollment_id).where(Grade.enrollment_id.in_(ids)),
        select(Employment.enrollment_id).where(Employment.enrollment_id.in_(ids)),
    )
    return set((await db.execute(query)).scalars())


ENROLLMENT_COLUMNS: list[Col[dict[str, Any]]] = [
    Col("Студент", lambda r: r["student_name"]),
    Col("Телефон", lambda r: r["phone"]),
    Col("Статус", lambda r: r["status"]),
    Col("Финансирование", lambda r: r["funding_label"]),
    Col("Зачислен", lambda r: r["enrolled_at"], "date"),
]


@router.get("/cohorts/{cohort_id}/enrollments/export")
async def export_enrollments(cohort_id: uuid.UUID, p: View, db: DB) -> Response:
    cohort = await _load(db, p, cohort_id)
    rows = (await db.execute(_enrollment_select(cohort.id).limit(MAX_ROWS + 1))).all()
    check_cap(rows)
    names = await donor_names(db, [e.donor_id for e, _ in rows])
    return await xlsx_response(
        db,
        p,
        entity="enrollment",
        slug=f"studenty_{cohort.code}",
        title="Студенты потока",
        columns=ENROLLMENT_COLUMNS,
        rows=[
            {
                **_enrollment_out(e, s),
                "funding_label": funding_label(
                    cohort.funding, names.get(e.donor_id) if e.donor_id else None, e.not_paying
                ),
            }
            for e, s in rows
        ],
        filters={"cohort": cohort.code},
    )


@router.post("/cohorts/{cohort_id}/enrollments", status_code=201)
async def enroll(cohort_id: uuid.UUID, body: EnrollIn, p: Enroller, db: DB) -> dict[str, Any]:
    return await enroll_into(db, p, cohort_id, body, enrolled_on=body.enrolled_on)


async def enroll_into(
    db: AsyncSession,
    p: Principal,
    cohort_id: uuid.UUID,
    body: EnrollIn,
    *,
    enrolled_on: date | None = None,
) -> dict[str, Any]:
    """The one enrollment path (cohort page and journal import). A manager enrolls an existing
    student or creates one; an instructor only creates a new student, and only in their own
    cohort (another one is 404 via `_load`). `enrolled_on` back-dates the enrollment to a past
    day (the first lesson the journal has a mark for), so earlier marks are not before it."""
    if is_instructor(p):
        if body.student_id is not None:
            raise DomainError(FORBIDDEN, section="students", level="view")
    elif body.new_student is not None and not allows(p.level("students"), "change"):
        raise DomainError(FORBIDDEN, section="students", level="change")
    if enrolled_on is not None and enrolled_on < st.today():
        _no_instructor(p)
    if enrolled_on is not None and enrolled_on > st.today():
        raise DomainError(ENROLLED_ON_FUTURE).for_field("enrolled_on", "enrolled_on_future")
    cohort = await _load(db, p, cohort_id, lock=True)
    if cohort.status in (st.CANCELLED, st.DONE):
        raise DomainError(COHORT_CLOSED)
    over = over_capacity_of(
        (await cohort_enrolled(db, [cohort.id]))[cohort.id] + 1, cohort.capacity
    )
    # Whether a student pays is the manager's decision. In a «донор» cohort nobody pays
    # themselves, so there the instructor still says which donor.
    if is_instructor(p) and (
        body.not_paying or (body.donor_id is not None and cohort.funding != DONOR)
    ):
        raise DomainError(FORBIDDEN, section="payments", level="change")
    donor_id = await enrollment_donor(db, cohort, body.donor_id)
    check_not_paying(cohort, donor_id, body.not_paying)
    if body.new_student is not None:
        student = Student(
            full_name=body.new_student.full_name,
            phone=body.new_student.phone or None,
            gender=body.new_student.gender,
            branch_id=cohort.branch_id,
            created_by=p.id,
        )
        db.add(student)
        await db.flush()
        await record(
            db,
            p.id,
            "student.create",
            "student",
            student.id,
            diff_of({}, {"full_name": student.full_name, "phone": student.phone}),
            branch_id=student.branch_id,
        )
    else:
        found = (
            await db.execute(select(Student).where(Student.id == body.student_id))
        ).scalar_one_or_none()
        if found is None:
            raise DomainError(NOT_FOUND)
        p.check_scope(found.branch_id)
        if found.branch_id != cohort.branch_id:
            raise DomainError(STUDENT_BRANCH_MISMATCH)
        student = found
        # removed from this cohort before: the old row comes back as it was, never a second one
        old = (
            await db.execute(
                select(Enrollment)
                .where(
                    Enrollment.cohort_id == cohort.id,
                    Enrollment.student_id == student.id,
                    Enrollment.removed_at.is_not(None),
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if old is not None:
            return {**await _restore(db, p, old, student, cohort), "restored": True}
    enrollment = Enrollment(
        cohort_id=cohort.id,
        student_id=student.id,
        created_by=p.id,
        donor_id=donor_id,
        not_paying=body.not_paying,
    )
    if enrolled_on is not None and enrolled_on < st.today():
        enrollment.enrolled_at = local_dt(max(enrolled_on, cohort.start_date), time(0, 0))
    db.add(enrollment)
    await db.flush()  # unique(cohort_id, student_id): a second enrollment is a 409 (#4)
    donor = (await donor_names(db, [donor_id])).get(donor_id) if donor_id else None
    await record(
        db,
        p.id,
        "enrollment.create",
        "enrollment",
        enrollment.id,
        {
            "cohort": [None, cohort.code],
            "student": [None, student.full_name],
            "status": [None, enrollment.status],
            **({"over_capacity": [None, over]} if over else {}),
            **({"donor": [None, donor]} if donor else {}),
            **({"not_paying": [None, True]} if body.not_paying else {}),
        },
        branch_id=cohort.branch_id,
    )
    return {**_enrollment_out(enrollment, student, p.id, records=False), "over_capacity": over}


async def _enrollment(
    db: AsyncSession,
    p: Principal,
    enrollment_id: uuid.UUID,
    *,
    lock: bool = False,
    removed: bool | None = False,
) -> tuple[Enrollment, Student, Cohort]:
    """A visible enrollment; a removed one is 404 unless `removed` is None (either kind)."""
    query = (
        select(Enrollment, Student, Cohort)
        .join(Student, Student.id == Enrollment.student_id)
        .join(Cohort, Cohort.id == Enrollment.cohort_id)
        .where(Enrollment.id == enrollment_id)
    )
    if removed is False:
        query = query.where(Enrollment.live())
    if lock:  # a mark or payment written meanwhile waits for us (its FK locks the row)
        query = query.with_for_update(of=[Enrollment, Student])
    row = (await db.execute(query)).first()
    if row is None:
        raise DomainError(NOT_FOUND)
    check_cohort_visible(p, row[2])
    return row[0], row[1], row[2]


def _clear_expel_request(e: Enrollment) -> None:
    e.expel_requested_at = e.expel_requested_by = None
    e.expel_rejected_at = e.expel_reject_reason = None


def _check_certificate(e: Enrollment, status: str) -> None:
    # A certificate issued to a graduate keeps the status «выпускник». One issued knowingly to a
    # non-graduate (superadmin setting, with a comment) did not depend on the status, so the
    # status stays editable; the certificate itself is changed only by reissue or revoke.
    if e.certificate_no and not e.certificate_non_graduate and status != st.GRADUATE:
        raise DomainError(CERTIFICATE_ISSUED)


@router.patch("/enrollments/{enrollment_id}")
async def set_enrollment_status(
    enrollment_id: uuid.UUID, body: EnrollmentStatus, version: Version, p: Enroller, db: DB
) -> dict[str, Any]:
    enrollment, student, cohort = await _enrollment(db, p, enrollment_id)
    # an instructor (own cohort, checked above) only expels an active student; any other
    # status change stays with the manager
    expels = body.status == EXPELLED and enrollment.status == ENROLLED
    if is_instructor(p) and not expels:
        raise DomainError(FORBIDDEN, section="cohorts", level="change")
    await check_version(
        db,
        enrollment,
        version,
        "enrollment",
        lambda: _enrollment_out(enrollment, student),
        changes=body.model_dump(exclude_unset=True),
    )
    if body.status == "активный" and cohort.status in (st.CANCELLED, st.DONE):
        raise DomainError(COHORT_CLOSED)  # #11: a finished cohort has no active students
    _check_certificate(enrollment, body.status)
    if is_instructor(p) and (await _debts(db, [(enrollment, cohort)])).get(enrollment.id, ZERO) > 0:
        # a debtor is not expelled by the instructor: the request waits for a manager
        if enrollment.expel_requested_at is not None:
            raise DomainError(EXPEL_ALREADY_REQUESTED)
        _clear_expel_request(enrollment)
        enrollment.expel_requested_at = _now()
        enrollment.expel_requested_by = p.id
        await db.flush()
        await record(
            db,
            p.id,
            "enrollment.expel_request",
            "enrollment",
            enrollment.id,
            {"cohort": [None, cohort.code], "student": [None, student.full_name]},
            branch_id=cohort.branch_id,
        )
        return await _row_out(db, p, enrollment, student, cohort)
    before = enrollment.status
    enrollment.status = body.status
    enrollment.status_manual = True  # a grade change no longer re-evaluates it
    _clear_expel_request(enrollment)
    await db.flush()
    await record(
        db,
        p.id,
        "enrollment.update",
        "enrollment",
        enrollment.id,
        {"status": [before, body.status], "cohort": [None, cohort.code]},
        branch_id=cohort.branch_id,
    )
    return await _row_out(db, p, enrollment, student, cohort)


@router.get("/enrollments/expel-requests")
async def list_expel_requests(p: Change, db: DB) -> list[dict[str, Any]]:
    """The expels instructors asked for, waiting for a manager: oldest first. The debt amount is
    for who sees payments."""
    requester = aliased(AppUser)
    rows = (
        await db.execute(
            select(Enrollment, Student, Cohort, requester.full_name)
            .join(Student, Student.id == Enrollment.student_id)
            .join(Cohort, Cohort.id == Enrollment.cohort_id)
            .outerjoin(requester, requester.id == Enrollment.expel_requested_by)
            .where(
                Enrollment.expel_requested_at.is_not(None), Enrollment.live(), *cohort_filters(p)
            )
            .order_by(Enrollment.expel_requested_at, Enrollment.id)
        )
    ).all()
    debts = await _debts(db, [(e, c) for e, _, c, _ in rows]) if can_view_payments(p) else {}
    return [
        {
            "id": e.id,
            "version": e.version,
            "student_name": s.full_name,
            "cohort_id": c.id,
            "cohort_code": c.code,
            "instructor_name": who,
            "requested_at": e.expel_requested_at,
            **({"debt": debts.get(e.id, ZERO)} if can_view_payments(p) else {}),
        }
        for e, s, c, who in rows
    ]


async def _pending_request(
    db: AsyncSession, p: Principal, enrollment_id: uuid.UUID, version: int
) -> tuple[Enrollment, Student, Cohort]:
    enrollment, student, cohort = await _enrollment(db, p, enrollment_id, lock=True)
    await check_version(
        db, enrollment, version, "enrollment", lambda: _enrollment_out(enrollment, student)
    )
    if enrollment.expel_requested_at is None:
        raise DomainError(EXPEL_NOT_REQUESTED)
    return enrollment, student, cohort


@router.post("/enrollments/{enrollment_id}/expel-request/approve")
async def approve_expel_request(
    enrollment_id: uuid.UUID, version: Version, p: Change, db: DB
) -> dict[str, Any]:
    if is_instructor(p):
        raise DomainError(FORBIDDEN, section="cohorts", level="change")
    enrollment, student, cohort = await _pending_request(db, p, enrollment_id, version)
    _check_certificate(enrollment, EXPELLED)
    before = enrollment.status
    enrollment.status = EXPELLED
    enrollment.status_manual = True
    _clear_expel_request(enrollment)
    await db.flush()
    await record(
        db,
        p.id,
        "enrollment.expel_approve",
        "enrollment",
        enrollment.id,
        {"status": [before, EXPELLED], "cohort": [None, cohort.code]},
        branch_id=cohort.branch_id,
    )
    return await _row_out(db, p, enrollment, student, cohort)


@router.post("/enrollments/{enrollment_id}/expel-request/reject")
async def reject_expel_request(
    enrollment_id: uuid.UUID, body: ExpelReject, version: Version, p: Change, db: DB
) -> dict[str, Any]:
    if is_instructor(p):
        raise DomainError(FORBIDDEN, section="cohorts", level="change")
    enrollment, student, cohort = await _pending_request(db, p, enrollment_id, version)
    _clear_expel_request(enrollment)
    enrollment.expel_rejected_at = _now()
    enrollment.expel_reject_reason = body.reason or None
    await db.flush()
    await record(
        db,
        p.id,
        "enrollment.expel_reject",
        "enrollment",
        enrollment.id,
        {"cohort": [None, cohort.code], **({"reason": [None, body.reason]} if body.reason else {})},
        branch_id=cohort.branch_id,
    )
    return await _row_out(db, p, enrollment, student, cohort)


@router.patch("/enrollments/{enrollment_id}/funding")
async def set_enrollment_funding(
    enrollment_id: uuid.UUID, body: EnrollmentFunding, version: Version, p: Change, db: DB
) -> dict[str, Any]:
    """«Платит сам» ↔ «за счёт донора X» ↔ «не платит» (rules in `app.donors.funding`). Moving
    to paying themself starts the debt from this month (`pays_from`)."""
    enrollment, student, cohort = await _enrollment(db, p, enrollment_id)
    await check_version(
        db,
        enrollment,
        version,
        "enrollment",
        lambda: _enrollment_out(enrollment, student),
        changes=body.model_dump(exclude_unset=True),
    )
    started = enrollment.pays_from
    diff = await change_enrollment_funding(db, cohort, enrollment, body.donor_id, body.not_paying)
    if diff is None:
        return _enrollment_out(enrollment, student)
    if enrollment.pays_from != started and enrollment.pays_from is not None:
        diff["pays_from"] = [None, enrollment.pays_from.astimezone(st.TZ).strftime("%Y-%m")]
    await record(
        db,
        p.id,
        "enrollment.funding",
        "enrollment",
        enrollment.id,
        {**diff, "cohort": [None, cohort.code]},
        branch_id=cohort.branch_id,
    )
    return _enrollment_out(enrollment, student)


@router.patch("/enrollments/{enrollment_id}/review")
async def set_enrollment_review(
    enrollment_id: uuid.UUID, body: EnrollmentReview, version: Version, p: Change, db: DB
) -> dict[str, Any]:
    """A manager clears (or sets) the import's «check» flag of an enrollment."""
    enrollment, student, cohort = await _enrollment(db, p, enrollment_id)
    await check_version(
        db,
        enrollment,
        version,
        "enrollment",
        lambda: _enrollment_out(enrollment, student),
        changes=body.model_dump(exclude_unset=True),
    )
    before = enrollment.needs_review
    enrollment.needs_review = body.needs_review
    if not body.needs_review:
        enrollment.review_reason = None
    await db.flush()
    await record(
        db,
        p.id,
        "enrollment.update",
        "enrollment",
        enrollment.id,
        {"needs_review": [before, body.needs_review], "cohort": [None, cohort.code]},
        branch_id=cohort.branch_id,
    )
    return _enrollment_out(enrollment, student)


# ---- enrollment date ---------------------------------------------------------------------
# A student added to a running cohort gets today as the enrollment day, so the lessons before it
# take no marks (`enrolled_by`). The day can be moved back to when they really started (not
# before the cohort start, not after today). Same rights as enrolling: an instructor in their own
# cohort. Moving it later never drops marks: a mark before the new day refuses the change.
# Back-dating adds the months since then to the debt (`owed_month_numbers`): the preview and the
# answer show it to who sees payments.


def _enrolled_day(e: Enrollment) -> date:
    return e.enrolled_at.astimezone(st.TZ).date()


def _new_enrolled_on(cohort: Cohort, day: date) -> date:
    if day > st.today():
        raise DomainError(ENROLLED_ON_FUTURE).for_field("enrolled_on", "enrolled_on_future")
    return max(day, cohort.start_date)


async def _debt_change(
    db: AsyncSession, p: Principal, e: Enrollment, cohort: Cohort, day: date
) -> dict[str, Decimal] | None:
    """{before, after}: the debt now and with the enrollment day `day`; None for who does not
    see payments and for a student who owes nothing anyway (free cohort, donor)."""
    since, price = billed(e, cohort)
    if not can_view_payments(p) or price <= 0:
        return None
    moved = local_dt(day, time(0, 0))
    after_since = max(moved, e.pays_from) if e.pays_from else moved
    rows = [
        (e.id, s, e.status, price, cohort.start_date, cohort.end_date, cohort.billing_months)
        for s in (since, after_since)
    ]
    before = (await enrollment_money_rows(db, rows[:1]))[e.id]["debt"]
    after = (await enrollment_money_rows(db, rows[1:]))[e.id]["debt"]
    return {"before": before, "after": after}


async def _first_mark_before(db: AsyncSession, e: Enrollment, day: date) -> date | None:
    return await db.scalar(
        select(func.min(Lesson.lesson_date))
        .join(Attendance, Attendance.lesson_id == Lesson.id)
        .where(Attendance.enrollment_id == e.id, Lesson.lesson_date < day)
    )


def _no_instructor(p: Principal) -> None:
    """Moving the enrollment day is for admin and manager; an instructor sees it read-only."""
    if is_instructor(p):
        raise DomainError(FORBIDDEN, section="cohorts", level="change")


@router.get("/enrollments/{enrollment_id}/enrolled-on")
async def preview_enrollment_date(
    enrollment_id: uuid.UUID, enrolled_on: date, p: Enroller, db: DB
) -> dict[str, Any]:
    """What the change would do: the day it lands on (clamped to the cohort start) and the debt."""
    _no_instructor(p)
    enrollment, _, cohort = await _enrollment(db, p, enrollment_id)
    day = _new_enrolled_on(cohort, enrolled_on)
    return {
        "enrolled_on": day,
        "first_mark": await _first_mark_before(db, enrollment, day),
        "debt": await _debt_change(db, p, enrollment, cohort, day),
    }


@router.patch("/enrollments/{enrollment_id}/enrolled-on")
async def set_enrollment_date(
    enrollment_id: uuid.UUID, body: EnrollmentDate, version: Version, p: Enroller, db: DB
) -> dict[str, Any]:
    _no_instructor(p)
    enrollment, student, cohort = await _enrollment(db, p, enrollment_id, lock=True)
    await check_version(
        db,
        enrollment,
        version,
        "enrollment",
        lambda: _enrollment_out(enrollment, student),
        changes=body.model_dump(mode="json"),
    )
    day = _new_enrolled_on(cohort, body.enrolled_on)
    before = _enrolled_day(enrollment)
    if day == before:
        return {**_enrollment_out(enrollment, student, p.id), "debt": None}
    if day > before and (first := await _first_mark_before(db, enrollment, day)):
        raise DomainError(ENROLLED_ON_HAS_MARKS, first_mark=first).for_field(
            "enrolled_on", "enrolled_on_has_marks"
        )
    debt = await _debt_change(db, p, enrollment, cohort, day)
    enrollment.enrolled_at = local_dt(day, time(0, 0))
    await db.flush()
    await record(
        db,
        p.id,
        "enrollment.date",
        "enrollment",
        enrollment.id,
        {"enrolled_on": [before.isoformat(), day.isoformat()], "cohort": [None, cohort.code]},
        branch_id=cohort.branch_id,
    )
    busy = await _with_records(db, [enrollment.id])
    return {**_enrollment_out(enrollment, student, p.id, enrollment.id in busy), "debt": debt}


@router.post("/cohorts/{cohort_id}/enrollments/enrolled-date")
async def set_enrollment_dates(
    cohort_id: uuid.UUID, body: EnrollmentDates, p: Enroller, db: DB
) -> dict[str, int]:
    """The same day for many enrollments of one cohort, all or nothing: a foreign id or a mark
    before the new day refuses the whole batch."""
    _no_instructor(p)
    cohort = await _load(db, p, cohort_id)
    ids = set(body.enrollment_ids)
    rows = (
        (
            await db.execute(
                select(Enrollment)
                .where(Enrollment.cohort_id == cohort.id, Enrollment.id.in_(ids), Enrollment.live())
                .order_by(Enrollment.id)
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    if len(rows) != len(ids):
        raise DomainError(NOT_FOUND)
    day = _new_enrolled_on(cohort, body.enrolled_on)
    changed = 0
    for e in rows:
        before = _enrolled_day(e)
        if day == before:
            continue
        if day > before and (first := await _first_mark_before(db, e, day)):
            raise DomainError(ENROLLED_ON_HAS_MARKS, first_mark=first).for_field(
                "enrolled_on", "enrolled_on_has_marks"
            )
        e.enrolled_at = local_dt(day, time(0, 0))
        await db.flush()
        await record(
            db,
            p.id,
            "enrollment.date",
            "enrollment",
            e.id,
            {"enrolled_on": [before.isoformat(), day.isoformat()], "cohort": [None, cohort.code]},
            branch_id=cohort.branch_id,
        )
        changed += 1
    return {"updated": changed}


def _why(reason: RemoveReason, note: str | None) -> dict[str, Any]:
    """The audit fields of a removal; «Другое» says nothing without a comment."""
    if reason == "other" and not note:
        raise DomainError(VALIDATION_FAILED).for_field("note", "missing")
    why: dict[str, Any] = {"reason": [None, REMOVE_REASONS[reason]]}
    if note:
        why["note"] = [None, note]
    return why


@router.post("/cohorts/{cohort_id}/enrollments/remove")
async def remove_enrollments(
    cohort_id: uuid.UUID, body: EnrollmentsRemove, p: Enroller, db: DB
) -> dict[str, Any]:
    """Many removals from one cohort. A foreign id refuses the whole batch. A row already removed
    is listed in `skipped` (`already_removed`); so is, for an instructor, a row they may not take
    back, with the code a single removal would answer."""
    why = _why(body.reason, body.note)
    cohort = await _load(db, p, cohort_id)
    # all locks up front, in id order, so two calls at once cannot deadlock
    rows = (
        await db.execute(
            select(Enrollment, Student)
            .join(Student, Student.id == Enrollment.student_id)
            .where(Enrollment.cohort_id == cohort.id, Enrollment.id.in_(body.ids))
            .order_by(Enrollment.id)
            .with_for_update(of=[Enrollment, Student])
        )
    ).all()
    if len(rows) != len(body.ids):
        raise DomainError(NOT_FOUND)
    removed = 0
    skipped: list[dict[str, Any]] = []
    for enrollment, student in rows:
        skip = {"id": enrollment.id, "student_name": student.full_name}
        if enrollment.removed_at is not None:
            skipped.append({**skip, "code": ALREADY_REMOVED})
            continue
        try:
            # refuses before it changes anything, so the other rows go on
            await _remove(db, p, enrollment, student, cohort, body.reason, body.note, why)
        except DomainError as e:
            skipped.append({**skip, "code": e.error.code})
        else:
            removed += 1
    return {"removed": removed, "skipped": skipped}


@router.delete("/enrollments/{enrollment_id}", status_code=204)
async def remove_enrollment(
    enrollment_id: uuid.UUID,
    p: Enroller,
    db: DB,
    reason: RemoveReason,
    note: Annotated[RemoveNote | None, Query()] = None,
) -> None:
    """Removes one enrollment; one already removed stays as it is (nothing to do)."""
    why = _why(reason, note)
    enrollment, student, cohort = await _enrollment(db, p, enrollment_id, lock=True, removed=None)
    if enrollment.removed_at is None:
        await _remove(db, p, enrollment, student, cohort, reason, note, why)


async def _remove(
    db: AsyncSession,
    p: Principal,
    enrollment: Enrollment,
    student: Student,
    cohort: Cohort,
    reason: RemoveReason,
    note: str | None,
    why: dict[str, Any],
) -> None:
    """Takes one locked, live enrollment out of its cohort, or raises before changing anything.
    Nothing is deleted: payments, marks, the grade, a certificate and a job stay attached, the row
    is only hidden (`Enrollment.live`) and listed among the cohort's removed ones until a restore.
    An instructor's own mistaken add is the exception (`_remove_own`)."""
    if is_instructor(p):
        await _remove_own(db, p, enrollment, student, cohort, why)
        return
    enrollment.removed_at = _now()
    enrollment.removed_by = p.id
    enrollment.remove_reason = reason
    enrollment.remove_note = note or None
    await db.flush()
    paid = await db.scalar(
        select(func.count()).select_from(Payment).where(Payment.enrollment_id == enrollment.id)
    )
    await record(
        db,
        p.id,
        "enrollment.remove",
        "enrollment",
        enrollment.id,
        {
            "cohort": [None, cohort.code],
            "student": [None, student.full_name],
            **why,
            **({"payments": [None, paid]} if paid else {}),
        },
        branch_id=cohort.branch_id,
    )


@router.post("/enrollments/{enrollment_id}/restore")
async def restore_enrollment(enrollment_id: uuid.UUID, p: Change, db: DB) -> dict[str, Any]:
    """Puts a removed enrollment back as it was (status, marks, grade, payments). A live one is
    answered as it is. A finished or cancelled cohort takes nobody back (reopen it first)."""
    enrollment, student, cohort = await _enrollment(db, p, enrollment_id, lock=True, removed=None)
    if enrollment.removed_at is None:
        return await _row_out(db, p, enrollment, student, cohort)
    cohort = await _load(db, p, cohort.id, lock=True)
    return await _restore(db, p, enrollment, student, cohort)


async def _restore(
    db: AsyncSession, p: Principal, enrollment: Enrollment, student: Student, cohort: Cohort
) -> dict[str, Any]:
    """Clears the removal of a locked enrollment (cohort locked too, for the capacity count)."""
    over = over_capacity_of(
        (await cohort_enrolled(db, [cohort.id]))[cohort.id] + 1, cohort.capacity
    )
    await restore(
        db,
        p.id,
        enrollment,
        student.full_name,
        cohort,
        {"over_capacity": [None, over]} if over else None,
    )
    return {**await _row_out(db, p, enrollment, student, cohort), "over_capacity": over}


@router.get("/cohorts/{cohort_id}/enrollments/removed")
async def list_removed(cohort_id: uuid.UUID, p: View, db: DB) -> list[dict[str, Any]]:
    """The cohort's removed enrollments, last removed first: who, when, by whom and why. The sum
    of confirmed payments is for who sees payments."""
    cohort = await _load(db, p, cohort_id)
    remover = aliased(AppUser)
    rows = (
        await db.execute(
            select(Enrollment, Student, remover.full_name)
            .join(Student, Student.id == Enrollment.student_id)
            .outerjoin(remover, remover.id == Enrollment.removed_by)
            .where(Enrollment.cohort_id == cohort.id, Enrollment.removed_at.is_not(None))
            .order_by(Enrollment.removed_at.desc(), Enrollment.id)
        )
    ).all()
    money = can_view_payments(p)
    paid: dict[uuid.UUID, Decimal] = {}
    if money and rows:
        paid = {
            i: total
            for i, total in (
                await db.execute(
                    select(Payment.enrollment_id, func.sum(Payment.amount))
                    .where(
                        Payment.enrollment_id.in_([e.id for e, _, _ in rows]),
                        Payment.status == PAYMENT_CONFIRMED,
                    )
                    .group_by(Payment.enrollment_id)
                )
            ).all()
        }
    return [
        {
            "id": e.id,
            "version": e.version,
            "student_id": s.id,
            "student_name": s.full_name,
            "phone": s.phone,
            "status": e.status,
            "removed_at": e.removed_at,
            "removed_by_name": who,
            "reason": e.remove_reason,
            "reason_label": reason_label(e.remove_reason),
            "note": e.remove_note,
            **({"paid": paid.get(e.id, ZERO)} if money else {}),
        }
        for e, s, who in rows
    ]


async def _delete_enrollment(
    db: AsyncSession,
    p: Principal,
    enrollment: Enrollment,
    student: Student,
    cohort: Cohort,
    extra: dict[str, Any],
) -> None:
    """A hard delete, only for an instructor's own mistaken add that holds nothing."""
    await db.delete(enrollment)
    await db.flush()
    await record(
        db,
        p.id,
        "enrollment.delete",
        "enrollment",
        enrollment.id,
        {"cohort": [cohort.code, None], "student": [student.full_name, None], **extra},
        branch_id=cohort.branch_id,
    )


async def _remove_own(
    db: AsyncSession,
    p: Principal,
    enrollment: Enrollment,
    student: Student,
    cohort: Cohort,
    why: dict[str, Any],
) -> None:
    """An instructor takes back an enrollment they added by mistake: own cohort, own row, still
    active (a status is the manager's decision, #24), no payments, marks, grades or job. The
    student goes too when this instructor created them and nothing else holds them (no other
    enrollment, no lead, no employment)."""
    if enrollment.created_by != p.id:
        raise DomainError(ENROLLMENT_NOT_YOURS)
    if enrollment.status != ENROLLED or await _with_records(db, [enrollment.id]):
        raise DomainError(ENROLLMENT_HAS_RECORDS)
    await _delete_enrollment(db, p, enrollment, student, cohort, why)
    if student.created_by != p.id or student.source_lead_id is not None:
        return
    held = await db.scalar(
        select(
            exists().where(Enrollment.student_id == student.id)
            | exists().where(Lead.converted_student_id == student.id)
            | exists().where(Employment.student_id == student.id)
        )
    )
    if held:
        return
    snapshot = {"full_name": student.full_name, "phone": student.phone}
    await db.delete(student)
    await db.flush()
    await record(
        db,
        p.id,
        "student.delete",
        "student",
        student.id,
        diff_of(snapshot, {}),
        branch_id=student.branch_id,
    )

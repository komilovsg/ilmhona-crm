"""Attendance, grades and the «Сегодня» screen of the instructor (stage 1b).

Rights: section `attendance` (view to read, change to write) covers attendance and grades. The
instructor role writes here for its own cohorts only (404 for the rest) and nowhere else (#24).
Branch scope for everybody else. Every number comes from `app.metrics`.

Attendance is written cell by cell (lesson × enrollment), so two people marking one lesson never
overwrite each other's other cells; the same cell is last write wins and the audit sentence names
the previous value. «Все присутствуют» fills only the cells nobody has marked yet.
"""

import uuid
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any, Self

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record
from app.auth.deps import Principal, require, require_csrf_header
from app.cohorts import status as st
from app.core import clock
from app.core.db import DB
from app.core.errors import NOT_FOUND, VALIDATION_FAILED, DomainError
from app.core.versioning import Version, check_version, lock
from app.education.errors import (
    COHORT_CLOSED,
    ENROLLED_AFTER_LESSON,
    LESSON_CANCELLED,
    LESSON_NOT_HELD,
)
from app.education.scope import check_cohort_visible, cohort_filters
from app.export import MAX_ROWS, Col, Sheet, check_cap, workbook_response, xlsx_response
from app.metrics import (
    enrollment_attendance,
    enrollment_results,
    next_lesson,
    today_lessons,
    unfilled_lessons,
)
from app.metrics import grading as g
from app.metrics.attendance import EXPELLED, enrolled_by
from app.models import (
    AppUser,
    Attendance,
    Cohort,
    Course,
    Enrollment,
    Grade,
    GradeScore,
    Lesson,
    Room,
    Student,
)

router = APIRouter(
    prefix="/api/v1", tags=["attendance"], dependencies=[Depends(require_csrf_header)]
)

View = Annotated[Principal, require("attendance", "view")]
Change = Annotated[Principal, require("attendance", "change")]

Reason = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
CategoryKey = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,39}$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Mark(Strict):
    present: bool
    excused: bool = False  # «уважительная»: an absence the percentage leaves out
    reason: Reason | None = None  # only an absence has one

    @model_validator(mode="after")
    def _excused_is_absence(self) -> Self:
        if self.excused and self.present:
            raise ValueError("excused mark cannot be present")
        return self


class GradeIn(Strict):
    """Scores by category key; only the keys sent change (`null` clears one). The range
    (0..weight) depends on the cohort's scheme and is checked by the endpoint."""

    scores: dict[CategoryKey, int | None] = Field(default_factory=dict, max_length=g.MAX_CATEGORIES)


def _hm(dt: datetime) -> str:
    return dt.astimezone(st.TZ).strftime("%H:%M")


def _now() -> datetime:
    return clock.now()


async def _cohort(db: AsyncSession, p: Principal, cohort_id: uuid.UUID) -> Cohort:
    cohort = (await db.execute(select(Cohort).where(Cohort.id == cohort_id))).scalar_one_or_none()
    if cohort is None:
        raise DomainError(NOT_FOUND)
    check_cohort_visible(p, cohort)
    return cohort


async def _lesson(
    db: AsyncSession, p: Principal, lesson_id: uuid.UUID
) -> tuple[Lesson, Cohort, str]:
    row = (
        await db.execute(
            select(Lesson, Cohort, Room.name)
            .join(Cohort, Cohort.id == Lesson.cohort_id)
            .join(Room, Room.id == Lesson.room_id)
            .where(Lesson.id == lesson_id)
        )
    ).first()
    if row is None:
        raise DomainError(NOT_FOUND)
    check_cohort_visible(p, row[1])
    return row[0], row[1], row[2]


def _writable(lesson: Lesson, cohort: Cohort) -> None:
    if lesson.cancelled:
        raise DomainError(LESSON_CANCELLED)
    if cohort.status == st.CANCELLED:
        raise DomainError(COHORT_CLOSED)
    # today's lesson takes marks from the morning on, a later one none: a mark pins a lesson
    # through every schedule rebuild
    if lesson.lesson_date > st.today():
        raise DomainError(LESSON_NOT_HELD)


async def _eligible(db: AsyncSession, lesson: Lesson) -> list[tuple[Enrollment, Student]]:
    """The students of a lesson: enrolled (not expelled) by its date."""
    rows = await db.execute(
        select(Enrollment, Student)
        .join(Student, Student.id == Enrollment.student_id)
        .where(
            Enrollment.cohort_id == lesson.cohort_id,
            Enrollment.status != EXPELLED,
            Enrollment.live(),
            enrolled_by(lesson.lesson_date),
        )
        .order_by(Student.full_name, Enrollment.id)
    )
    return [(e, s) for e, s in rows.all()]


async def _lesson_payload(
    db: AsyncSession, lesson: Lesson, cohort: Cohort, room: str
) -> dict[str, Any]:
    course = (
        await db.execute(select(Course.name).where(Course.id == cohort.course_id))
    ).scalar_one()
    marks = {
        a.enrollment_id: (a, name)
        for a, name in (
            await db.execute(
                select(Attendance, AppUser.full_name)
                .outerjoin(AppUser, AppUser.id == Attendance.marked_by)
                .where(Attendance.lesson_id == lesson.id)
            )
        ).all()
    }
    students = []
    for enrollment, student in await _eligible(db, lesson):
        mark = marks.get(enrollment.id)
        students.append(
            {
                "enrollment_id": enrollment.id,
                "student_id": student.id,
                "student_name": student.full_name,
                "status": enrollment.status,
                "present": mark[0].present if mark else None,
                "excused": mark[0].excused if mark else False,
                "reason": mark[0].reason if mark else None,
                "marked_at": mark[0].marked_at if mark else None,
                "marked_by": mark[1] if mark else None,
            }
        )
    ordered = (
        (
            await db.execute(
                select(Lesson.id)
                .where(Lesson.cohort_id == cohort.id, ~Lesson.cancelled)
                .order_by(Lesson.starts_at)
            )
        )
        .scalars()
        .all()
    )
    at = ordered.index(lesson.id) if lesson.id in ordered else None
    # enrolled after this lesson: not markable, listed so the screen can offer to move the day
    late = (
        await db.execute(
            select(Enrollment, Student)
            .join(Student, Student.id == Enrollment.student_id)
            .where(
                Enrollment.cohort_id == lesson.cohort_id,
                Enrollment.status != EXPELLED,
                Enrollment.live(),
                ~enrolled_by(lesson.lesson_date),
            )
            .order_by(Student.full_name, Enrollment.id)
        )
    ).all()
    return {
        "lesson": {
            "id": lesson.id,
            "cohort_id": cohort.id,
            "cohort_code": cohort.code,
            "cohort_start": cohort.start_date,
            "course_name": course,
            "room_name": room,
            "date": lesson.lesson_date,
            "start": _hm(lesson.starts_at),
            "end": _hm(lesson.ends_at),
            "cancelled": lesson.cancelled,
            "held": not lesson.cancelled and lesson.starts_at <= _now(),
            "number": at + 1 if at is not None else None,
            "of": len(ordered),
        },
        "prev_id": ordered[at - 1] if at else None,
        "next_id": ordered[at + 1] if at is not None and at + 1 < len(ordered) else None,
        "students": students,
        "late": [
            {
                "enrollment_id": e.id,
                "version": e.version,
                "student_name": s.full_name,
                "enrolled_on": e.enrolled_at.astimezone(st.TZ).date(),
            }
            for e, s in late
        ],
        "marked": sum(1 for s in students if s["present"] is not None),
        "total": len(students),
    }


# ---- one lesson --------------------------------------------------------------------------


@router.get("/lessons/{lesson_id}/attendance")
async def lesson_attendance(lesson_id: uuid.UUID, p: View, db: DB) -> dict[str, Any]:
    lesson, cohort, room = await _lesson(db, p, lesson_id)
    return await _lesson_payload(db, lesson, cohort, room)


@router.put("/lessons/{lesson_id}/attendance/{enrollment_id}")
async def mark_cell(
    lesson_id: uuid.UUID, enrollment_id: uuid.UUID, body: Mark, p: Change, db: DB
) -> dict[str, Any]:
    """One cell. Never reads or writes another cell of the lesson."""
    lesson, cohort, _ = await _lesson(db, p, lesson_id)
    _writable(lesson, cohort)
    row = (
        await db.execute(
            select(Enrollment, Student.full_name, enrolled_by(lesson.lesson_date))
            .join(Student, Student.id == Enrollment.student_id)
            .where(
                Enrollment.id == enrollment_id,
                Enrollment.cohort_id == lesson.cohort_id,
                Enrollment.status != EXPELLED,  # not on the lesson screen: not markable either
                Enrollment.live(),
            )
        )
    ).first()
    if row is None:
        raise DomainError(NOT_FOUND)
    if not row[2]:
        day = row[0].enrolled_at.astimezone(st.TZ)
        raise DomainError(ENROLLED_AFTER_LESSON, enrolled=day.strftime("%d.%m"))
    reason = None if body.present else (body.reason or None)
    values = {
        "lesson_id": lesson.id,
        "enrollment_id": enrollment_id,
        "present": body.present,
        "excused": body.excused,
        "reason": reason,
        "marked_by": p.id,
    }
    inserted = (
        await db.execute(
            pg_insert(Attendance)
            .values(**values)
            .on_conflict_do_nothing()
            .returning(Attendance.lesson_id)
        )
    ).first()
    before: tuple[bool | None, str | None, bool] = (None, None, False)
    if inserted is None:
        # the cell exists: lock it, so the audit entry names the value it really replaced
        old = (
            await db.execute(
                select(Attendance)
                .where(Attendance.lesson_id == lesson.id, Attendance.enrollment_id == enrollment_id)
                .with_for_update()
            )
        ).scalar_one()
        before = (old.present, old.reason, old.excused)
        old.present, old.reason, old.excused, old.marked_by = (
            body.present,
            reason,
            body.excused,
            p.id,
        )
        old.marked_at = _now()
        await db.flush()
    if before != (body.present, reason, body.excused):
        await record(
            db,
            p.id,
            "attendance.mark",
            "lesson",
            lesson.id,
            {
                "student": [None, row[1]],
                "present": [before[0], body.present],
                "reason": [before[1], reason],
                "excused": [before[2], body.excused],
            },
            branch_id=cohort.branch_id,
        )
    return {
        "lesson_id": lesson.id,
        "enrollment_id": enrollment_id,
        "present": body.present,
        "excused": body.excused,
        "reason": reason,
    }


@router.post("/lessons/{lesson_id}/attendance/all-present")
async def mark_all_present(lesson_id: uuid.UUID, p: Change, db: DB) -> dict[str, Any]:
    """«Все присутствуют»: marks present everyone nobody has marked yet (marks already made,
    absences included, stay as they are)."""
    lesson, cohort, room = await _lesson(db, p, lesson_id)
    _writable(lesson, cohort)
    filled = 0
    for enrollment, _ in await _eligible(db, lesson):
        done = (
            await db.execute(
                pg_insert(Attendance)
                .values(
                    lesson_id=lesson.id,
                    enrollment_id=enrollment.id,
                    present=True,
                    marked_by=p.id,
                )
                .on_conflict_do_nothing()
                .returning(Attendance.lesson_id)
            )
        ).first()
        filled += done is not None
    if filled:
        await record(
            db,
            p.id,
            "attendance.mark_all",
            "lesson",
            lesson.id,
            {"marked": [0, filled]},
            branch_id=cohort.branch_id,
        )
    return await _lesson_payload(db, lesson, cohort, room)


# ---- one cohort: grid and grades ---------------------------------------------------------


@router.get("/cohorts/{cohort_id}/attendance")
async def cohort_grid(cohort_id: uuid.UUID, p: View, db: DB) -> dict[str, Any]:
    """Students × lessons, with each student's held / present / unmarked / percent."""
    cohort = await _cohort(db, p, cohort_id)
    return await grid_of(db, cohort)


async def grid_of(db: AsyncSession, cohort: Cohort) -> dict[str, Any]:
    now = _now()
    lessons = (
        (
            await db.execute(
                select(Lesson).where(Lesson.cohort_id == cohort.id).order_by(Lesson.starts_at)
            )
        )
        .scalars()
        .all()
    )
    rows = (
        await db.execute(
            select(Enrollment, Student)
            .join(Student, Student.id == Enrollment.student_id)
            .where(
                Enrollment.cohort_id == cohort.id,
                Enrollment.status != EXPELLED,
                Enrollment.live(),
            )
            .order_by(Student.full_name, Enrollment.id)
        )
    ).all()
    cells: dict[uuid.UUID, dict[str, dict[str, Any]]] = defaultdict(dict)
    for a in (
        await db.execute(
            select(Attendance).where(Attendance.lesson_id.in_([le.id for le in lessons]))
        )
    ).scalars():
        cells[a.enrollment_id][str(a.lesson_id)] = {
            "present": a.present,
            "excused": a.excused,
            "reason": a.reason,
        }
    stats = await enrollment_attendance(db, cohort.id, now=now)
    return {
        "cohort_id": cohort.id,
        "cohort_code": cohort.code,
        "start_date": cohort.start_date,
        "lessons": [
            {
                "id": le.id,
                "date": le.lesson_date,
                "start": _hm(le.starts_at),
                "end": _hm(le.ends_at),
                "cancelled": le.cancelled,
                "held": not le.cancelled and le.starts_at <= now,
                # the server stays the authority (`_writable`); this only offers the click
                "writable": not le.cancelled
                and cohort.status != st.CANCELLED
                and le.lesson_date <= st.today(),
            }
            for le in lessons
        ],
        "students": [
            {
                "n": n,
                "enrollment_id": e.id,
                "student_id": s.id,
                "student_name": s.full_name,
                "status": e.status,
                "version": e.version,
                "enrolled_at": e.enrolled_at,
                "enrolled_on": e.enrolled_at.astimezone(st.TZ).date(),
                "marks": cells.get(e.id, {}),
                **stats[e.id],
            }
            for n, (e, s) in enumerate(rows, 1)
        ],
    }


@router.get("/cohorts/{cohort_id}/attendance/export")
async def export_grid(cohort_id: uuid.UUID, p: View, db: DB) -> Response:
    """The табель: one row per student, one column per lesson («П» present, «У» excused,
    «Н» absent with the reason, empty = not marked), then the same held / present / unmarked /
    percent as the screen."""
    cohort = await _cohort(db, p, cohort_id)
    grid = await grid_of(db, cohort)
    check_cap(grid["students"])

    def cell(lesson_id: uuid.UUID) -> Callable[[dict[str, Any]], str]:
        def value(s: dict[str, Any]) -> str:
            mark = s["marks"].get(str(lesson_id))
            if mark is None:
                return ""
            if mark["present"]:
                return "П"
            if mark["excused"]:
                return f"У ({mark['reason']})" if mark["reason"] else "У"
            return f"Н ({mark['reason']})" if mark["reason"] else "Н"

        return value

    columns: list[Col[dict[str, Any]]] = [
        Col("№", lambda s: s["n"], "int"),
        Col("Студент", lambda s: s["student_name"]),
        Col("Статус", lambda s: s["status"]),
        Col("Проведено уроков", lambda s: s["held"], "int"),
        Col("Присутствовал", lambda s: s["present"], "int"),
        Col("Уважительных", lambda s: s["excused"], "int"),
        Col("Не отмечено", lambda s: s["unmarked"], "int"),
        Col("Посещаемость", lambda s: s["percent"], "percent"),
    ]
    columns += [
        Col(
            f"{le['date']:%d.%m}{' (отм.)' if le['cancelled'] else ''}",
            cell(le["id"]),
        )
        for le in grid["lessons"]
    ]
    return await xlsx_response(
        db,
        p,
        entity="lesson",
        slug=f"tabel_{cohort.code}",
        title="Табель",
        columns=columns,
        rows=grid["students"],
        filters={"cohort": cohort.code},
    )


def _grade_out(enrollment_id: uuid.UUID, result: dict[str, Any]) -> dict[str, Any]:
    return {
        "enrollment_id": enrollment_id,
        "version": result["grade_version"],
        "scores": result["scores"],
        "points": result["points"],
        "attendance_score": result["attendance_score"],
        "total": result["total"],
        "projected": result["projected"],
        "passed": result["passed"],
    }


async def _grade_rows(
    db: AsyncSession, cohort: Cohort, limit: int | None = None
) -> list[dict[str, Any]]:
    """The «Оценки» rows of a cohort: the one query behind the screen and its Excel file."""
    stmt = (
        select(Enrollment, Student.full_name)
        .join(Student, Student.id == Enrollment.student_id)
        .where(
            Enrollment.cohort_id == cohort.id,
            Enrollment.status != EXPELLED,
            Enrollment.live(),
        )
        .order_by(Student.full_name, Enrollment.id)
    )
    if limit is not None:
        stmt = stmt.limit(limit)
    rows = (await db.execute(stmt)).all()
    results = await enrollment_results(db, cohort.id)
    return [
        {
            **_grade_out(e.id, results[e.id]),
            "student_id": e.student_id,
            "student_name": name,
            "status": e.status,
            "held": results[e.id]["held"],
            "present": results[e.id]["present"],
            "unmarked": results[e.id]["unmarked"],
            "percent": results[e.id]["percent"],
        }
        for e, name in rows
    ]


def _scheme_out(scheme: g.Scheme) -> dict[str, Any]:
    return {
        "source": scheme.source,
        "pass_score": scheme.pass_score,
        "categories": [
            {"key": c.key, "name": c.name, "weight": c.weight, "kind": c.kind}
            for c in scheme.categories
        ],
    }


@router.get("/cohorts/{cohort_id}/grades")
async def cohort_grades(cohort_id: uuid.UUID, p: View, db: DB) -> dict[str, Any]:
    """The cohort's effective scheme (the columns) and one row per student."""
    cohort = await _cohort(db, p, cohort_id)
    return {
        "scheme": _scheme_out(await g.scheme_of(db, cohort.id)),
        "rows": await _grade_rows(db, cohort),
    }


def grade_columns(scheme: g.Scheme) -> list[Col[dict[str, Any]]]:
    """Student, status, one column per category of the scheme (points), total, projected, pass,
    then the attendance numbers."""

    def points(key: str) -> Callable[[dict[str, Any]], Any]:
        return lambda r: r["points"][key]

    def entered(key: str) -> Callable[[dict[str, Any]], Any]:
        return lambda r: r["scores"].get(key)

    columns: list[Col[dict[str, Any]]] = [
        Col("Студент", lambda r: r["student_name"]),
        Col("Статус", lambda r: r["status"]),
    ]
    for c in scheme.categories:
        if c.kind == g.ATTENDANCE:
            columns.append(Col(f"{c.name} (авто, из {c.weight})", points(c.key), "int"))
        else:
            columns.append(Col(f"{c.name} (из {c.weight})", entered(c.key), "int"))
    return [
        *columns,
        Col("Итого", lambda r: r["total"], "int"),
        Col("Прогноз", lambda r: r["projected"], "int"),
        Col(f"Зачёт (от {scheme.pass_score})", lambda r: r["passed"], "bool"),
        Col("Проведено уроков", lambda r: r["held"], "int"),
        Col("Присутствовал", lambda r: r["present"], "int"),
        Col("Не отмечено", lambda r: r["unmarked"], "int"),
        Col("Посещаемость", lambda r: r["percent"], "percent"),
    ]


@router.get("/cohorts/{cohort_id}/grades/export")
async def export_grades(cohort_id: uuid.UUID, p: View, db: DB) -> Response:
    cohort = await _cohort(db, p, cohort_id)
    rows = await _grade_rows(db, cohort, MAX_ROWS + 1)
    check_cap(rows)
    return await xlsx_response(
        db,
        p,
        entity="grade",
        slug=f"otsenki_{cohort.code}",
        title="Оценки",
        columns=grade_columns(await g.scheme_of(db, cohort.id)),
        rows=rows,
        filters={"cohort": cohort.code},
    )


def _check_scores(scheme: g.Scheme, scores: dict[str, int | None]) -> None:
    """Every key a manual category of the scheme, every value 0..its weight: 422 naming the
    field and the limit (the web shows «Не больше 40»)."""
    manual = {c.key: c for c in scheme.manual}
    errs: list[dict[str, Any]] = []
    for key, value in scores.items():
        loc = ["body", "scores", key]
        if key not in manual:
            errs.append({"loc": loc, "code": "unknown_category"})
        elif value is not None and value < 0:
            errs.append({"loc": loc, "code": "greater_than_equal", "ctx": {"ge": 0}})
        elif value is not None and value > manual[key].weight:
            errs.append({"loc": loc, "code": "less_than_equal", "ctx": {"le": manual[key].weight}})
    if errs:
        raise DomainError(VALIDATION_FAILED, errors=errs)


@router.patch("/enrollments/{enrollment_id}/grade")
async def set_grade(
    enrollment_id: uuid.UUID, body: GradeIn, version: Version, p: Change, db: DB
) -> dict[str, Any]:
    row = (
        await db.execute(
            select(Enrollment, Cohort)
            .join(Cohort, Cohort.id == Enrollment.cohort_id)
            .where(Enrollment.id == enrollment_id, Enrollment.live())
        )
    ).first()
    if row is None:
        raise DomainError(NOT_FOUND)
    enrollment, cohort = row
    check_cohort_visible(p, cohort)
    if cohort.status == st.CANCELLED:
        raise DomainError(COHORT_CLOSED)
    scheme = await g.scheme_of(db, cohort.id)
    _check_scores(scheme, body.scores)
    # a student has a grade row from the first save on; until then it reads as version 1
    await db.execute(pg_insert(Grade).values(enrollment_id=enrollment.id).on_conflict_do_nothing())
    grade = (
        await db.execute(select(Grade).where(Grade.enrollment_id == enrollment.id))
    ).scalar_one()

    async def current() -> dict[str, Any]:
        result = (await enrollment_results(db, cohort.id, enrollment_ids=[enrollment.id]))[
            enrollment.id
        ]
        return _grade_out(enrollment.id, result)

    await lock(db, grade)
    before: dict[str, int | None] = {
        k: v
        for k, v in (
            await db.execute(
                select(GradeScore.category_key, GradeScore.points).where(
                    GradeScore.enrollment_id == enrollment.id
                )
            )
        ).all()
    }
    # a double submit (a lost response) is not a conflict: everything sent is already there
    applied = bool(body.scores) and all(before.get(k) == v for k, v in body.scores.items())
    if not applied:
        await check_version(db, grade, version, "grade", current)
    names = {c.key: c.name for c in scheme.manual}
    diff = {names[k]: [before.get(k), v] for k, v in body.scores.items() if before.get(k) != v}
    if diff:  # nothing changed: no new version, so nobody else's save goes stale for nothing
        for key, value in body.scores.items():
            if before.get(key) == value:
                continue
            if value is None:
                await db.execute(
                    delete(GradeScore).where(
                        GradeScore.enrollment_id == enrollment.id, GradeScore.category_key == key
                    )
                )
            else:
                stmt = pg_insert(GradeScore).values(
                    enrollment_id=enrollment.id, category_key=key, points=value
                )
                await db.execute(
                    stmt.on_conflict_do_update(
                        index_elements=["enrollment_id", "category_key"],
                        set_={"points": stmt.excluded.points},
                    )
                )
        grade.updated_at = _now()
        await db.flush()
        await record(
            db, p.id, "grade.update", "enrollment", enrollment.id, diff, branch_id=cohort.branch_id
        )
        await st.reevaluate(db, enrollment, cohort, p.id)
    return await current()


# ---- «Сегодня» and «Не заполнено» --------------------------------------------------------


def _lesson_item(
    row: tuple[Lesson, Cohort, str, str, int, int], names: dict[Any, str]
) -> dict[str, Any]:
    lesson, cohort, course, room, total, marked = row
    return {
        "lesson_id": lesson.id,
        "cohort_id": cohort.id,
        "cohort_code": cohort.code,
        "course_name": course,
        "room_name": room,
        "date": lesson.lesson_date,
        "start": _hm(lesson.starts_at),
        "end": _hm(lesson.ends_at),
        "marked": marked,
        "total": total,
        "instructor_id": cohort.instructor_id,
        "instructor_name": names.get(cohort.instructor_id),
    }


async def _today_rows(
    db: AsyncSession, p: Principal
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(today's lessons, unfilled lessons) in the user's scope: the one query behind the screen
    and its Excel file."""
    where = cohort_filters(p)
    today = await today_lessons(db, where, st.today())
    unfilled = await unfilled_lessons(db, where)
    ids = {r[1].instructor_id for r in [*today, *unfilled] if r[1].instructor_id}
    names = (
        {
            i: n
            for i, n in (
                await db.execute(select(AppUser.id, AppUser.full_name).where(AppUser.id.in_(ids)))
            ).all()
        }
        if ids
        else {}
    )
    return [_lesson_item(r, names) for r in today], [_lesson_item(r, names) for r in unfilled]


@router.get("/me/today")
async def my_today(p: View, db: DB) -> dict[str, Any]:
    """The lessons of today in the user's scope (an instructor: their own cohorts) with
    marked / total, and the «не заполнено» list (#21): held lessons of the last 30 days with
    somebody still unmarked, also grouped by instructor for the manager."""
    today, items = await _today_rows(db, p)
    nxt = await next_lesson(db, cohort_filters(p), st.today())
    groups: dict[Any, dict[str, Any]] = {}
    for item in items:
        g = groups.setdefault(
            item["instructor_id"],
            {
                "instructor_id": item["instructor_id"],
                "instructor_name": item["instructor_name"],
                "lessons": [],
            },
        )
        g["lessons"].append(item)
    return {
        "date": st.today(),
        "today": today,
        "next_lesson": _lesson_item(nxt, {}) if nxt else None,
        "unfilled": items,
        "unfilled_by_instructor": list(groups.values()),
    }


LESSON_COLUMNS: list[Col[dict[str, Any]]] = [
    Col("Дата", lambda r: r["date"], "date"),
    Col("Начало", lambda r: r["start"]),
    Col("Конец", lambda r: r["end"]),
    Col("Поток", lambda r: r["cohort_code"]),
    Col("Курс", lambda r: r["course_name"]),
    Col("Аудитория", lambda r: r["room_name"]),
    Col("Инструктор", lambda r: r["instructor_name"]),
    Col("Отмечено", lambda r: r["marked"], "int"),
    Col("Студентов", lambda r: r["total"], "int"),
]


@router.get("/me/today/export")
async def export_today(p: View, db: DB) -> Response:
    """«Сегодня» and «Не заполнено» as two sheets, the same lessons as the screen."""
    today, unfilled = await _today_rows(db, p)
    return await workbook_response(
        db,
        p,
        entity="today",
        slug="segodnya",
        sheets=[
            Sheet("Сегодня", LESSON_COLUMNS, today),
            Sheet("Не заполнено", LESSON_COLUMNS, unfilled),
        ],
        filters={},
    )

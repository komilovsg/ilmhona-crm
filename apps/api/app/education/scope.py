"""Who sees which education rows, and who may write.

- Branch scope: a branch-bound user sees their branch only (404 for the rest).
- Role instructor: sees only cohorts where they are the instructor (others 404, also their
  lessons and enrollments) and can never write (#24), whatever the rights matrix says. One
  exception (owner decision 2026-11-13): in their own cohort an instructor adds new students and
  removes the ones they added that have no payments, marks or grades (`enroller`).
"""

import uuid
from typing import Annotated

from fastapi import Depends
from sqlalchemy import ColumnElement, exists, select

from app.auth.deps import CurrentUser, Principal
from app.core.errors import FORBIDDEN, NOT_FOUND, VALIDATION_FAILED, DomainError
from app.models import Cohort, Enrollment, Student
from app.permissions import allows
from app.users.errors import BRANCH_FORBIDDEN

INSTRUCTOR_CODE = "instructor"


def is_instructor(p: Principal) -> bool:
    return p.role.code == INSTRUCTOR_CODE


def own_only(p: Principal, section: str) -> bool:
    """Reads limited to the user's own rows: the instructor role always; a user who teaches but
    has no `view` on `section` (their own card, schedule and payouts only)."""
    return is_instructor(p) or not allows(p.level(section), "view")


def view_or_own(section: str) -> object:
    """`view` on `section`, or a user who teaches (then `own_only` narrows the rows)."""

    async def dependency(p: CurrentUser) -> Principal:
        if not (allows(p.level(section), "view") or p.user.teaches):
            raise DomainError(FORBIDDEN, section=section, level="view")
        return p

    return Depends(dependency)


def require_any(*sections: str) -> object:
    """Read access to reference data (rooms, courses): view on any of `sections`."""

    async def dependency(p: CurrentUser) -> Principal:
        if not any(allows(p.level(s), "view") for s in sections):
            raise DomainError(FORBIDDEN, section=sections[0], level="view")
        return p

    return Depends(dependency)


def writer(section: str) -> object:
    """`change` on `section`, and not an instructor (#24)."""

    async def dependency(p: CurrentUser) -> Principal:
        if not allows(p.level(section), "change") or is_instructor(p):
            raise DomainError(FORBIDDEN, section=section, level="change")
        return p

    return Depends(dependency)


def enroller() -> object:
    """Adding to / removing from a cohort: `cohorts` change for everybody but the instructor;
    an instructor needs `cohorts` view only, the endpoint then narrows what they may do (own
    cohort, new students only, own rows only)."""

    async def dependency(p: CurrentUser) -> Principal:
        level = "view" if is_instructor(p) else "change"
        if not allows(p.level("cohorts"), level):
            raise DomainError(FORBIDDEN, section="cohorts", level="change")
        return p

    return Depends(dependency)


async def _room_reader(p: CurrentUser) -> Principal:
    """Rooms and courses: `rooms` view, or a non-instructor who edits cohorts (the cohort form
    needs both lists). An instructor without `rooms` view gets 403, matching the UI."""
    if allows(p.level("rooms"), "view") or (
        allows(p.level("cohorts"), "change") and not is_instructor(p)
    ):
        return p
    raise DomainError(FORBIDDEN, section="rooms", level="view")


RoomReader = Annotated[Principal, Depends(_room_reader)]


def cohort_filters(p: Principal) -> list[ColumnElement[bool]]:
    """Where-clauses that keep only the cohorts this user may see."""
    where: list[ColumnElement[bool]] = []
    if p.branch_id is not None:
        where.append(Cohort.branch_id == p.branch_id)
    if is_instructor(p):
        where.append(Cohort.instructor_id == p.id)
    return where


def student_filters(p: Principal) -> list[ColumnElement[bool]]:
    where: list[ColumnElement[bool]] = []
    if p.branch_id is not None:
        where.append(Student.branch_id == p.branch_id)
    if is_instructor(p):
        where.append(
            exists().where(
                Enrollment.student_id == Student.id,
                Enrollment.cohort_id.in_(select(Cohort.id).where(Cohort.instructor_id == p.id)),
                Enrollment.live(),
            )
        )
    return where


def check_cohort_visible(p: Principal, cohort: Cohort) -> None:
    """404 for a cohort of another branch or (instructor) someone else's."""
    p.check_scope(cohort.branch_id)
    if is_instructor(p) and cohort.instructor_id != p.id:
        raise DomainError(NOT_FOUND)


def branch_for_write(p: Principal, branch_id: uuid.UUID | None) -> uuid.UUID:
    """The branch a new row goes to: a branch-bound user's own (another one is 403); an
    unbound user must name one."""
    if p.branch_id is not None:
        if branch_id not in (None, p.branch_id):
            raise DomainError(BRANCH_FORBIDDEN)
        return p.branch_id
    if branch_id is None:
        raise DomainError(VALIDATION_FAILED)
    return branch_id

"""Follow-up log of debtors: who called, what came of it, the promised date.

Not a new debt definition: debt stays `app.metrics.money`; this only says what the manager did
about it. A promise is «просрочен» when its date has passed and the enrollment still owes.
"""

import uuid
from datetime import date
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AppUser, DebtFollowup

PROMISED = "обещал оплатить"
NO_ANSWER = "не ответил"
RESULTS = ("дозвонился", NO_ANSWER, PROMISED, "отказался", "другое")
Result = Literal["дозвонился", "не ответил", "обещал оплатить", "отказался", "другое"]

# the «Статус работы» filter of the debtors tab
WORK_STATES = ("all", "none", "promised", "unreachable", "overdue")


class FollowupIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result: Result
    promised_date: Annotated[date, Field(ge=date(2020, 1, 1), le=date(2035, 12, 31))] | None = None
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None

    @model_validator(mode="after")
    def _date_only_for_a_promise(self) -> Self:
        if (self.result == PROMISED) != (self.promised_date is not None):
            raise ValueError("promised_date goes with «обещал оплатить» and only with it")
        return self


def followup_out(f: DebtFollowup, user_name: str | None) -> dict[str, Any]:
    return {
        "id": f.id,
        "enrollment_id": f.enrollment_id,
        "at": f.at,
        "user_id": f.user_id,
        "user_name": user_name,
        "result": f.result,
        "promised_date": f.promised_date,
        "note": f.note,
    }


async def latest_followups(
    db: AsyncSession, enrollment_ids: list[uuid.UUID]
) -> dict[uuid.UUID, dict[str, Any]]:
    """The newest follow-up of each enrollment (those without one are absent)."""
    if not enrollment_ids:
        return {}
    rows = (
        await db.execute(
            select(DebtFollowup, AppUser.full_name)
            .join(AppUser, AppUser.id == DebtFollowup.user_id)
            .where(DebtFollowup.enrollment_id.in_(enrollment_ids))
            .ext(distinct_on(DebtFollowup.enrollment_id))
            .order_by(DebtFollowup.enrollment_id, DebtFollowup.at.desc(), DebtFollowup.id.desc())
        )
    ).all()
    return {f.enrollment_id: followup_out(f, name) for f, name in rows}


def work_state(followup: dict[str, Any] | None, on: date) -> str:
    """none (never contacted) / promised / unreachable / overdue (promise date passed) / other."""
    if followup is None:
        return "none"
    if followup["result"] == PROMISED:
        return "overdue" if followup["promised_date"] < on else "promised"
    if followup["result"] == NO_ANSWER:
        return "unreachable"
    return "other"

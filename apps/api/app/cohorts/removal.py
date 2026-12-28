"""Why a student is taken out of a cohort. The code is stored on the enrollment; the label is
what the screens and the audit log show."""

import uuid
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record
from app.cohorts.status import CANCELLED, DONE
from app.core.errors import DomainError
from app.education.errors import RESTORE_COHORT_CLOSED
from app.models import Cohort, Enrollment

REMOVE_REASONS = {
    "duplicate": "Дубликат",
    "stopped": "Больше не ходит",
    "mistake": "Добавлен по ошибке",
    "moved": "Перевёлся в другой поток",
    "other": "Другое",
}
RemoveReason = Literal["duplicate", "stopped", "mistake", "moved", "other"]
ALREADY_REMOVED = "already_removed"  # a bulk removal's skip code


def reason_label(code: str | None) -> str | None:
    """The label of a stored code (an unknown code is shown as it is)."""
    return REMOVE_REASONS.get(code, code) if code else None


async def restore(
    db: AsyncSession,
    actor_id: uuid.UUID,
    enrollment: Enrollment,
    student_name: str,
    cohort: Cohort,
    extra: dict[str, Any] | None = None,
) -> None:
    """Puts a locked, removed enrollment back as it was and logs it. A finished or cancelled
    cohort takes nobody back."""
    if cohort.status in (CANCELLED, DONE):
        raise DomainError(RESTORE_COHORT_CLOSED)
    reason = reason_label(enrollment.remove_reason)
    enrollment.removed_at = enrollment.removed_by = None
    enrollment.remove_reason = enrollment.remove_note = None
    await db.flush()
    await record(
        db,
        actor_id,
        "enrollment.restore",
        "enrollment",
        enrollment.id,
        {
            "cohort": [None, cohort.code],
            "student": [None, student_name],
            "reason": [reason, None],
            **(extra or {}),
        },
        branch_id=cohort.branch_id,
    )

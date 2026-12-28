"""ORM models. The schema itself is written by hand in migrations/versions; the tests run
against the migrated database, so a mismatch fails there."""

from datetime import date, datetime, time
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    ColumnElement,
    Date,
    DateTime,
    FetchedValue,
    ForeignKey,
    Integer,
    LargeBinary,
    Numeric,
    SmallInteger,
    Text,
    Time,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, CITEXT, JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

UUID_PK = text("gen_random_uuid()")
NOW = text("now()")


class Base(DeclarativeBase):
    pass


class Versioned:
    """`version` counts the changes of a row (bumped by a database trigger): a client that edits
    a row sends the version it loaded, and an older one is a conflict (#25)."""

    # eager_defaults: the trigger's new version comes back with the UPDATE, no lazy reload
    __mapper_args__ = {"eager_defaults": True}  # noqa: RUF012
    version: Mapped[int] = mapped_column(
        Integer, server_default=text("1"), server_onupdate=FetchedValue()
    )


class Legacy:
    """`legacy_ref`: where a row came from in the old system (`SHEET:old-id~hash`), set by the
    import only. A re-run finds its rows by it; rows without it are never touched."""

    legacy_ref: Mapped[str | None] = mapped_column(Text)


class Branch(Base):
    __tablename__ = "branch"
    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True, server_default=UUID_PK)
    name: Mapped[str] = mapped_column(Text, unique=True)


class Role(Versioned, Base):
    __tablename__ = "role"
    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True, server_default=UUID_PK)
    name: Mapped[str] = mapped_column(Text, unique=True)
    # code is set for the seeded system roles only; it is how code finds them (superadmin).
    code: Mapped[str | None] = mapped_column(Text, unique=True)
    is_system: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)


class RolePermission(Base):
    __tablename__ = "role_permission"
    role_id: Mapped[UUID] = mapped_column(
        PG_UUID, ForeignKey("role.id", ondelete="CASCADE"), primary_key=True
    )
    section: Mapped[str] = mapped_column(Text, primary_key=True)
    level: Mapped[str] = mapped_column(Text)


class AppUser(Versioned, Legacy, Base):
    __tablename__ = "app_user"
    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True, server_default=UUID_PK)
    login: Mapped[str] = mapped_column(CITEXT, unique=True)
    full_name: Mapped[str] = mapped_column(Text)
    phone: Mapped[str | None] = mapped_column(Text, unique=True)
    email: Mapped[str | None] = mapped_column(Text)
    branch_id: Mapped[UUID | None] = mapped_column(PG_UUID, ForeignKey("branch.id"))
    role_id: Mapped[UUID] = mapped_column(PG_UUID, ForeignKey("role.id"))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    password_hash: Mapped[str] = mapped_column(Text)
    must_change_password: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    # starting rate per month of an instructor for a cohort (copied into the cohort's own rate)
    default_rate: Mapped[Decimal] = mapped_column(Numeric(12, 2), server_default=text("0"))
    # may be a cohort's instructor, whatever the role (the role only gives rights)
    teaches: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    temp_password_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # instructor's signature image for certificates (a transparent PNG in cert_asset)
    signature_asset_id: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("cert_asset.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("app_user.id", ondelete="SET NULL")
    )
    action: Mapped[str] = mapped_column(Text)
    entity: Mapped[str] = mapped_column(Text)
    entity_id: Mapped[str | None] = mapped_column(Text)
    # branch of the changed row: a branch-scoped user reads only their branch's entries
    branch_id: Mapped[UUID | None] = mapped_column(PG_UUID, ForeignKey("branch.id"))
    diff: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    # display name of the entity when the entry was written (the row may be gone or renamed later)
    label: Mapped[str | None] = mapped_column(Text)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)


class RefreshToken(Base):
    """Rotating refresh tokens. A used token that shows up again revokes its whole family."""

    __tablename__ = "refresh_token"
    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True, server_default=UUID_PK)
    user_id: Mapped[UUID] = mapped_column(PG_UUID, ForeignKey("app_user.id", ondelete="CASCADE"))
    family_id: Mapped[UUID] = mapped_column(PG_UUID)
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)
    # the device (User-Agent at sign-in, kept through rotations), when this token was issued and
    # whether the user ticked «remember me» (false: the session lives 12 h idle, cookie ends with
    # the browser)
    user_agent: Mapped[str | None] = mapped_column(Text)
    last_used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)
    remember: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))


class PasswordResetRequest(Base):
    """«Забыли пароль?»: a request for the administrator. Unknown logins are stored too (user_id
    null) so the answer and the work done are the same either way; the list shows known ones."""

    __tablename__ = "password_reset_request"
    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True, server_default=UUID_PK)
    login: Mapped[str] = mapped_column(CITEXT)
    user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("app_user.id", ondelete="CASCADE")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)
    ip: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default=text("'новый'"))
    handled_by: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("app_user.id", ondelete="SET NULL")
    )
    handled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LoginAttempt(Base):
    """Failed logins per login name, known or not: a lockout reveals nothing about accounts."""

    __tablename__ = "login_attempt"
    login: Mapped[str] = mapped_column(CITEXT, primary_key=True)
    failures: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)


class LoginIpAttempt(Base):
    """Failed logins per (login, client address): five bad tries from one address lock only
    that address for that login. LoginAttempt keeps a higher ceiling for the login itself."""

    __tablename__ = "login_ip_attempt"
    login: Mapped[str] = mapped_column(CITEXT, primary_key=True)
    ip: Mapped[str] = mapped_column(Text, primary_key=True)
    failures: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)


class Room(Versioned, Legacy, Base):
    __tablename__ = "room"
    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True, server_default=UUID_PK)
    branch_id: Mapped[UUID] = mapped_column(PG_UUID, ForeignKey("branch.id"))
    name: Mapped[str] = mapped_column(Text)
    capacity: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)
    # set: hidden from the room lists, pickers and the board; old cohorts and lessons keep it
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Course(Versioned, Legacy, Base):
    __tablename__ = "course"
    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True, server_default=UUID_PK)
    name: Mapped[str] = mapped_column(Text, unique=True)
    direction: Mapped[str | None] = mapped_column(Text)
    default_price_month: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    duration_months: Mapped[int] = mapped_column(Integer)
    format: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)


class Cohort(Versioned, Legacy, Base):
    __tablename__ = "cohort"
    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True, server_default=UUID_PK)
    # 'G-NNN' from cohort_code_seq (database default)
    code: Mapped[str] = mapped_column(
        Text,
        server_default=text(
            "'G-' || CASE WHEN nextval('cohort_code_seq') < 1000 "
            "THEN lpad(currval('cohort_code_seq')::text, 3, '0') "
            "ELSE currval('cohort_code_seq')::text END"
        ),
    )
    course_id: Mapped[UUID] = mapped_column(PG_UUID, ForeignKey("course.id"))
    branch_id: Mapped[UUID] = mapped_column(PG_UUID, ForeignKey("branch.id"))
    instructor_id: Mapped[UUID | None] = mapped_column(PG_UUID, ForeignKey("app_user.id"))
    room_id: Mapped[UUID] = mapped_column(PG_UUID, ForeignKey("room.id"))
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    weekdays: Mapped[list[int]] = mapped_column(ARRAY(SmallInteger))
    start_time: Mapped[time] = mapped_column(Time)
    end_time: Mapped[time] = mapped_column(Time)
    capacity: Mapped[int] = mapped_column(Integer)
    price_month: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    # «месяцев к оплате» set by hand (1..36); empty = counted from the dates (`cohort_months`)
    billing_months: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(Text, server_default=text("'набор'"))
    # what the instructor earns per month the cohort runs (default: the instructor's default_rate)
    instructor_rate: Mapped[Decimal] = mapped_column(Numeric(12, 2), server_default=text("0"))
    # платный | бесплатный (price 0) | донор (every student by a donor) | смешанный (per student)
    funding: Mapped[str] = mapped_column(Text, server_default=text("'платный'"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)


class Donor(Versioned, Base):
    """An organisation that pays for students. Only the students are tracked, not its money."""

    __tablename__ = "donor"
    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True, server_default=UUID_PK)
    name: Mapped[str] = mapped_column(Text, unique=True)
    note: Mapped[str | None] = mapped_column(Text)
    archived: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)


class CohortDonor(Base):
    __tablename__ = "cohort_donor"
    cohort_id: Mapped[UUID] = mapped_column(
        PG_UUID, ForeignKey("cohort.id", ondelete="CASCADE"), primary_key=True
    )
    donor_id: Mapped[UUID] = mapped_column(PG_UUID, ForeignKey("donor.id"), primary_key=True)


class Lesson(Versioned, Legacy, Base):
    __tablename__ = "lesson"
    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True, server_default=UUID_PK)
    cohort_id: Mapped[UUID] = mapped_column(PG_UUID, ForeignKey("cohort.id", ondelete="CASCADE"))
    room_id: Mapped[UUID] = mapped_column(PG_UUID, ForeignKey("room.id"))
    lesson_date: Mapped[date] = mapped_column(Date)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    cancelled: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    # 'generated' from the cohort schedule (rebuilt on change); 'manual' added or moved by hand
    source: Mapped[str] = mapped_column(Text, server_default=text("'generated'"))
    # the cohort's instructor when the lesson was made (a trigger fills it; the lessons ahead
    # follow an instructor change): EXCLUDE (instructor × time) keeps one lesson at a time
    instructor_id: Mapped[UUID | None] = mapped_column(PG_UUID, ForeignKey("app_user.id"))
    # an overlap that came with old data (migration 0015, import): outside the constraint,
    # shown as «Проверить: конфликт инструктора» until resolved
    instructor_conflict: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    # cancelled by a cohort finish (after the finish date, no marks): reopen brings it back
    cancelled_by_finish: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)


class Student(Versioned, Legacy, Base):
    __tablename__ = "student"
    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True, server_default=UUID_PK)
    full_name: Mapped[str] = mapped_column(Text)
    gender: Mapped[str | None] = mapped_column(Text)
    phone: Mapped[str | None] = mapped_column(Text)
    branch_id: Mapped[UUID] = mapped_column(PG_UUID, ForeignKey("branch.id"))
    source_lead_id: Mapped[UUID | None] = mapped_column(PG_UUID)
    # set by the import (no phone, a merge to check ...); a manager clears it
    needs_review: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    review_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)
    created_by: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("app_user.id", ondelete="SET NULL")
    )


class Enrollment(Versioned, Legacy, Base):
    __tablename__ = "enrollment"
    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True, server_default=UUID_PK)
    cohort_id: Mapped[UUID] = mapped_column(PG_UUID, ForeignKey("cohort.id"))
    student_id: Mapped[UUID] = mapped_column(PG_UUID, ForeignKey("student.id"))
    status: Mapped[str] = mapped_column(Text, server_default=text("'активный'"))
    enrolled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)
    # set when a manager sets the status by hand: grade changes no longer re-evaluate it
    status_manual: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    # CERT-YYYY-NNNN, only for a graduate (certificate_no_seq)
    certificate_no: Mapped[str | None] = mapped_column(Text)
    certificate_issued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # numbered although not a graduate (superadmin's switch in the certificate settings)
    certificate_non_graduate: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    # the published template version the certificate is drawn from: a later publish never changes it
    certificate_version_id: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("cert_template_version.id", ondelete="SET NULL")
    )
    needs_review: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    review_reason: Mapped[str | None] = mapped_column(Text)
    # the status the enrollment had when its cohort was finished (reopen restores it)
    status_before_finish: Mapped[str | None] = mapped_column(Text)
    # the old system's total when it had no homework / final to go with it
    legacy_total: Mapped[Decimal | None] = mapped_column(Numeric(5, 1))
    # the donor that pays for the student (one of the cohort's donors); None = pays themself
    donor_id: Mapped[UUID | None] = mapped_column(PG_UUID)
    # set when the student moved from a donor (or «не платит») to paying: the debt counts from then
    pays_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # marked by hand «не платит» (a «платный» / «смешанный» cohort): owes nothing, no donor
    not_paying: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    created_by: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("app_user.id", ondelete="SET NULL")
    )
    # an instructor's expel of a debtor waits for a manager: requested / who / rejected + why
    expel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expel_requested_by: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("app_user.id", ondelete="SET NULL")
    )
    expel_rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expel_reject_reason: Mapped[str | None] = mapped_column(Text)
    # taken out of the cohort (soft): payments, marks and the grade stay, a restore clears these
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    removed_by: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("app_user.id", ondelete="SET NULL")
    )
    remove_reason: Mapped[str | None] = mapped_column(Text)  # code of REMOVE_REASONS
    remove_note: Mapped[str | None] = mapped_column(Text)

    @classmethod
    def live(cls) -> ColumnElement[bool]:
        """Not removed from its cohort. Every list, count, eligibility and owed-money figure
        reads only these rows; payments already received stay in the money totals."""
        return cls.removed_at.is_(None)


class Attendance(Base):
    """One cell of the attendance grid. Cells are written one by one (never a whole lesson in one
    statement), so two people marking the same lesson never overwrite each other's other cells."""

    __tablename__ = "attendance"
    lesson_id: Mapped[UUID] = mapped_column(
        PG_UUID, ForeignKey("lesson.id", ondelete="RESTRICT"), primary_key=True
    )
    enrollment_id: Mapped[UUID] = mapped_column(
        PG_UUID, ForeignKey("enrollment.id", ondelete="CASCADE"), primary_key=True
    )
    present: Mapped[bool] = mapped_column(Boolean)
    # «уважительная»: an absence that is left out of the held count (never together with present)
    excused: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    reason: Mapped[str | None] = mapped_column(Text)
    marked_by: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("app_user.id", ondelete="SET NULL")
    )
    marked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)


class Grade(Versioned, Base):
    """The per-enrollment row whose version guards score edits (#25): every score change touches
    `updated_at`. The scores live in `grade_score`; the attendance part is never stored, it is
    computed from the attendance cells (`app.metrics`)."""

    __tablename__ = "grade"
    enrollment_id: Mapped[UUID] = mapped_column(
        PG_UUID, ForeignKey("enrollment.id", ondelete="CASCADE"), primary_key=True
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)


class GradeScore(Base):
    """Points of one manual category. Keyed by the category key, not the category row: a
    category removed from a scheme keeps its scores (archived) and they count again if it
    comes back."""

    __tablename__ = "grade_score"
    enrollment_id: Mapped[UUID] = mapped_column(
        PG_UUID, ForeignKey("enrollment.id", ondelete="CASCADE"), primary_key=True
    )
    category_key: Mapped[str] = mapped_column(Text, primary_key=True)
    points: Mapped[int] = mapped_column(SmallInteger)


class GradingScheme(Versioned, Base):
    """`cohort_id` NULL = the academy standard (one row); otherwise that cohort's own scheme."""

    __tablename__ = "grading_scheme"
    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True, server_default=UUID_PK)
    cohort_id: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("cohort.id", ondelete="CASCADE"), unique=True
    )
    pass_score: Mapped[int] = mapped_column(SmallInteger, server_default=text("70"))
    target_retention: Mapped[int] = mapped_column(SmallInteger, server_default=text("85"))
    target_attendance: Mapped[int] = mapped_column(SmallInteger, server_default=text("80"))
    target_pass_rate: Mapped[int] = mapped_column(SmallInteger, server_default=text("70"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)
    updated_by: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("app_user.id", ondelete="SET NULL")
    )


class GradingCategory(Base):
    __tablename__ = "grading_category"
    scheme_id: Mapped[UUID] = mapped_column(
        PG_UUID, ForeignKey("grading_scheme.id", ondelete="CASCADE"), primary_key=True
    )
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    weight: Mapped[int] = mapped_column(SmallInteger)
    kind: Mapped[str] = mapped_column(Text)  # attendance | manual
    position: Mapped[int] = mapped_column(SmallInteger)


class GradingKey(Base):
    """The last name of every category key ever used: archived scores still read with a name."""

    __tablename__ = "grading_key"
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)


class Payment(Versioned, Legacy, Base):
    __tablename__ = "payment"
    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True, server_default=UUID_PK)
    enrollment_id: Mapped[UUID] = mapped_column(PG_UUID, ForeignKey("enrollment.id"))
    month_no: Mapped[int] = mapped_column(Integer)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    method: Mapped[str] = mapped_column(Text)
    paid_at: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(Text, server_default=text("'ожидает'"))
    confirmed_by: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("app_user.id", ondelete="SET NULL")
    )
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    note: Mapped[str | None] = mapped_column(Text)
    # a discount of the month's price (1–100 %) and what it takes off, computed by the server
    discount_percent: Mapped[int | None] = mapped_column(SmallInteger)
    discount_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), server_default=text("0"))
    idempotency_key: Mapped[UUID] = mapped_column(PG_UUID, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)


class PaymentHold(Base):
    """«Someone is entering a payment for this month right now» (UX only: the payment rule does
    not depend on it). Expires by itself; the form refreshes it while open."""

    __tablename__ = "payment_hold"
    enrollment_id: Mapped[UUID] = mapped_column(
        PG_UUID, ForeignKey("enrollment.id", ondelete="CASCADE"), primary_key=True
    )
    month_no: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[UUID] = mapped_column(PG_UUID, ForeignKey("app_user.id", ondelete="CASCADE"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DebtFollowup(Base):
    """One contact with a debtor (call, message): what came of it and, for a promise, until when."""

    __tablename__ = "debt_followup"
    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True, server_default=UUID_PK)
    enrollment_id: Mapped[UUID] = mapped_column(
        PG_UUID, ForeignKey("enrollment.id", ondelete="CASCADE")
    )
    user_id: Mapped[UUID] = mapped_column(PG_UUID, ForeignKey("app_user.id"))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)
    result: Mapped[str] = mapped_column(Text)
    promised_date: Mapped[date | None] = mapped_column(Date)
    note: Mapped[str | None] = mapped_column(Text)


class InstructorPayout(Versioned, Legacy, Base):
    """What was actually paid to an instructor for a cohort's month (#9): profit is computed from
    these rows, never from the schedule."""

    __tablename__ = "instructor_payout"
    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True, server_default=UUID_PK)
    instructor_id: Mapped[UUID] = mapped_column(PG_UUID, ForeignKey("app_user.id"))
    cohort_id: Mapped[UUID] = mapped_column(PG_UUID, ForeignKey("cohort.id"))
    period: Mapped[date] = mapped_column(Date)  # first day of the month
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    paid_at: Mapped[date] = mapped_column(Date)
    method: Mapped[str] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)


class Campaign(Versioned, Legacy, Base):
    __tablename__ = "campaign"
    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True, server_default=UUID_PK)
    name: Mapped[str] = mapped_column(Text)
    course_id: Mapped[UUID | None] = mapped_column(PG_UUID, ForeignKey("course.id"))
    branch_id: Mapped[UUID] = mapped_column(PG_UUID, ForeignKey("branch.id"))
    platform: Mapped[str] = mapped_column(Text)
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    budget: Mapped[Decimal] = mapped_column(Numeric(12, 2), server_default=text("0"))
    status: Mapped[str] = mapped_column(Text, server_default=text("'запланирована'"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)


class Lead(Versioned, Legacy, Base):
    __tablename__ = "lead"
    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True, server_default=UUID_PK)
    full_name: Mapped[str] = mapped_column(Text)
    # the name as it arrived (ad forms): `full_name` is the cleaned one (#15)
    raw_name: Mapped[str | None] = mapped_column(Text)
    phone: Mapped[str | None] = mapped_column(Text)
    phone_raw: Mapped[str | None] = mapped_column(Text)
    course_id: Mapped[UUID | None] = mapped_column(PG_UUID, ForeignKey("course.id"))
    source: Mapped[str] = mapped_column(Text, server_default=text("'другое'"))
    campaign_id: Mapped[UUID | None] = mapped_column(PG_UUID, ForeignKey("campaign.id"))
    branch_id: Mapped[UUID] = mapped_column(PG_UUID, ForeignKey("branch.id"))
    call_status: Mapped[str] = mapped_column(Text, server_default=text("'не звонили'"))
    next_contact_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(Text, server_default=text("'новый'"))
    refusal_reason: Mapped[str | None] = mapped_column(Text)
    comment: Mapped[str | None] = mapped_column(Text)
    needs_review: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    converted_student_id: Mapped[UUID | None] = mapped_column(PG_UUID, ForeignKey("student.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)


class Employment(Versioned, Base):
    """The only place employment lives (#13): graduates, the master list and the employment list
    all read it from here."""

    __tablename__ = "employment"
    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True, server_default=UUID_PK)
    student_id: Mapped[UUID] = mapped_column(PG_UUID, ForeignKey("student.id", ondelete="CASCADE"))
    enrollment_id: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("enrollment.id", ondelete="SET NULL")
    )
    organization: Mapped[str] = mapped_column(Text)
    position: Mapped[str | None] = mapped_column(Text)
    employed_at: Mapped[date] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)


class AcademyGoal(Versioned, Base):
    """The academy-wide direction text: exactly one row (the `singleton` flag is unique)."""

    __tablename__ = "academy_goal"
    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True, server_default=UUID_PK)
    singleton: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    text: Mapped[str] = mapped_column(Text, server_default=text("''"))
    updated_by: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("app_user.id", ondelete="SET NULL")
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)


class Goal(Versioned, Base):
    """A target with a metric that is computed (`app.metrics.goals`), never typed in."""

    __tablename__ = "goal"
    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True, server_default=UUID_PK)
    title: Mapped[str] = mapped_column(Text)
    metric: Mapped[str] = mapped_column(Text)
    target: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    baseline: Mapped[Decimal] = mapped_column(Numeric(14, 2), server_default=text("0"))
    start_date: Mapped[date] = mapped_column(Date)
    deadline: Mapped[date] = mapped_column(Date)
    branch_id: Mapped[UUID | None] = mapped_column(PG_UUID, ForeignKey("branch.id"))
    archived: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    created_by: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("app_user.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)


class Note(Versioned, Base):
    """A private note: only its owner reads it."""

    __tablename__ = "note"
    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True, server_default=UUID_PK)
    owner_id: Mapped[UUID] = mapped_column(PG_UUID, ForeignKey("app_user.id", ondelete="CASCADE"))
    text: Mapped[str] = mapped_column(Text)
    goal_id: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("goal.id", ondelete="SET NULL")
    )
    course_id: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("course.id", ondelete="SET NULL")
    )
    cohort_id: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("cohort.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)


class UserPref(Versioned, Base):
    """UI preferences of one user (today: the dashboard layout): own row only."""

    __tablename__ = "user_pref"
    user_id: Mapped[UUID] = mapped_column(
        PG_UUID, ForeignKey("app_user.id", ondelete="CASCADE"), primary_key=True
    )
    dashboard: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)

    @property
    def id(self) -> UUID:  # the audit trail and the version check address a row by `id`
        return self.user_id


class CertAsset(Base):
    """An image used by certificate templates (background, signature, seal ...), kept in the
    database: one backup, no file storage to run. Deduplicated by `sha256`."""

    __tablename__ = "cert_asset"
    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True, server_default=UUID_PK)
    kind: Mapped[str] = mapped_column(Text)
    mime: Mapped[str] = mapped_column(Text)
    data: Mapped[bytes] = mapped_column(LargeBinary)
    sha256: Mapped[str] = mapped_column(Text, unique=True)
    size_bytes: Mapped[int] = mapped_column(Integer)
    width_px: Mapped[int | None] = mapped_column(Integer)
    height_px: Mapped[int | None] = mapped_column(Integer)
    uploaded_by: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("app_user.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)


class CertSettings(Versioned, Base):
    """The one row (id = 1) with the company director every certificate shows."""

    __tablename__ = "cert_settings"
    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, server_default=text("1"))
    director_name: Mapped[str] = mapped_column(Text, server_default=text("''"))
    director_title: Mapped[str] = mapped_column(Text)
    director_name_en: Mapped[str] = mapped_column(Text, server_default=text("''"))
    director_title_en: Mapped[str] = mapped_column(Text, server_default=text("''"))
    director_name_tg: Mapped[str] = mapped_column(Text, server_default=text("''"))
    director_title_tg: Mapped[str] = mapped_column(Text, server_default=text("''"))
    director_signature_asset_id: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("cert_asset.id", ondelete="SET NULL")
    )
    seal_asset_id: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("cert_asset.id", ondelete="SET NULL")
    )
    # https origin of the public check page; empty = the QR still encodes the number
    verify_base_url: Mapped[str | None] = mapped_column(Text)
    allow_non_graduate: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    updated_by: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("app_user.id", ondelete="SET NULL")
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)


class AcademySettings(Versioned, Base):
    """The one row (id = 1): `stale_days`, the days without attendance marks after which a cohort
    is flagged, and `stale_auto_close`: whether the nightly job then closes it (off by default)."""

    __tablename__ = "academy_settings"
    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, server_default=text("1"))
    stale_days: Mapped[int] = mapped_column(Integer, server_default=text("60"))
    stale_auto_close: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    updated_by: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("app_user.id", ondelete="SET NULL")
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)


class CertTemplate(Versioned, Base):
    __tablename__ = "cert_template"
    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True, server_default=UUID_PK)
    key: Mapped[str] = mapped_column(Text, unique=True)
    name: Mapped[str] = mapped_column(Text, unique=True)
    status: Mapped[str] = mapped_column(Text, server_default=text("'active'"))
    lang: Mapped[str] = mapped_column(Text, server_default=text("'ru'"))
    # the working copy (layout schema v1, asset refs are cert_asset ids)
    draft: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)
    updated_by: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("app_user.id", ondelete="SET NULL")
    )


class CertTemplateVersion(Base):
    """A published layout. Never updated (a trigger refuses it): a change is a new row."""

    __tablename__ = "cert_template_version"
    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True, server_default=UUID_PK)
    template_id: Mapped[UUID] = mapped_column(
        PG_UUID, ForeignKey("cert_template.id", ondelete="CASCADE")
    )
    version_no: Mapped[int] = mapped_column(Integer)
    layout: Mapped[dict[str, Any]] = mapped_column(JSONB)
    published_by: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("app_user.id", ondelete="SET NULL")
    )
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)


class CertTemplateRule(Base):
    """Which template a course (optionally with a given instructor) uses by default."""

    __tablename__ = "cert_template_rule"
    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True, server_default=UUID_PK)
    course_id: Mapped[UUID] = mapped_column(PG_UUID, ForeignKey("course.id", ondelete="CASCADE"))
    instructor_id: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("app_user.id", ondelete="CASCADE")
    )
    template_id: Mapped[UUID] = mapped_column(
        PG_UUID, ForeignKey("cert_template.id", ondelete="CASCADE")
    )


class Certificate(Base):
    """An issued certificate: the template version and the values it shows, frozen at issue."""

    __tablename__ = "certificate"
    id: Mapped[UUID] = mapped_column(PG_UUID, primary_key=True, server_default=UUID_PK)
    number: Mapped[str] = mapped_column(Text)
    verify_code: Mapped[str] = mapped_column(Text, unique=True)
    # the code of the public check page; null for certificates issued before it existed
    public_code: Mapped[str | None] = mapped_column(Text)
    # null for a certificate issued from an Excel list (batch_id is then set)
    enrollment_id: Mapped[UUID | None] = mapped_column(PG_UUID, ForeignKey("enrollment.id"))
    cohort_id: Mapped[UUID | None] = mapped_column(PG_UUID, ForeignKey("cohort.id"))
    course_id: Mapped[UUID | None] = mapped_column(PG_UUID, ForeignKey("course.id"))
    student_id: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("student.id", ondelete="SET NULL")
    )
    batch_id: Mapped[UUID | None] = mapped_column(PG_UUID)
    branch_id: Mapped[UUID] = mapped_column(PG_UUID, ForeignKey("branch.id"))
    instructor_id: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("app_user.id", ondelete="SET NULL")
    )
    template_id: Mapped[UUID] = mapped_column(PG_UUID, ForeignKey("cert_template.id"))
    template_version_id: Mapped[UUID] = mapped_column(
        PG_UUID, ForeignKey("cert_template_version.id")
    )
    lang: Mapped[str] = mapped_column(Text)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(Text, server_default=text("'valid'"))
    replaced_by_id: Mapped[UUID | None] = mapped_column(PG_UUID, ForeignKey("certificate.id"))
    comment: Mapped[str | None] = mapped_column(Text)
    revoke_reason: Mapped[str | None] = mapped_column(Text)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_by: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("app_user.id", ondelete="SET NULL")
    )
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)
    issued_by: Mapped[UUID | None] = mapped_column(
        PG_UUID, ForeignKey("app_user.id", ondelete="SET NULL")
    )

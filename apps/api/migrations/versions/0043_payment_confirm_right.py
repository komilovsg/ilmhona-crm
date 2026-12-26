"""section payment_confirm: who may confirm / unconfirm a payment

Every role that may change payments gets it, so nothing changes until a superadmin takes it away.
"""

from alembic import op

revision = "0043"
down_revision = "0042"

OLD_SECTIONS = (
    "dashboard", "leads", "students", "cohorts", "attendance", "payments", "rooms", "graduates",
    "master_list", "marketing", "instructors", "users", "audit", "cert_templates",
    "certificates", "donors",
)  # fmt: skip


def _replace_check(sections: tuple[str, ...]) -> None:
    op.execute("ALTER TABLE role_permission DROP CONSTRAINT role_permission_section_check")
    op.execute(
        "ALTER TABLE role_permission ADD CONSTRAINT role_permission_section_check "
        "CHECK (section IN (" + ", ".join(f"'{s}'" for s in sections) + "))"
    )


def upgrade() -> None:
    _replace_check((*OLD_SECTIONS, "payment_confirm"))
    op.execute(
        """
        INSERT INTO role_permission (role_id, section, level)
        SELECT role_id, 'payment_confirm', 'change' FROM role_permission
        WHERE section = 'payments' AND level = 'change'
        ON CONFLICT DO NOTHING
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM role_permission WHERE section = 'payment_confirm'")
    _replace_check(OLD_SECTIONS)

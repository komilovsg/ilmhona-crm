"""enrollment expel request: an instructor's expel of a debtor waits for a manager's answer"""

from alembic import op

revision = "0042"
down_revision = "0041"


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE enrollment
          ADD COLUMN expel_requested_at timestamptz,
          ADD COLUMN expel_requested_by uuid REFERENCES app_user (id) ON DELETE SET NULL,
          ADD COLUMN expel_rejected_at timestamptz,
          ADD COLUMN expel_reject_reason text
        """
    )
    op.execute(
        "CREATE INDEX enrollment_expel_pending_idx ON enrollment (expel_requested_at) "
        "WHERE expel_requested_at IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX enrollment_expel_pending_idx")
    op.execute(
        """
        ALTER TABLE enrollment
          DROP COLUMN expel_reject_reason,
          DROP COLUMN expel_rejected_at,
          DROP COLUMN expel_requested_by,
          DROP COLUMN expel_requested_at
        """
    )

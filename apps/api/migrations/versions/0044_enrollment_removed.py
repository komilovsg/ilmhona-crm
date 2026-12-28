"""enrollment removed: a student taken out of a cohort stays restorable

The row keeps its payments, marks, grade and certificate; `removed_at` hides it from every live
list and figure until someone puts it back.
"""

from alembic import op

revision = "0044"
down_revision = "0043"


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE enrollment
          ADD COLUMN removed_at timestamptz,
          ADD COLUMN removed_by uuid REFERENCES app_user (id) ON DELETE SET NULL,
          ADD COLUMN remove_reason text,
          ADD COLUMN remove_note text,
          ADD CONSTRAINT enrollment_removed_reason_check
            CHECK ((removed_at IS NULL) = (remove_reason IS NULL))
        """
    )
    op.execute(
        "CREATE INDEX enrollment_removed_idx ON enrollment (cohort_id) WHERE removed_at IS NOT NULL"
    )


def downgrade() -> None:
    # removed rows come back as live ones: nothing of them was deleted
    op.execute("DROP INDEX enrollment_removed_idx")
    op.execute(
        """
        ALTER TABLE enrollment
          DROP CONSTRAINT enrollment_removed_reason_check,
          DROP COLUMN remove_note,
          DROP COLUMN remove_reason,
          DROP COLUMN removed_by,
          DROP COLUMN removed_at
        """
    )

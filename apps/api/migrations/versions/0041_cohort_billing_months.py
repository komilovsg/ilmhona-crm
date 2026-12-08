"""cohort.billing_months: «месяцев к оплате» set by hand; empty = counted from the dates"""

from alembic import op

revision = "0041"
down_revision = "0040"


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE cohort
          ADD COLUMN billing_months integer
          CONSTRAINT cohort_billing_months_check CHECK (billing_months BETWEEN 1 AND 36)
        """
    )


def downgrade() -> None:
    op.execute("ALTER TABLE cohort DROP COLUMN billing_months")

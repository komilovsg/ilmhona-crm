"""debt_followup: a manager's call log for a debtor's enrollment (result, promised date, note)"""

from alembic import op

revision = "0040"
down_revision = "0039"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE debt_followup (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          enrollment_id uuid NOT NULL REFERENCES enrollment (id) ON DELETE CASCADE,
          user_id uuid NOT NULL REFERENCES app_user (id),
          at timestamptz NOT NULL DEFAULT now(),
          result text NOT NULL CHECK (result IN
            ('дозвонился', 'не ответил', 'обещал оплатить', 'отказался', 'другое')),
          promised_date date,
          note text CHECK (char_length(note) <= 500),
          CONSTRAINT debt_followup_promise_check CHECK (
            (result = 'обещал оплатить') = (promised_date IS NOT NULL)
          )
        )
        """
    )
    op.execute(
        "CREATE INDEX debt_followup_enrollment_idx ON debt_followup (enrollment_id, at DESC)"
    )
    op.execute(
        """
        DO $$ BEGIN
          IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'ilm_app') THEN
            GRANT SELECT, INSERT, UPDATE, DELETE ON debt_followup TO ilm_app;
          END IF;
        END $$
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE debt_followup")

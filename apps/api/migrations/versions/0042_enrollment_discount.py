"""enrollment discount: `enrollment.discount_percent`, a standing discount of one student

Set once per student in a «платный» or «смешанный» cohort: every month of that student costs the
cohort's price minus the percent. 100 % is not a discount but «Бесплатно» (`not_paying`), so the
percent is 1..99. Never together with a donor or `not_paying`. `discount_note` is the reason.
"""

from alembic import op

revision = "0042"
down_revision = "0041"


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE enrollment
          ADD COLUMN discount_percent smallint
            CONSTRAINT enrollment_discount_percent_check CHECK (discount_percent BETWEEN 1 AND 99),
          ADD COLUMN discount_note text
            CONSTRAINT enrollment_discount_note_check CHECK (char_length(discount_note) <= 500),
          ADD CONSTRAINT enrollment_discount_payer_check CHECK (
            discount_percent IS NULL OR (donor_id IS NULL AND NOT not_paying)
          )
        """
    )


def downgrade() -> None:
    op.execute("ALTER TABLE enrollment DROP COLUMN discount_note, DROP COLUMN discount_percent")

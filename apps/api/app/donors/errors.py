from app.core.errors import VALIDATION_FAILED, errors

DONOR_NAME_TAKEN = errors.define("donor_name_taken", 409, "Donor name already used")
# a cohort «донор» needs at least one donor, «смешанный» any number; «платный» / «бесплатный» none
FUNDING_DONORS_INVALID = errors.define(
    "funding_donors_invalid", 422, "The donors do not fit the cohort's funding"
)
DONOR_ARCHIVED = errors.define("donor_archived", 422, "An archived donor cannot be chosen")
# the donor is not one of the cohort's donors (or the cohort takes no donors)
DONOR_NOT_IN_COHORT = errors.define(
    "donor_not_in_cohort", 422, "The donor does not fund this cohort"
)
# a «донор» cohort with more than one donor: the donor of the student must be chosen
DONOR_REQUIRED = errors.define("donor_required", 422, "Choose the donor of the student")
# params: count (students of the cohort that the donor pays for)
DONOR_IN_USE = errors.define("donor_in_use", 409, "Students of the cohort are funded by this donor")
# params: count (students who pay themselves; a «донор» cohort with several donors)
FUNDING_HAS_PAYERS = errors.define(
    "funding_has_payers", 409, "Students of the cohort pay themselves: choose their donors first"
)
# «не платит» is a mark of a priced cohort (платный / смешанный) and never goes with a donor
NOT_PAYING_FUNDING = errors.define(
    "not_paying_funding", 422, "Only a student of a paid or mixed cohort can be marked not paying"
)
NOT_PAYING_WITH_DONOR = errors.define(
    "not_paying_with_donor", 422, "A student paid for by a donor cannot be marked not paying"
)
# a standing discount of one student (`Enrollment.discount_percent`): 1..99 % in a priced cohort,
# with a reason, never with a donor or «Бесплатно»; 100 % is «Бесплатно» itself
ENROLLMENT_DISCOUNT_FULL = errors.define(
    "enrollment_discount_full", 422, "A 100 % discount is a free student: mark them as free"
)
ENROLLMENT_DISCOUNT_REASON = errors.define(
    "enrollment_discount_reason", 422, "A student's discount needs a reason"
)
ENROLLMENT_DISCOUNT_FUNDING = errors.define(
    "enrollment_discount_funding", 422, "Only a student of a paid or mixed cohort gets a discount"
)
ENROLLMENT_DISCOUNT_PAYER = errors.define(
    "enrollment_discount_payer",
    422,
    "A student paid for by a donor or studying for free cannot have a discount",
)
PAYMENT_NOT_PAYING = errors.define(
    "payment_not_paying", 409, "The student is marked as not paying: no payments are taken"
)
PAYMENT_DONOR_FUNDED = errors.define(
    "payment_donor_funded", 409, "The student is funded by a donor: no payments are taken"
)

errors.on_constraint("donor_name_key", DONOR_NAME_TAKEN)
errors.on_constraint("enrollment_cohort_donor_fkey", DONOR_IN_USE)
errors.on_constraint("enrollment_not_paying_donor_check", NOT_PAYING_WITH_DONOR)
errors.on_constraint("enrollment_discount_payer_check", ENROLLMENT_DISCOUNT_PAYER)
for _check in (
    "donor_name_check",
    "donor_note_check",
    "cohort_funding_check",
    "enrollment_discount_percent_check",
    "enrollment_discount_note_check",
):
    errors.on_constraint(_check, VALIDATION_FAILED)
errors.on_constraint("cohort_free_price_check", FUNDING_DONORS_INVALID)

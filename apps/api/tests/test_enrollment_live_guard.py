"""Every function that reads enrollments either keeps only the live ones (`Enrollment.live()`, or
a check of `removed_at`) or is a reviewed exception below. A new query that forgets the filter
would show a student removed from a cohort in a list, a count or a debt: this test names it."""

import ast
import pathlib

APP = pathlib.Path(__file__).resolve().parents[1] / "app"

# module:function -> why it reads every enrollment, removed ones included
REVIEWED = {
    # audit log: a removed row still exists, its entries keep their label and link
    "app.audit.api:_links": "audit link to the cohort page",
    "app.audit.log:_label": "audit label",
    # certificates: an issued certificate stays valid; candidates and new issues are filtered
    "app.certificates.api:pin_default_version": "takes a loaded enrollment",
    "app.certificates.api:certificate_templates": "PDF of an existing certificate",
    "app.certificates.fields:enrollment_context": "renders a chosen enrollment",
    "app.certificates.registry:_lock": "callers check removed_at (issue) or act on a certificate",
    "app.certificates.registry:_locked_valid": "reissue / revoke of an existing certificate",
    "app.certificates.registry:_select": "the registry of certificates really issued",
    # cohorts: helpers on rows already chosen by a filtered query
    "app.cohorts.api:_detail": "certificates issued (also of removed rows) block a reopen",
    "app.cohorts.api:_enrollment_out": "formats a loaded row",
    "app.cohorts.api:_debts": "money of the given rows",
    "app.cohorts.api:_row_out": "formats a loaded row",
    "app.cohorts.api:_clear_expel_request": "edits a loaded row",
    "app.cohorts.api:_check_certificate": "checks a loaded row",
    "app.cohorts.api:_pending_request": "loads through the filtered _enrollment",
    "app.cohorts.api:_enrolled_day": "reads a loaded row",
    "app.cohorts.api:_debt_change": "money of a loaded row",
    "app.cohorts.api:_first_mark_before": "marks of a loaded row",
    "app.cohorts.api:_restore": "restores a removed row",
    "app.cohorts.api:_delete_enrollment": "the instructor's hard delete of an empty own row",
    "app.cohorts.api:_remove_own": "any row (removed too) still holds the student",
    "app.cohorts.status:finish": "ids from the filtered finish_preview",
    "app.cohorts.status:has_certificates": "a certificate of a removed row also blocks a reopen",
    "app.cohorts.status:reopen": "removed rows follow the cohort so a restore matches it",
    "app.cohorts.status:reevaluate": "takes a loaded row (grades of removed rows are refused)",
    "app.cohorts.status:apply_graduation": "ids from the filtered graduation_changes",
    "app.demo:seed_demo": "creates rows",
    # donors: the usage guard and cohort-wide funding keep every referencing row consistent
    "app.donors.api:_usage": "every row that references the donor",
    "app.donors.funding:owes_nothing": "reads a loaded row",
    "app.donors.funding:owes_nothing_clause": "a clause, combined with debtor_where",
    "app.donors.funding:set_cohort_funding": "a removed row must stay valid for its restore",
    "app.donors.funding:change_enrollment_funding": "edits a loaded row",
    "app.employment.api:_select": "the where comes from _where (filtered)",
    "app.employment.api:list_employment": "the where comes from _where (filtered)",
    # grading: counts of stored scores of archived categories, removed rows hold them too
    "app.grading.api:_archived": "stored scores",
    "app.grading.schemes:archived_by": "stored scores",
    "app.graduates.numbering:assign_number": "numbers a loaded row",
    # the old-system import creates its cohorts: no removed row can exist there yet
    "app.importer.engine:_load": "import",
    "app.importer.engine:_students_and_enrollments": "import",
    "app.importer.engine:_restore_enrollment": "import",
    "app.importer.engine:_close_cohorts": "import",
    "app.importer.engine:_reconcile": "import totals against the source",
    "app.importer.engine:_ledgers": "import money ledger",
    # metrics: expressions and statements whose where comes from a filtered caller
    "app.metrics.attendance:enrolled_by": "a clause",
    "app.metrics.attendance:enrollment_results": "ids from enrollment_attendance (filtered)",
    "app.metrics.attendance:_unfilled_query": "built on lesson_marks_query (filtered)",
    "app.metrics.donors:funding_kind": "a clause",
    "app.metrics.donors:_count": "a clause",
    "app.metrics.goals:collection_month": "debtor_where (filtered)",
    "app.metrics.money:billed": "reads a loaded row",
    "app.metrics.money:debt_summary": "debtor_where (filtered)",
    "app.metrics.money:enrollment_money": "money of the given rows",
    "app.metrics.reports:employed_expr": "a clause",
    "app.metrics.reports:_graduate_select": "graduate_where (filtered)",
    "app.metrics.reports:graduate_count": "graduate_where (filtered)",
    "app.metrics.reports:graduate_rows": "graduate_where (filtered)",
    "app.metrics.reports:overview": "graduate_where (filtered)",
    # money received: a removed student's confirmed payment stays in every money total
    "app.metrics.dash:overpaid_months": "overpaid money still needs a fix or a refund",
    "app.metrics.dash:income_by_branch_month": "income",
    "app.metrics.money:payment_joined": "payment lists and totals",
    "app.metrics.money:cohort_income": "income",
    "app.metrics.money:_income_stmt": "income",
    "app.metrics.money:_discount_stmt": "discounts of confirmed payments",
    "app.metrics.reports:by_month": "income",
    "app.payments.api:_debtor_select": "debtor_where (filtered)",
    "app.payments.api:enrollment_options": "debtor_where (filtered)",
    "app.payments.api:_enrollment": "payment reads; new payments and holds check removed_at",
    "app.payments.api:_status": "reads a loaded row",
}


def _unfiltered() -> set[str]:
    found: set[str] = set()
    for path in sorted(APP.rglob("*.py")):
        src = path.read_text()
        if "Enrollment" not in src:
            continue
        module = ".".join(path.relative_to(APP.parent).with_suffix("").parts)
        for node in ast.walk(ast.parse(src)):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
            body = ast.get_source_segment(src, node) or ""
            if "Enrollment" in names and ".live()" not in body and "removed_at" not in body:
                found.add(f"{module}:{node.name}")
    return found


def test_every_enrollment_query_keeps_only_live_rows_or_is_reviewed() -> None:
    new = _unfiltered() - set(REVIEWED)
    assert not new, (
        f"reads enrollments without Enrollment.live(): {sorted(new)}. Filter the query, or add "
        "the function to REVIEWED with the reason a removed row belongs there."
    )


def test_reviewed_exceptions_are_still_there() -> None:
    stale = set(REVIEWED) - _unfiltered()
    assert not stale, f"no longer unfiltered (or gone), drop from REVIEWED: {sorted(stale)}"

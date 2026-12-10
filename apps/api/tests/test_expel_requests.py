"""An instructor expels a student of their cohort at once; a student who owes money waits for a
manager's answer (approve = «отчислен», reject = stays, with an optional reason)."""

from datetime import timedelta
from typing import Any

import httpx

from app.cohorts.status import today
from tests.conftest import SignedIn, sql
from tests.edu import C
from tests.money import enroll, pay, running_cohort
from tests.test_attendance import E

X = "/api/v1/enrollments/expel-requests"
EXPELLED = "отчислен"


async def _setup(
    admin: httpx.AsyncClient, login_as: SignedIn, *, name: str = "A", branch: str = "Душанбе"
) -> tuple[httpx.AsyncClient, dict[str, Any], str, str]:
    """An instructor, their running paid cohort, a debtor and a student who paid in full."""
    ins = await login_as(f"ins{name}", "instructor", branch=branch)
    me = (await ins.get("/api/v1/auth/me")).json()["id"]
    cohort = await running_cohort(admin, name=name, branch=branch, back=2, instructor_id=me)
    debtor = await enroll(admin, cohort, f"Должник {name}", branch=branch)
    clean = await enroll(admin, cohort, f"Чистый {name}", branch=branch)
    for month in (1, 2, 3):
        await pay(admin, clean, month=month, confirm=True)
    return ins, cohort, debtor, clean


def _row(rows: list[dict[str, Any]], eid: str) -> dict[str, Any]:
    return next(r for r in rows if r["id"] == eid)


async def _status(eid: str) -> str:
    return str((await sql("SELECT status FROM enrollment WHERE id = :i", i=eid))[0][0])


async def test_no_debt_expels_at_once(admin: httpx.AsyncClient, login_as: SignedIn) -> None:
    ins, cohort, _, clean = await _setup(admin, login_as)
    r = await ins.patch(f"{E}/{clean}", json={"status": EXPELLED})
    assert (r.status_code, r.json()["status"], r.json()["expel_requested_at"]) == (
        200,
        EXPELLED,
        None,
    )


async def test_debtor_becomes_a_pending_request_without_amounts(
    admin: httpx.AsyncClient, login_as: SignedIn
) -> None:
    ins, cohort, debtor, clean = await _setup(admin, login_as)
    r = await ins.patch(f"{E}/{debtor}", json={"status": EXPELLED})
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["status"], body["has_debt"]) == ("активный", True)
    assert body["expel_requested_at"] is not None
    assert "debt" not in body and "500" not in str(body)
    assert await _status(debtor) == "активный"
    listed = (await ins.get(f"{C}/{cohort['id']}/enrollments")).json()
    assert (_row(listed, debtor)["has_debt"], _row(listed, clean)["has_debt"]) == (True, False)
    assert all("debt" not in x for x in listed)
    again = await ins.patch(f"{E}/{debtor}", json={"status": EXPELLED})
    assert (again.status_code, again.json()["code"]) == (409, "expel_already_requested")


async def test_instructor_cannot_approve_or_reject(
    admin: httpx.AsyncClient, login_as: SignedIn
) -> None:
    ins, _, debtor, _ = await _setup(admin, login_as)
    await ins.patch(f"{E}/{debtor}", json={"status": EXPELLED})
    for action in ("approve", "reject"):
        r = await ins.post(f"{E}/{debtor}/expel-request/{action}", json={})
        assert r.status_code == 403, (action, r.text)
    assert (await ins.get(X)).status_code == 403
    assert await _status(debtor) == "активный"


async def test_manager_of_another_branch_gets_404(
    admin: httpx.AsyncClient, login_as: SignedIn
) -> None:
    ins, _, debtor, _ = await _setup(admin, login_as)
    await ins.patch(f"{E}/{debtor}", json={"status": EXPELLED})
    other = await login_as("mgr_other", "manager", branch="Истаравшан")
    for action in ("approve", "reject"):
        r = await other.post(f"{E}/{debtor}/expel-request/{action}", json={})
        assert r.status_code == 404, (action, r.text)
    assert await _status(debtor) == "активный"


async def test_approve_expels_and_clears_the_request(
    admin: httpx.AsyncClient, login_as: SignedIn
) -> None:
    ins, cohort, debtor, _ = await _setup(admin, login_as)
    await ins.patch(f"{E}/{debtor}", json={"status": EXPELLED})
    mgr = await login_as("mgr", "manager", branch="Душанбе")
    r = await mgr.post(f"{E}/{debtor}/expel-request/approve")
    assert r.status_code == 200, r.text
    assert (r.json()["status"], r.json()["expel_requested_at"]) == (EXPELLED, None)
    assert await sql(
        "SELECT status, status_manual, expel_requested_by FROM enrollment WHERE id = :i", i=debtor
    ) == [(EXPELLED, True, None)]
    assert (await mgr.get(X)).json() == []
    again = await mgr.post(f"{E}/{debtor}/expel-request/approve")
    assert (again.status_code, again.json()["code"]) == (409, "expel_not_requested")
    audit = await sql("SELECT count(*) FROM audit_log WHERE action = 'enrollment.expel_approve'")
    assert audit == [(1,)]


async def test_reject_shows_to_the_instructor_and_a_new_request_clears_it(
    admin: httpx.AsyncClient, login_as: SignedIn
) -> None:
    ins, cohort, debtor, _ = await _setup(admin, login_as)
    await ins.patch(f"{E}/{debtor}", json={"status": EXPELLED})
    mgr = await login_as("mgr", "manager", branch="Душанбе")
    r = await mgr.post(f"{E}/{debtor}/expel-request/reject", json={"reason": "  обещал оплатить "})
    assert r.status_code == 200, r.text
    assert await _status(debtor) == "активный"
    listed = (await ins.get(f"{C}/{cohort['id']}/enrollments")).json()
    row = _row(listed, debtor)
    assert row["expel_requested_at"] is None and row["expel_rejected_at"] is not None
    assert row["expel_reject_reason"] == "обещал оплатить"
    assert (await mgr.get(X)).json() == []
    # a reason over 500 characters is refused
    long = await mgr.post(f"{E}/{debtor}/expel-request/reject", json={"reason": "я" * 501})
    assert long.status_code in (409, 422)
    again = await ins.patch(f"{E}/{debtor}", json={"status": EXPELLED})
    assert again.status_code == 200, again.text
    row = _row((await ins.get(f"{C}/{cohort['id']}/enrollments")).json(), debtor)
    assert row["expel_requested_at"] is not None
    assert (row["expel_rejected_at"], row["expel_reject_reason"]) == (None, None)
    # a reject without a body reason keeps none
    r = await mgr.post(f"{E}/{debtor}/expel-request/reject", json={})
    assert (r.status_code, r.json()["expel_reject_reason"]) == (200, None)


async def test_manager_status_change_clears_the_request(
    admin: httpx.AsyncClient, login_as: SignedIn
) -> None:
    ins, _, debtor, _ = await _setup(admin, login_as)
    await ins.patch(f"{E}/{debtor}", json={"status": EXPELLED})
    r = await admin.patch(f"{E}/{debtor}", json={"status": "завершил"})
    assert r.status_code == 200, r.text
    assert (r.json()["status"], r.json()["expel_requested_at"]) == ("завершил", None)
    assert (await admin.get(X)).json() == []


async def test_list_is_scoped_by_branch_and_shows_debt_to_payment_viewers_only(
    admin: httpx.AsyncClient, login_as: SignedIn
) -> None:
    ins, cohort, debtor, _ = await _setup(admin, login_as, name="A")
    ins2, _, debtor2, _ = await _setup(admin, login_as, name="B", branch="Истаравшан")
    await ins.patch(f"{E}/{debtor}", json={"status": EXPELLED})
    await sql(
        "UPDATE enrollment SET expel_requested_at = :t WHERE id = :i",
        t=today() - timedelta(days=3),
        i=debtor,
    )
    await ins2.patch(f"{E}/{debtor2}", json={"status": EXPELLED})
    everyone = (await admin.get(X)).json()
    assert [r["id"] for r in everyone] == [debtor, debtor2]  # oldest first
    first = everyone[0]
    assert (first["cohort_code"], first["cohort_id"]) == (cohort["code"], cohort["id"])
    assert first["instructor_name"] == "User insA"
    assert float(first["debt"]) > 0
    mgr = await login_as("mgr", "manager", branch="Душанбе")
    assert [r["id"] for r in (await mgr.get(X)).json()] == [debtor]
    await sql(
        "DELETE FROM role_permission WHERE section = 'payments' "
        "AND role_id = (SELECT id FROM role WHERE code = 'manager')"
    )
    hidden = (await mgr.get(X)).json()
    assert [r["id"] for r in hidden] == [debtor] and "debt" not in hidden[0]


async def test_approve_with_a_stale_version_conflicts(
    admin: httpx.AsyncClient, login_as: SignedIn
) -> None:
    ins, _, debtor, _ = await _setup(admin, login_as)
    await ins.patch(f"{E}/{debtor}", json={"status": EXPELLED})
    r = await admin.post(f"{E}/{debtor}/expel-request/approve", headers={"X-Record-Version": "1"})
    assert (r.status_code, r.json()["code"]) == (409, "stale_version")
    assert await _status(debtor) == "активный"

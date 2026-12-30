"""«Сверка»: pending payments grouped by who entered them, confirmed in one batch."""

from decimal import Decimal
from typing import Any

import httpx

from app.permissions import MANAGER_DEFAULT
from tests.conftest import SignedIn, make_role, sql
from tests.money import P, enroll, manager_role, pay, running_cohort

R = f"{P}/reconcile"
B = f"{P}/confirm-batch"


def no_confirm() -> dict[str, str]:
    return {k: v for k, v in MANAGER_DEFAULT.items() if k != "payment_confirm"}


def group_of(data: dict[str, Any], name: str) -> dict[str, Any]:
    return next(g for g in data["groups"] if g["user_name"] == name)


def items(*payments: dict[str, Any]) -> dict[str, Any]:
    return {"items": [{"id": x["id"], "version": x["version"]} for x in payments]}


async def test_rights(admin: httpx.AsyncClient, login_as: SignedIn) -> None:
    seat = await enroll(admin, await running_cohort(admin))
    created = await pay(admin, seat)
    clerk = await login_as("clerk", await make_role("Касса", no_confirm()))
    ins = await login_as("ins", "instructor")
    for who in (clerk, ins):
        assert (await who.get(R)).status_code == 403
        r = await who.post(B, json=items(created))
        assert (r.status_code, r.json()["code"]) == (403, "forbidden")
    assert (await admin.get(f"{P}/{created['id']}")).json()["status"] == "ожидает"
    assert (await admin.get(R)).status_code == 200


async def test_groups_sums_and_scope(admin: httpx.AsyncClient, login_as: SignedIn) -> None:
    dush = await running_cohort(admin)
    istar = await running_cohort(admin, name="I", branch="Истаравшан")
    clerk_role = await make_role("Касса", no_confirm())
    anna = await login_as("anna", clerk_role, branch="Душанбе")
    bob = await login_as("bob", clerk_role, branch="Истаравшан")
    a1 = await pay(anna, await enroll(admin, dush, "Алиев"), amount=300)
    a2 = await pay(anna, await enroll(admin, dush, "Бобоев"), amount=250)
    b1 = await pay(bob, await enroll(admin, istar, "Саидов", branch="Истаравшан"), amount=500)
    await pay(admin, await enroll(admin, dush, "Готов"), confirm=True)  # confirmed: not shown
    # an imported payment has no audit entry: «Не указано»
    imported = await pay(admin, await enroll(admin, dush, "Импорт"), amount=100)
    await sql("DELETE FROM audit_log WHERE entity_id = :i", i=imported["id"])

    data = (await admin.get(R)).json()
    assert (data["count"], Decimal(data["sum"])) == (4, Decimal("1150"))
    g = group_of(data, "User anna")
    assert (g["count"], Decimal(g["sum"])) == (2, Decimal("550"))
    assert {i["id"] for i in g["items"]} == {a1["id"], a2["id"]}
    assert group_of(data, "User bob")["count"] == 1
    unknown = group_of(data, "Не указано")
    assert (unknown["user_id"], unknown["count"]) == (None, 1)
    assert data["groups"][-1]["user_name"] == "Не указано"
    item = g["items"][0]
    assert {"id", "version", "student_name", "cohort_code", "month_no", "amount"} <= item.keys()

    only_anna = (await admin.get(R, params={"created_by": str(g["user_id"])})).json()
    assert only_anna["count"] == 2
    assert (await admin.get(R, params={"paid_to": "2021-01-01"})).json()["count"] == 0

    # a branch-bound confirmer sees and confirms only their branch
    rights = {**MANAGER_DEFAULT, "payment_confirm": "change"}
    boss = await login_as("boss", await make_role("Старший", rights), branch="Душанбе")
    mine = (await boss.get(R)).json()
    assert mine["count"] == 3
    assert all(i["id"] != b1["id"] for grp in mine["groups"] for i in grp["items"])
    r = (await boss.post(B, json=items(a1, b1))).json()
    assert r["confirmed"] == [a1["id"]]
    assert r["skipped"] == [{"id": b1["id"], "reason": "not_found"}]
    assert Decimal(r["confirmed_sum"]) == Decimal("300")
    assert (await admin.get(f"{P}/{b1['id']}")).json()["status"] == "ожидает"


async def test_batch_skips_and_audit(admin: httpx.AsyncClient) -> None:
    cohort = await running_cohort(admin)
    ok = await pay(admin, await enroll(admin, cohort, "Алиев"), amount=200)
    ok2 = await pay(admin, await enroll(admin, cohort, "Каримов"), amount=300)
    stale = await pay(admin, await enroll(admin, cohort, "Бобоев"))
    r = await admin.patch(
        f"{P}/{stale['id']}",
        json={"note": "правка"},
        headers={"X-Record-Version": str(stale["version"])},
    )
    assert r.status_code == 200, r.text
    gone_seat = await enroll(admin, cohort, "Ушёл")
    gone = await pay(admin, gone_seat)
    assert (
        await admin.delete(f"/api/v1/enrollments/{gone_seat}?reason=mistake")
    ).status_code == 204
    missing = {"id": "00000000-0000-0000-0000-000000000000", "version": 1}

    # a removed enrollment's payment is not on the screen
    ids = {i["id"] for g in (await admin.get(R)).json()["groups"] for i in g["items"]}
    assert gone["id"] not in ids and ok["id"] in ids

    body = items(ok, ok2, stale, gone)
    body["items"].append(missing)
    r = await admin.post(B, json=body)
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["confirmed"] == [ok["id"], ok2["id"]]
    assert Decimal(res["confirmed_sum"]) == Decimal("500")
    assert {s["id"]: s["reason"] for s in res["skipped"]} == {
        stale["id"]: "stale_version",
        gone["id"]: "enrollment_removed",
        missing["id"]: "not_found",
    }
    for x in (ok, ok2):
        got = (await admin.get(f"{P}/{x['id']}")).json()
        assert (got["status"], got["confirmed_by_name"]) == ("подтверждено", "User root")
        rows = await sql(
            "SELECT count(*) FROM audit_log WHERE action = 'payment.confirm' AND entity_id = :i",
            i=x["id"],
        )
        assert rows == [(1,)]
    assert (await admin.get(f"{P}/{stale['id']}")).json()["status"] == "ожидает"

    # the same batch again: nothing to do, nothing written
    again = (await admin.post(B, json=items(ok, ok2))).json()
    assert again["confirmed"] == []
    assert again["skipped"] == [
        {"id": ok["id"], "reason": "already_confirmed"},
        {"id": ok2["id"], "reason": "already_confirmed"},
    ]
    assert Decimal(again["confirmed_sum"]) == 0
    assert await sql("SELECT count(*) FROM audit_log WHERE action = 'payment.confirm'") == [(2,)]
    remaining = (await admin.get(R)).json()
    assert [i["id"] for g in remaining["groups"] for i in g["items"]] == [stale["id"]]


async def test_batch_limits(admin: httpx.AsyncClient, login_as: SignedIn) -> None:
    assert (await admin.post(B, json={"items": []})).status_code == 422
    many = [{"id": "00000000-0000-0000-0000-000000000000", "version": 1}] * 501
    assert (await admin.post(B, json={"items": many})).status_code == 422
    manager = await login_as("m", await manager_role())
    assert (await manager.get(R)).status_code == 200  # the starting manager role still confirms

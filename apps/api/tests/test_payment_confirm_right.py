"""The right to confirm / unconfirm a payment (`payment_confirm`), apart from `payments`."""

import asyncio
import uuid

import httpx
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.permissions import MANAGER_DEFAULT
from tests.conftest import SERVER_URL, TEST_DB, SignedIn, make_role
from tests.money import P, enroll, pay, running_cohort, today


async def test_without_the_right_no_confirm_and_no_unconfirm(
    admin: httpx.AsyncClient, login_as: SignedIn
) -> None:
    rights = {k: v for k, v in MANAGER_DEFAULT.items() if k != "payment_confirm"}
    clerk = await login_as("clerk", await make_role("Касса", dict(rights)))
    cohort = await running_cohort(admin)
    seat = await enroll(admin, cohort)

    # a create is always pending, whoever makes it; a sent status is refused
    created = await pay(clerk, seat)
    assert created["status"] == "ожидает"
    sneaky = {
        "idempotency_key": str(uuid.uuid4()),
        "enrollment_id": seat,
        "month_no": 2,
        "amount": "500",
        "method": "alif",
        "paid_at": today().isoformat(),
        "status": "подтверждено",
    }
    assert (await clerk.post(P, json=sneaky)).status_code == 422
    r = await clerk.post(f"{P}/{created['id']}/confirm")
    assert (r.status_code, r.json()["code"]) == (403, "forbidden")

    confirmed = (await admin.post(f"{P}/{created['id']}/confirm")).json()
    assert confirmed["status"] == "подтверждено"
    r = await clerk.post(f"{P}/{created['id']}/unconfirm")
    assert (r.status_code, r.json()["code"]) == (403, "forbidden")
    assert (await admin.get(f"{P}/{created['id']}")).json()["status"] == "подтверждено"


async def test_view_of_the_right_is_not_enough(
    admin: httpx.AsyncClient, login_as: SignedIn
) -> None:
    rights = {**MANAGER_DEFAULT, "payment_confirm": "view"}
    clerk = await login_as("clerk", await make_role("Касса", dict(rights)))
    seat = await enroll(admin, await running_cohort(admin))
    created = await pay(clerk, seat)
    assert (await clerk.post(f"{P}/{created['id']}/confirm")).status_code == 403


async def test_with_the_right_and_as_superadmin(
    admin: httpx.AsyncClient, login_as: SignedIn
) -> None:
    rights = {"payments": "change", "payment_confirm": "change"}
    cashier = await login_as("cashier", await make_role("Бухгалтер", rights))
    seat = await enroll(admin, await running_cohort(admin))
    created = await pay(admin, seat)
    for who in (cashier, admin):
        r = await who.post(f"{P}/{created['id']}/confirm")
        assert (r.status_code, r.json()["status"]) == (200, "подтверждено"), r.text
        r = await who.post(f"{P}/{created['id']}/unconfirm")
        assert (r.status_code, r.json()["status"]) == (200, "ожидает"), r.text


async def test_the_right_alone_gives_no_access_to_payments(
    admin: httpx.AsyncClient, login_as: SignedIn
) -> None:
    rights = {"payments": "view", "payment_confirm": "change"}
    viewer = await login_as("v", await make_role("Смотрит", rights))
    seat = await enroll(admin, await running_cohort(admin))
    created = await pay(admin, seat)
    assert (await viewer.post(f"{P}/{created['id']}/confirm")).status_code == 403


async def test_migration_0043_gives_the_right_to_payment_writers_and_goes_back() -> None:
    cfg = Config("alembic.ini")
    name = f"{TEST_DB}_mig_pc"
    url = SERVER_URL.set(database=name)
    server = create_async_engine(SERVER_URL.set(database="postgres"), isolation_level="AUTOCOMMIT")
    async with server.connect() as conn:
        await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        await conn.execute(text(f'CREATE DATABASE "{name}"'))
    cfg.set_main_option("sqlalchemy.url", url.render_as_string(hide_password=False))
    engine = create_async_engine(url)

    async def holders() -> set[str]:
        async with engine.connect() as conn:
            rows = await conn.execute(
                text(
                    "SELECT r.name FROM role r JOIN role_permission rp ON rp.role_id = r.id "
                    "WHERE rp.section = 'payment_confirm' AND rp.level = 'change'"
                )
            )
            return set(rows.scalars())

    try:
        await asyncio.to_thread(command.upgrade, cfg, "0042")
        async with engine.begin() as conn:
            for role, level in (("Пишет", "change"), ("Читает", "view")):
                await conn.execute(
                    text(
                        "WITH r AS (INSERT INTO role (name) VALUES (:n) RETURNING id) "
                        "INSERT INTO role_permission SELECT id, 'payments', :l FROM r"
                    ),
                    {"n": role, "l": level},
                )
        await asyncio.to_thread(command.upgrade, cfg, "head")
        got = await holders()
        assert "Пишет" in got and "Читает" not in got
        await asyncio.to_thread(command.downgrade, cfg, "0042")
        assert await holders() == set()
        await asyncio.to_thread(command.upgrade, cfg, "head")
        assert "Пишет" in await holders()
    finally:
        await engine.dispose()
        async with server.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        await server.dispose()

"""Tests run against a fresh database `TEST_DB_NAME` (default `ilmhona_test`) on the Postgres
that DATABASE_URL points to (compose.yaml, CI service). Never the dev database."""

import asyncio
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from typing import Any

import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

TEST_DB = os.environ.get("TEST_DB_NAME", "ilmhona_test")
SERVER_URL = make_url(
    os.environ.get("DATABASE_URL", "postgresql+asyncpg://ilm@localhost:55433/ilmhona")
)
TEST_URL = SERVER_URL.set(database=TEST_DB)
# Point the app itself at the test database before anything imports its settings or engine.
os.environ["DATABASE_URL"] = TEST_URL.render_as_string(hide_password=False)
os.environ["ENV"] = "test"
os.environ["JWT_SECRET"] = "test-secret-test-secret-test-secret-123"

from app.core.db import sessionmaker  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.main import app  # noqa: E402
from app.models import AppUser, Branch, Role  # noqa: E402

PASSWORD = "Passw0rd!x"


async def _recreate_database() -> None:
    admin = create_async_engine(SERVER_URL.set(database="postgres"), isolation_level="AUTOCOMMIT")
    async with admin.connect() as conn:
        await conn.execute(text(f'DROP DATABASE IF EXISTS "{TEST_DB}" WITH (FORCE)'))
        await conn.execute(text(f'CREATE DATABASE "{TEST_DB}"'))
    await admin.dispose()


@pytest.fixture(scope="session", autouse=True)
def migrated_database() -> None:
    # Sync fixture: alembic's env.py calls asyncio.run, which needs no running loop.
    asyncio.run(_recreate_database())
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", TEST_URL.render_as_string(hide_password=False))
    command.upgrade(cfg, "head")


@pytest.fixture(autouse=True)
def clock() -> Iterator[Callable[[str], None]]:
    """`clock("08:00")` pins «now» to that Dushanbe wall-clock time of today's Dushanbe date;
    released after the test. FREEZE_AT=HH:MM runs the whole suite at that time of day (to hunt
    tests that only pass at some hours)."""
    from datetime import datetime

    from app.core import clock as app_clock

    def freeze(hhmm: str) -> None:
        h, m = map(int, hhmm.split(":"))
        day = datetime.now(app_clock.TZ).date()
        app_clock.freeze(datetime(day.year, day.month, day.day, h, m, tzinfo=app_clock.TZ))

    if os.environ.get("FREEZE_AT"):
        freeze(os.environ["FREEZE_AT"])
    yield freeze
    app_clock.freeze(None)


STANDARD_SQL = """
WITH s AS (INSERT INTO grading_scheme (cohort_id) VALUES (NULL) RETURNING id)
INSERT INTO grading_category (scheme_id, key, name, weight, kind, position)
SELECT s.id, c.key, c.name, c.weight, c.kind, c.position FROM s, (VALUES
  ('attendance', 'Посещаемость', 20, 'attendance', 0),
  ('homework', 'Домашние задания', 40, 'manual', 1),
  ('final', 'Финал', 40, 'manual', 2)) AS c (key, name, weight, kind, position)
"""


@pytest.fixture(autouse=True)
async def clean(migrated_database: None) -> None:
    """Every test starts with the seeded branches and system roles only."""
    async with sessionmaker() as db:
        for sql in (
            "DELETE FROM certificate",
            "DELETE FROM cert_template_rule",
            "DELETE FROM cert_template",
            "DELETE FROM cert_asset",
            "UPDATE cert_settings SET director_name = 'Озодамо Фаромуз',"
            " director_title = 'Директор ОО Илмхона', director_name_en = 'Ozodamo Faromuz',"
            " director_title_en = 'CEO Ilmhona', director_name_tg = '', director_title_tg = '',"
            " verify_base_url = NULL, allow_non_graduate = false, updated_by = NULL",
            "UPDATE academy_settings SET stale_days = 60, stale_auto_close = false, updated_by = NULL",
            "DELETE FROM note",
            "DELETE FROM goal",
            "UPDATE academy_goal SET text = '', updated_by = NULL",
            "DELETE FROM employment",
            "DELETE FROM lead",
            "DELETE FROM campaign",
            "DELETE FROM instructor_payout",
            "DELETE FROM payment",
            "DELETE FROM attendance",
            "DELETE FROM grade",
            "DELETE FROM lesson",
            "DELETE FROM enrollment",
            "DELETE FROM cohort_donor",
            "DELETE FROM cohort",
            # every test starts from G-001
            "ALTER SEQUENCE cohort_code_seq RESTART",
            "DELETE FROM donor",
            "DELETE FROM student",
            "DELETE FROM course",
            "DELETE FROM room",
            "DELETE FROM audit_log",
            "DELETE FROM refresh_token",
            "DELETE FROM login_attempt",
            "DELETE FROM login_ip_attempt",
            "DELETE FROM password_reset_request",
            "DELETE FROM app_user",
            "DELETE FROM role WHERE code IS NULL",
            # the academy grading standard back to the default of migration 0017
            "DELETE FROM grading_scheme",
            "DELETE FROM grading_key WHERE key NOT IN ('attendance', 'homework', 'final')",
            STANDARD_SQL,
        ):
            await db.execute(text(sql))
        await db.commit()


Client = httpx.AsyncClient


TABLES = {
    "users": "app_user",
    "roles": "role",
    "rooms": "room",
    "courses": "course",
    "cohorts": "cohort",
    "students": "student",
    "lessons": "lesson",
    "enrollments": "enrollment",
    "payments": "payment",
    "payouts": "instructor_payout",
    "instructors": "app_user",
    "leads": "lead",
    "campaigns": "campaign",
    "employment": "employment",
    "cert-templates": "cert_template",
    "donors": "donor",
}


class Browser(httpx.AsyncClient):
    """A browser. Like the web app, `patch` / `put` send the version of the record as it is now
    in `X-Record-Version` (#25), unless the test passes its own `headers={"X-Record-Version": ...}` or
    `no_version=True`: tests of the conflict itself set the header by hand."""

    async def _with_version(self, url: str, kw: dict[str, Any]) -> None:
        headers = dict(kw.get("headers") or {})
        if kw.pop("no_version", False) or "X-Record-Version" in headers:
            return
        parts = url.split("?")[0].rstrip("/").split("/")
        if parts[-1] == "grade":
            rows = await sql("SELECT version FROM grade WHERE enrollment_id = :i", i=parts[-2])
            kw["headers"] = {**headers, "X-Record-Version": str(rows[0][0] if rows else 1)}
            return
        if parts[-1] == "standard" and parts[-2] == "grading":
            rows = await sql("SELECT version FROM grading_scheme WHERE cohort_id IS NULL")
            kw["headers"] = {**headers, "X-Record-Version": str(rows[0][0])}
            return
        if parts[-1] == "grading":  # a cohort's own scheme; none yet = 0
            rows = await sql("SELECT version FROM grading_scheme WHERE cohort_id = :i", i=parts[-2])
            kw["headers"] = {**headers, "X-Record-Version": str(rows[0][0] if rows else 0)}
            return
        if parts[-2] == "attendance":  # a cell has no version: last write wins
            return
        if parts[-1] in (
            "review",
            "funding",
            "enrolled-on",
        ):  # /enrollments/<id>/… edits the enrollment row
            rows = await sql("SELECT version FROM enrollment WHERE id = :i", i=parts[-2])
            kw["headers"] = {**headers, "X-Record-Version": str(rows[0][0] if rows else 1)}
            return
        if parts[-1] == "rate":  # /salaries/cohorts/<id>/rate edits the cohort row
            rows = await sql("SELECT version FROM cohort WHERE id = :i", i=parts[-2])
            kw["headers"] = {**headers, "X-Record-Version": str(rows[0][0] if rows else 1)}
            return
        if parts[-1] == "cert-settings":
            rows = await sql("SELECT version FROM cert_settings")
            kw["headers"] = {**headers, "X-Record-Version": str(rows[0][0])}
            return
        if parts[-1] == "me":
            version = (await self.get(url)).json()["version"]
        else:
            rows = await sql(f"SELECT version FROM {TABLES[parts[-2]]} WHERE id = :i", i=parts[-1])
            version = rows[0][0] if rows else 1
        kw["headers"] = {**headers, "X-Record-Version": str(version)}

    async def post(self, url: Any, **kw: Any) -> httpx.Response:
        parts = str(url).split("?")[0].rstrip("/").split("/")
        if parts[-1] in ("confirm", "unconfirm") and parts[-3] == "payments":
            headers = dict(kw.get("headers") or {})
            if not kw.pop("no_version", False) and "X-Record-Version" not in headers:
                rows = await sql("SELECT version FROM payment WHERE id = :i", i=parts[-2])
                kw["headers"] = {**headers, "X-Record-Version": str(rows[0][0] if rows else 1)}
        if parts[-1] in ("approve", "reject") and parts[-2] == "expel-request":
            headers = dict(kw.get("headers") or {})
            if not kw.pop("no_version", False) and "X-Record-Version" not in headers:
                rows = await sql("SELECT version FROM enrollment WHERE id = :i", i=parts[-3])
                kw["headers"] = {**headers, "X-Record-Version": str(rows[0][0] if rows else 1)}
        return await super().post(url, **kw)

    async def patch(self, url: Any, **kw: Any) -> httpx.Response:
        await self._with_version(str(url), kw)
        return await super().patch(url, **kw)

    async def put(self, url: Any, **kw: Any) -> httpx.Response:
        await self._with_version(str(url), kw)
        return await super().put(url, **kw)


def make_client(ip: str = "127.0.0.1") -> httpx.AsyncClient:
    """A browser: its own cookie jar; the CSRF header is set like the web app does. `ip` is the
    direct peer the API sees; without a proxy secret `client_ip` uses it (behind the proxy the API
    uses the X-Client-IP header the web proxy sets instead)."""
    return Browser(
        transport=httpx.ASGITransport(app=app, client=(ip, 5000)),
        base_url="http://test",
        headers={"X-Requested-With": "ilm"},
    )


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with make_client() as c:
        yield c


@pytest.fixture
async def browser() -> AsyncIterator[Callable[[], httpx.AsyncClient]]:
    """Factory for more than one signed-in user in a test."""
    opened: list[httpx.AsyncClient] = []

    def new() -> httpx.AsyncClient:
        c = make_client()
        opened.append(c)
        return c

    yield new
    for c in opened:
        await c.aclose()


async def branch_id(name: str) -> uuid.UUID:
    async with sessionmaker() as db:
        return (
            await db.execute(text("SELECT id FROM branch WHERE name = :n"), {"n": name})
        ).scalar_one()


async def role_id(code: str) -> uuid.UUID:
    async with sessionmaker() as db:
        return (
            await db.execute(text("SELECT id FROM role WHERE code = :c"), {"c": code})
        ).scalar_one()


async def make_role(name: str, permissions: dict[str, str]) -> uuid.UUID:
    async with sessionmaker() as db:
        rid = (
            await db.execute(text("INSERT INTO role (name) VALUES (:n) RETURNING id"), {"n": name})
        ).scalar_one()
        for section, level in permissions.items():
            await db.execute(
                text("INSERT INTO role_permission VALUES (:r, :s, :l)"),
                {"r": rid, "s": section, "l": level},
            )
        await db.commit()
        return rid  # type: ignore[no-any-return]


async def make_user(
    login: str,
    role: uuid.UUID | str,
    *,
    branch: str | None = None,
    password: str = PASSWORD,
    must_change: bool = False,
    active: bool = True,
    phone: str | None = None,
    teaches: bool | None = None,
) -> uuid.UUID:
    rid = await role_id(role) if isinstance(role, str) else role
    if teaches is None:  # the instructor role teaches by default, like the migration does
        teaches = rid == await role_id("instructor")
    async with sessionmaker() as db:
        user = AppUser(
            login=login,
            full_name=f"User {login}",
            phone=phone,
            branch_id=await branch_id(branch) if branch else None,
            role_id=rid,
            is_active=active,
            password_hash=hash_password(password),
            must_change_password=must_change,
            teaches=teaches,
        )
        db.add(user)
        await db.commit()
        return user.id


async def sign_in(c: httpx.AsyncClient, login: str, password: str = PASSWORD) -> dict[str, Any]:
    r = await c.post("/api/v1/auth/login", json={"login": login, "password": password})
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


SignedIn = Callable[..., Awaitable[httpx.AsyncClient]]


@pytest.fixture
async def login_as(browser: Callable[[], httpx.AsyncClient]) -> SignedIn:
    """`await login_as("anna", "manager", branch="Душанбе")` -> a client signed in as them."""

    async def go(login: str, role: uuid.UUID | str, **kwargs: Any) -> httpx.AsyncClient:
        await make_user(login, role, **kwargs)
        c = browser()
        await sign_in(c, login)
        return c

    return go


@pytest.fixture
async def admin(login_as: SignedIn) -> httpx.AsyncClient:
    return await login_as("root", "superadmin")


async def sql(query: str, **params: Any) -> Any:
    async with sessionmaker() as db:
        result = await db.execute(text(query), params)
        await db.commit()
        return result.all() if result.returns_rows else None


_ = (Branch, Role)

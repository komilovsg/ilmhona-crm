"""Regressions of the security audit: who may decide payment, delete a user, change the
director's images, reset a password, and guess the current password."""

import io
import zipfile

import httpx
import pytest

from app.attendance import journal
from tests.certs import make_template
from tests.conftest import PASSWORD, SignedIn, make_role, make_user, sql
from tests.edu import C
from tests.test_attendance import NEW, past_cohort
from tests.test_cert_settings import URL, files, photo
from tests.test_certificate_bulk import post, sheet

A = "/api/v1/auth"
U = "/api/v1/users"


@pytest.mark.parametrize(
    "extra", [{"not_paying": True}, {"donor_id": "00000000-0000-0000-0000-000000000001"}]
)
async def test_instructor_cannot_decide_who_pays(
    admin: httpx.AsyncClient, login_as: SignedIn, extra: dict[str, object]
) -> None:
    ins = await login_as("ins", "instructor", branch="Душанбе")
    me = (await ins.get(f"{A}/me")).json()["id"]
    cohort, _ = await past_cohort(admin, name="A", instructor_id=me)
    r = await ins.post(f"{C}/{cohort['id']}/enrollments", json={**NEW, **extra})
    assert (r.status_code, r.json()["code"]) == (403, "forbidden")
    assert (await sql("SELECT count(*) FROM enrollment"))[0][0] == 0


async def test_user_with_history_is_not_hard_deleted(
    admin: httpx.AsyncClient, login_as: SignedIn
) -> None:
    await login_as("worked", "manager")  # the sign-in is an audit entry of theirs
    (uid,) = (await sql("SELECT id FROM app_user WHERE login = 'worked'"))[0]
    r = await admin.delete(f"{U}/{uid}")
    assert (r.status_code, r.json()["code"]) == (409, "user_in_use")
    assert (await sql("SELECT count(*) FROM audit_log WHERE user_id = :u", u=uid))[0][0] == 1
    assert (await admin.post(f"{U}/{uid}/deactivate")).status_code == 200
    await make_user("idle", "manager")
    idle_id = (await sql("SELECT id FROM app_user WHERE login = 'idle'"))[0][0]
    assert (await admin.delete(f"{U}/{idle_id}")).status_code == 204


async def test_bulk_list_is_checked_for_a_zip_bomb(
    admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    tid = await make_template()
    branch = str((await sql("SELECT id FROM branch LIMIT 1"))[0][0])
    out = io.BytesIO(sheet(["Иванов Иван"]))
    with zipfile.ZipFile(out, "a", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/bomb.bin", b"0" * 200_000)
    monkeypatch.setattr(journal, "MAX_UNZIPPED", 100_000)
    r = await post(admin, "preview", out.getvalue(), tid, branch_id=branch)
    assert (r.status_code, r.json()["code"]) == (422, "cert_bulk_file")


async def test_director_images_are_the_superadmins(
    admin: httpx.AsyncClient, login_as: SignedIn
) -> None:
    editor = await login_as("ed", await make_role("Шаблоны", {"cert_templates": "change"}))
    for kind in ("signature", "seal"):
        r = await editor.post(f"{URL}/{kind}", files=files(photo()))
        assert (r.status_code, r.json()["code"]) == (403, "forbidden")
        assert (await editor.delete(f"{URL}/{kind}")).status_code == 403
        assert (await admin.delete(f"{URL}/{kind}")).status_code == 200


async def test_only_a_superadmin_resets_a_user_manager(
    admin: httpx.AsyncClient, login_as: SignedIn
) -> None:
    hr = await make_role("Кадры", {"users": "change"})
    boss = await login_as("hr1", hr)
    await login_as("hr2", hr)
    await make_user("plain", await make_role("Пусто", {}))
    ids = dict((login, i) for login, i in await sql("SELECT login, id FROM app_user"))
    r = await boss.post(f"{U}/{ids['hr2']}/reset-password")
    assert (r.status_code, r.json()["code"]) == (403, "forbidden")
    assert (await boss.post(f"{U}/{ids['plain']}/reset-password")).status_code == 200
    # nor by way of another role, nor switched off or on
    plain_role = str((await sql("SELECT role_id FROM app_user WHERE login = 'plain'"))[0][0])
    for call in (
        boss.patch(f"{U}/{ids['hr2']}", json={"role_id": plain_role}),
        boss.post(f"{U}/{ids['hr2']}/deactivate"),
        boss.post(f"{U}/{ids['hr2']}/activate"),
    ):
        r = await call
        assert (r.status_code, r.json()["code"]) == (403, "forbidden")
    (row,) = await sql("SELECT role_id, is_active FROM app_user WHERE id = :i", i=ids["hr2"])
    assert (row[0], row[1]) == (hr, True)
    assert (await admin.post(f"{U}/{ids['hr2']}/reset-password")).status_code == 200


async def test_wrong_current_password_locks_like_a_login(login_as: SignedIn) -> None:
    c = await login_as("anna", "manager")
    body = {"current_password": "wrong-one-1!", "new_password": "Brand-new-1"}
    for _ in range(5):
        r = await c.post(f"{A}/change-password", json=body)
        assert r.json()["code"] == "wrong_password"
    r = await c.post(f"{A}/change-password", json={**body, "current_password": PASSWORD})
    assert (r.status_code, r.json()["code"]) == (429, "too_many_attempts")
    assert (await sql("SELECT count(*) FROM audit_log WHERE action = 'auth.locked'"))[0][0] == 1

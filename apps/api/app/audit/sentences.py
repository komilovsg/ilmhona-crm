"""The audit log in Russian: every entry becomes one readable sentence, here and only here.

    «Каримов Курбон: изменён студент Алиев Алишер — телефон +992900000001 → +992930000002»
    «Каримов Курбон: создан поток G-012» · «Каримов Курбон — вход в систему»

The wording is gender-neutral: the actor is never the subject of a verb («вошёл», «изменила»),
the verb is a passive participle that agrees with the object («создан поток», «создана роль»).
    «Неудачная попытка входа для логина ali» · «Логин ali заблокирован на 15 минут»

`sentence()` is pure: ids in the diff are turned into names through the `names` map the caller
resolves in one batch. A new audited action needs a row in `ACTIONS` (an unknown action still
reads as «Курбон: <action>»), a new field a row in `FIELDS`.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Dushanbe")
MAX_FIELDS = 4

# audit filter «section» -> the entities it covers; `auth` is by action (sign-ins, lockouts)
SECTION_ENTITIES: dict[str, tuple[str, ...]] = {
    "students": ("student",),
    "cohorts": (
        "cohort",
        "lesson",
        "enrollment",
        "grading_scheme",
        "cohort_analytics",
        "academy_settings",
    ),
    "rooms": ("room", "course"),
    "users": ("app_user", "role"),
    "payments": ("payment", "debt_followup"),
    "instructors": ("instructor_payout",),
    "leads": ("lead",),
    "marketing": ("campaign",),
    "graduates": ("employment", "graduate", "graduate_course"),
    "cert_templates": ("cert_template", "cert_settings", "cert_asset", "cert_template_rule"),
    "certificates": ("certificate",),
    "master_list": ("master_list",),
    "dashboard": ("dashboard_month", "academy_goal", "goal"),
    "donors": ("donor", "donor_report"),
}
AUTH_LABEL = "Вход в систему"


def section_of(entity: str, action: str) -> str | None:
    if action.startswith("auth."):
        return "auth"
    for section, entities in SECTION_ENTITIES.items():
        if entity in entities:
            return section
    return None


# action -> (passive verb agreeing with the object, object): «Курбон: <verb> <object> <label>»
ACTIONS: dict[str, tuple[str, str]] = {
    "demo.seed": ("загружены", "демо-данные"),
    "demo.wipe": ("удалены", "демо-данные"),
    "student.create": ("создан", "студент"),
    "student.update": ("изменён", "студент"),
    "student.delete": ("удалён", "студент"),
    "cohort.create": ("создан", "поток"),
    "cohort.update": ("изменён", "поток"),
    "cohort.delete": ("удалён", "поток"),
    "cohort.cancel": ("отменён", "поток"),
    "cohort.restore": ("восстановлен", "поток"),
    "room.create": ("создана", "аудитория"),
    "room.update": ("изменена", "аудитория"),
    "room.delete": ("удалена", "аудитория"),
    "room.archive": ("перенесена в архив", "аудитория"),
    "room.unarchive": ("возвращена из архива", "аудитория"),
    "course.create": ("создан", "курс"),
    "course.update": ("изменён", "курс"),
    "course.delete": ("удалён", "курс"),
    "course.merge": ("объединён", "курс"),
    "user.create": ("создан", "пользователь"),
    "user.update": ("изменён", "пользователь"),
    "user.merge": ("объединён", "пользователь"),
    "user.delete": ("удалён", "пользователь"),
    "user.activate": ("активирован", "пользователь"),
    "user.reset_password": ("сброшен", "пароль пользователя"),
    "user.deactivate": ("заблокирован", "пользователь"),
    "user.session_end": ("завершён сеанс", "пользователя"),
    "user.reset_rejected": ("отклонён запрос на сброс пароля", "пользователя"),
    "role.create": ("создана", "роль"),
    "role.update": ("изменена", "роль"),
    "role.delete": ("удалена", "роль"),
    "lesson.create": ("добавлен", "урок потока"),
    "lesson.move": ("перенесён", "урок потока"),
    "lesson.cancel": ("отменён", "урок потока"),
    "payment.create": ("создана", "оплата"),
    "payment.update": ("изменена", "оплата"),
    "payment.delete": ("удалена", "оплата"),
    "payment.confirm": ("подтверждена", "оплата"),
    "payment.unconfirm": ("снято подтверждение", "оплаты"),
    "payout.create": ("отмечена", "выплата"),
    "payout.update": ("изменена", "выплата"),
    "payout.delete": ("удалена", "выплата"),
    "lead.create": ("создан", "лид"),
    "lead.update": ("изменён", "лид"),
    "lead.delete": ("удалён", "лид"),
    "campaign.create": ("создана", "кампания"),
    "campaign.update": ("изменена", "кампания"),
    "campaign.delete": ("удалена", "кампания"),
    "cert_template.publish": ("опубликован", "шаблон сертификата"),
    "cert_template.create": ("создан", "шаблон сертификата"),
    "cert_template.update": ("изменён", "шаблон сертификата"),
    "cert_template.draft_update": ("изменён", "черновик шаблона"),
    "cert_template.publish_version": ("опубликована", "версия шаблона"),
    "cert_template.restore": ("восстановлен", "черновик шаблона"),
    "cert_asset.upload": ("загружено", "изображение для сертификатов"),
    "cert_template_rule.replace": ("изменены", "правила выбора шаблона сертификата"),
    "cert_settings.update": ("изменены", "настройки сертификатов"),
    "academy_settings.update": ("изменены", "настройки академии"),
    "cohort.auto_close": ("закрыт автоматически", "поток"),
    "certificate.issue": ("выдан", "сертификат"),
    "certificate.reissue": ("перевыпущен", "сертификат"),
    "certificate.revoke": ("отозван", "сертификат"),
    "certificate.pdf": ("скачан", "сертификат"),
    "certificate.bulk_issue": ("выданы", "сертификаты из Excel"),
    "certificate.bulk_zip": ("скачан", "архив сертификатов"),
    "cert_settings.signature_upload": ("загружена", "подпись директора"),
    "cert_settings.signature_delete": ("удалена", "подпись директора"),
    "cert_settings.seal_upload": ("загружена", "печать"),
    "cert_settings.seal_delete": ("удалена", "печать"),
    "instructor.signature_upload": ("загружена", "подпись инструктора"),
    "instructor.signature_delete": ("удалена", "подпись инструктора"),
    "employment.create": ("добавлено", "трудоустройство"),
    "employment.update": ("изменено", "трудоустройство"),
    "employment.delete": ("удалено", "трудоустройство"),
    "goal.create": ("создана", "цель"),
    "goal.update": ("изменена", "цель"),
    "goal.archive": ("архивирована", "цель"),
    "goal.unarchive": ("возвращена из архива", "цель"),
    # the text of a note is private: its audit entries carry no diff
    "note.create": ("добавлена", "заметка"),
    "note.update": ("изменена", "заметка"),
    "note.delete": ("удалена", "заметка"),
    "dashboard_pref.update": ("изменены", "настройки дашборда"),
    "dashboard_pref.reset": ("сброшены", "настройки дашборда"),
    "donor.create": ("добавлен", "донор"),
    "donor.update": ("изменён", "донор"),
    "donor.archive": ("перенесён в архив", "донор"),
    "donor.unarchive": ("возвращён из архива", "донор"),
}
CERT_IMAGE_SENTENCES = {
    "cert_settings.signature_upload": "загружена подпись директора",
    "cert_settings.signature_delete": "удалена подпись директора",
    "cert_settings.seal_upload": "загружена печать для сертификатов",
    "cert_settings.seal_delete": "удалена печать для сертификатов",
}
# grading schemes: «Курбон: изменена шкала оценок потока G-012 — баллы: Посещаемость 20, … → …»
GRADING = {
    "grading.standard_update": "{who}: изменён стандарт оценок академии",
    "grading.cohort_update": "{who}: изменена шкала оценок потока {lab}",
    "grading.cohort_reset": "{who}: потоку {lab} возвращён стандарт оценок академии",
}
# creations that also read their values: «создана оплата … — сумма 500 TJS, способ alif»
WITH_VALUES = {"payment.create", "payout.create"}

# table (the `entity` of an `export` entry) -> Russian name
TABLES: dict[str, str] = {
    "app_user": "пользователи",
    "role": "роли и права",
    "audit_log": "журнал",
    "room": "аудитории",
    "course": "курсы",
    "lesson": "расписание",
    "cohort": "потоки",
    "enrollment": "студенты потока",
    "student": "студенты",
    "payment": "оплаты",
    "debtor": "должники",
    "payment_by_cohort": "оплаты по потокам",
    "salary": "график выплат",
    "instructor_payout": "выплаты",
    "instructor": "инструкторы",
    "lead": "лиды",
    "campaign": "кампании",
    "master_list": "мастер-лист",
    "graduate": "выпускники",
    "graduate_course": "выпускники по курсам",
    "employment": "трудоустройство",
    "dashboard_month": "дашборд по месяцам",
    "grade": "оценки потока",
    "cohort_analytics": "аналитика потока",
    "grading_scheme": "шкала оценок",
    "today": "сегодня и не заполнено",
    "student_card": "карточка студента",
    "reset_request": "запросы пароля",
    "academy_goal": "цель академии",
    "goal": "цели",
    "note": "заметки",
    "donor": "доноры",
    "donor_report": "отчёт по донорам",
}
FILTERS = {
    "q": "поиск",
    "section": "раздел",
    "date_from": "с",
    "date_to": "по",
    "since": "с",
    "until": "по",
    "user_id": "пользователь",
    "is_active": "активен",
    "cohort": "поток",
    "closing": "скоро закроется",
    "entity": "объект",
    "entity_id": "ID объекта",
    "action": "действие",
    "status": "статус",
    "method": "способ",
    "month": "месяц",
    "period": "период",
    "instructor_id": "инструктор",
    "student": "студент",
    "donor": "донор",
    "donor_id": "донор",
}
MONEY = {
    "default_price_month",
    "price_month",
    "amount",
    "default_rate",
    "instructor_rate",
    "budget",
    "discount_amount",
}

FIELDS: dict[str, str] = {
    "login": "логин",
    "full_name": "ФИО",
    "phone": "телефон",
    "email": "email",
    "gender": "пол",
    "branch_id": "филиал",
    "role_id": "роль",
    "teaches": "Ведёт занятия",
    "is_active": "активен",
    "name": "название",
    "lang": "язык",
    "capacity": "вместимость",
    "direction": "направление",
    "default_price_month": "цена в месяц",
    "duration_months": "длительность, мес.",
    "format": "формат",
    "code": "код",
    "course_id": "курс",
    "instructor_id": "инструктор",
    "room_id": "аудитория",
    "lessons_moved": "будущих уроков перенесено",
    "start_date": "начало",
    "end_date": "окончание",
    "weekdays": "дни недели",
    "start_time": "время начала",
    "end_time": "время окончания",
    "price_month": "цена в месяц",
    "billing_months": "месяцев к оплате",
    "status": "статус",
    "date": "дата",
    "start": "начало",
    "end": "конец",
    "cancelled": "отменён",
    "expires_at": "временный пароль до",
    "lessons": "уроки",
    "homework": "Д/З",
    "final": "финал",
    "month_no": "месяц",
    "amount": "сумма",
    "method": "способ",
    "paid_at": "дата оплаты",
    "note": "заметка",
    "discount_percent": "скидка, %",
    "discount_amount": "скидка",
    "default_rate": "ставка по умолчанию",
    "instructor_rate": "ставка инструктора",
    "source": "источник",
    "campaign_id": "кампания",
    "call_status": "статус звонка",
    "next_contact_at": "перезвонить",
    "refusal_reason": "причина отказа",
    "comment": "комментарий",
    "needs_review": "нужна проверка",
    "budget": "бюджет",
    "platform": "платформа",
    "organization": "организация",
    "position": "должность",
    "employed_at": "дата трудоустройства",
    "reason": "причина",
    "title": "название",
    "metric": "показатель",
    "target": "план",
    "deadline": "срок",
    "archived": "в архиве",
    "baseline": "старт",
    "categories": "баллы",
    "pass_score": "проходной балл",
    "target_retention": "цель по удержанию, %",
    "target_attendance": "цель по посещаемости, %",
    "target_pass_rate": "цель по проходным, %",
    "funding": "финансирование",
    "donors": "доноры",
    "donor": "донор",
    "donors_assigned": "студентов передано донору",
    "not_paying": "бесплатно",
    "discount": "скидка, %",
    "discount_note": "причина скидки",
    "pays_from": "платит с",
}
REFS = {"branch_id", "role_id", "instructor_id", "room_id", "course_id", "user_id", "campaign_id"}
DAYS = {1: "Пн", 2: "Вт", 3: "Ср", 4: "Чт", 5: "Пт", 6: "Сб", 7: "Вс"}
VALUES = {
    "male": "мужской",
    "female": "женский",
    "offline": "очно",
    "online": "онлайн",
    "view": "просмотр",
    "change": "изменение",
    "graduates_total": "выпускники",
    "active_students": "активные студенты",
    "collection_rate_month": "сбор оплат за месяц",
    "income": "доход",
    "new_enrollments": "новые зачисления",
    "courses_launched": "запуски курсов",
}
NONE = "—"
_PRESENCE: dict[Any, str] = {None: "не отмечено", True: "присутствует", False: "отсутствует"}


@dataclass
class Entry:
    actor: str | None
    action: str
    entity: str
    label: str | None
    diff: dict[str, Any]


def _date(value: str) -> str:
    try:
        if len(value) == 10:
            return datetime.fromisoformat(value).strftime("%d.%m.%Y")
        if "T" in value:
            return datetime.fromisoformat(value).astimezone(TZ).strftime("%d.%m.%Y %H:%M")
    except ValueError:
        pass
    return value


def value_text(field: str, value: Any, names: dict[str, str]) -> str:
    if field == "billing_months" and value is None:
        return "по датам"
    if value is None or value == "":
        return NONE
    if isinstance(value, bool):
        return "да" if value else "нет"
    if field in REFS and isinstance(value, str):
        return names.get(value, "удалён")
    if field == "weekdays" and isinstance(value, list):
        return ", ".join(DAYS.get(d, str(d)) for d in value)
    if isinstance(value, list):
        return ", ".join(value_text(field, v, names) for v in value)
    if isinstance(value, str):
        return VALUES.get(value) or _date(value)
    return str(value)


def _money(value: Any) -> str:
    """`500.00` -> `500`, `1234.5` -> `1 234,50`: money reads the same in every diff."""
    if value is None or value == "":
        return NONE
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        return str(value)
    text = f"{d:.0f}" if d == d.to_integral() else f"{d:.2f}"
    whole, _, kopecks = text.partition(".")
    whole = f"{int(whole):,}".replace(",", " ")
    return f"{whole},{kopecks}" if kopecks else whole


money_text = _money  # the one money formatter (audit sentences, payment notes)


def _pair(change: Any) -> tuple[Any, Any]:
    if isinstance(change, list) and len(change) == 2:
        return change[0], change[1]
    return None, change


def changes(diff: dict[str, Any], names: dict[str, str], sections: dict[str, str]) -> list[str]:
    """«телефон +992… → +992…» pieces of a diff, the role matrix as «Раздел: нет → просмотр»."""
    out: list[str] = []
    for field, change in diff.items():
        if field == "permissions" and isinstance(change, dict):
            for section, perm in change.items():
                old, new = _pair(perm)
                out.append(
                    f"права «{sections.get(section, section)}»: "
                    f"{VALUES.get(old, NONE) if old else 'нет'} → "
                    f"{VALUES.get(new, NONE) if new else 'нет'}"
                )
            continue
        old, new = _pair(change)
        if field == "future_lessons":
            out.append(f"будущие уроки: удалено {old}, создано {new}")
            continue
        if field in MONEY:
            out.append(f"{FIELDS[field]} {_money(old)} → {_money(new)} TJS")
            continue
        out.append(
            f"{FIELDS.get(field, field)} {value_text(field, old, names)} → "
            f"{value_text(field, new, names)}"
        )
    return out


def _plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def _count(n: int, one: str, few: str, many: str) -> str:
    """«1 урок», «2 урока», «5 уроков»: the one place a number meets its noun."""
    return f"{n} {_plural(n, one, few, many)}"


def _tail(label: str | None) -> str:
    return f" {label}" if label else ""


# `app.donors.funding.NOT_PAYING_LABEL`, and what it was called in older entries
NOT_PAYING = ("Бесплатно", "Не платит")


def _standing_discount(diff: dict[str, Any]) -> str:
    """A student's standing discount in a funding entry: «поставил скидку 50 % (причина: …)»,
    «изменил скидку с 30 % на 50 %», «убрал скидку», «изменил причину скидки: …»; "" without."""
    old, new = _pair(diff.get("discount"))
    reason = _pair(diff.get("discount_note"))[1]
    why = f" (причина: {reason})" if reason else ""
    if "discount" not in diff:
        return f"изменил причину скидки: {reason}" if reason else ""
    if new is None:
        return "убрал скидку"
    if old is None:
        return f"поставил скидку {new} %{why}"
    return f"изменил скидку с {old} % на {new} %{why}"


MONTHS_GEN = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)  # fmt: skip


def _month_name(value: Any) -> str:
    """`2026-11` -> «ноября 2026»; anything else -> ""."""
    if isinstance(value, str) and len(value) >= 7 and value[5:7].isdigit():
        n = int(value[5:7])
        if 1 <= n <= 12:
            return f"{MONTHS_GEN[n - 1]} {value[:4]}"
    return ""


def _ddmm(value: Any) -> str:
    """`2026-11-03` -> «03.11»."""
    return f"{value[8:10]}.{value[5:7]}" if isinstance(value, str) and len(value) >= 10 else NONE


def _pieces(label: str | None) -> tuple[str, str]:
    """`Алиев Алишер (G-012)` -> student, cohort."""
    if label and label.endswith(")") and " (" in label:
        student, cohort = label[:-1].rsplit(" (", 1)
        return student, cohort
    return label or NONE, NONE


def _with_changes(
    head: str, diff: dict[str, Any], names: dict[str, str], sec: dict[str, str]
) -> str:
    parts = changes(diff, names, sec)
    if not parts:
        return head
    shown = "; ".join(parts[:MAX_FIELDS])
    more = len(parts) - MAX_FIELDS
    return f"{head} — {shown}" + (f" и ещё {more}" if more > 0 else "")


def _discount_text(percent: Any, amount: Any) -> str:
    return "нет" if percent is None else f"{percent} % ({_money(amount)} TJS)"


def _payment(head: str, e: Entry, names: dict[str, str], sec: dict[str, str]) -> str:
    """A payment with a discount names it first: «… — скидка 20 % (100 TJS); сумма …»."""
    old_p, new_p = _pair(e.diff.get("discount_percent"))
    old_a, new_a = _pair(e.diff.get("discount_amount"))
    rest = {k: v for k, v in e.diff.items() if k not in ("discount_percent", "discount_amount")}
    if e.action == "payment.create":
        piece = f"скидка {_discount_text(new_p, new_a)}"
    else:
        piece = f"скидка {_discount_text(old_p, old_a)} → {_discount_text(new_p, new_a)}"
    tail = _with_changes("", rest, names, sec)
    return f"{head} — {piece}" + (f"; {tail.removeprefix(' — ')}" if tail else "")


def sentence(
    e: Entry, names: dict[str, str] | None = None, sections: dict[str, str] | None = None
) -> str:
    names, sections = names or {}, sections or {}
    who = e.actor or "Система"
    a, lab = e.action, e.label

    if a == "auth.login_failed":
        return f"Неудачная попытка входа для логина {lab}"
    if a == "auth.locked":
        _, minutes = _pair(e.diff.get("minutes"))
        n = int(minutes or 15)
        return f"Логин {lab} заблокирован на {n} {_plural(n, 'минуту', 'минуты', 'минут')}"
    if a == "auth.login":
        return f"{who} — вход в систему"
    if a == "auth.reset_requested":
        return f"Запрос на сброс пароля для логина {lab}"
    if a == "auth.session_end":
        return f"{who} — завершён сеанс на одном из устройств"
    if a == "auth.session_end_others":
        _, n = _pair(e.diff.get("count"))
        return f"{who} — завершены сеансы на других устройствах: {n}"
    if a == "auth.change_password":
        return f"{who} — смена пароля"
    if a == "profile.update":
        return _with_changes(f"{who}: изменены данные своего профиля", e.diff, names, sections)
    if a == "academy_goal.update":
        _, text = _pair(e.diff.get("text"))
        return (
            f"{who}: Цель академии изменена: «{text}»" if text else f"{who}: Цель академии очищена"
        )
    if a == "cert_settings.update":
        parts = []
        for key, word in (
            ("director_name", "директор"),
            ("director_title", "должность"),
            ("director_name_en", "директор (EN)"),
            ("director_title_en", "должность (EN)"),
            ("director_name_tg", "директор (TJ)"),
            ("director_title_tg", "должность (TJ)"),
            ("verify_base_url", "адрес проверки"),
            ("allow_non_graduate", "выдача не выпускникам"),
        ):
            old, new = _pair(e.diff.get(key))
            if key in e.diff:
                if key == "allow_non_graduate":
                    old, new = ("да" if old else "нет"), ("да" if new else "нет")
                parts.append(f"{word} {old or '—'} → {new or '—'}")
        return f"{who}: изменены настройки сертификатов: {'; '.join(parts)}"
    if a == "cert_template.publish_version":
        _, number = _pair(e.diff.get("version_no"))
        return f"{who}: опубликована версия {number} шаблона {lab}"
    if a == "cert_template.restore":
        _, number = _pair(e.diff.get("restored_from"))
        return f"{who}: черновик шаблона {lab} восстановлен из версии {number}"
    if a in CERT_IMAGE_SENTENCES:
        return f"{who}: {CERT_IMAGE_SENTENCES[a]}"
    if a == "instructor.signature_upload":
        return f"{who}: загружена подпись инструктора {lab} для сертификатов"
    if a == "instructor.signature_delete":
        return f"{who}: удалена подпись инструктора {lab} для сертификатов"
    if a == "export":
        table = TABLES.get(e.entity, e.entity)
        _, rows = _pair(e.diff.get("rows"))
        n = int(rows or 0)
        _, filters = _pair(e.diff.get("filters"))
        head = f"{who} — выгрузка в Excel: {table}, {n} {_plural(n, 'строка', 'строки', 'строк')}"
        shown = (
            ", ".join(
                f"{FILTERS.get(k, FIELDS.get(k, k))} {value_text(k, v, names)}"
                for k, v in filters.items()
            )
            if isinstance(filters, dict)
            else ""
        )
        return f"{head} (фильтры: {shown})" if shown else head

    if a == "import.apply":
        counts = [
            f"{_count(_pair(e.diff.get(key))[1], *forms)}"
            for key, forms in (
                ("student", ("студент", "студента", "студентов")),
                ("enrollment", ("зачисление", "зачисления", "зачислений")),
                ("payment", ("оплата", "оплаты", "оплат")),
                ("lead", ("лид", "лида", "лидов")),
            )
            if _pair(e.diff.get(key))[1]
        ]
        tail = f" — {', '.join(counts)}" if counts else ""
        return f"{who}: выполнен перенос из старой системы{tail}"
    if a == "debt.followup":
        result = _pair(e.diff.get("result"))[1] or NONE
        until = _pair(e.diff.get("promised_date"))[1]
        tail = f" до {_ddmm(until)}" if until else ""
        return f"{who}: отметил звонок должнику {lab}: {result}{tail}"
    if a == "enrollment.create":
        student, cohort = _pair(e.diff.get("student"))[1], _pair(e.diff.get("cohort"))[1]
        over = _pair(e.diff.get("over_capacity"))[1]
        tail = f" — сверх плана: {over['enrolled']} из {over['capacity']}" if over else ""
        if donor := _pair(e.diff.get("donor"))[1]:
            tail = f" за счёт донора {donor}{tail}"
        elif _pair(e.diff.get("not_paying"))[1]:
            tail = f" (бесплатно){tail}"
        elif percent := _pair(e.diff.get("discount"))[1]:
            reason = _pair(e.diff.get("discount_note"))[1]
            why = f", причина: {reason}" if reason else ""
            tail = f" (скидка {percent} %{why}){tail}"
        return f"{who}: зачислен студент {student} в поток {cohort}{tail}"
    if a == "enrollment.funding":
        student, cohort = _pieces(lab)
        old, new = _pair(e.diff.get("funding"))
        discount = _standing_discount(e.diff)
        if "funding" not in e.diff:
            return f"{who}: {discount or 'изменил скидку'} студенту {student} в потоке {cohort}"
        also = f"; {discount}" if discount else ""
        if new in NOT_PAYING:
            return f"{who}: отмечено: {student} в потоке {cohort} учится бесплатно{also}"
        if old in NOT_PAYING and new == "Платит сам":
            since = _month_name(_pair(e.diff.get("pays_from"))[1])
            tail = f" с {since}" if since else ""
            return f"{who}: отмечено: {student} в потоке {cohort} снова платит{tail}{also}"
        old = NOT_PAYING[0] if old in NOT_PAYING else old
        return (
            f"{who}: изменено финансирование студента {student} в потоке {cohort}: "
            f"{old} → {new}{also}"
        )
    if a == "enrollment.date":
        student, cohort = _pieces(lab)
        old, new = (_ddmm(d) for d in _pair(e.diff.get("enrolled_on")))
        return (
            f"{who}: изменена дата зачисления студента {student} в потоке {cohort} с {old} на {new}"
        )
    if a == "enrollment.delete":
        student, cohort = _pair(e.diff.get("student"))[0], _pair(e.diff.get("cohort"))[0]
        lost = []
        marks = _pair(e.diff.get("lost_marks"))[0]
        if marks:
            lost.append(f"{_count(marks, 'отметка', 'отметки', 'отметок')} посещаемости")
        if _pair(e.diff.get("lost_grade"))[0]:
            lost.append("оценки")
        if cert := _pair(e.diff.get("lost_certificate"))[0]:
            lost.append(f"сертификат {cert}")
        tail = f"; потеряно: {', '.join(lost)}" if lost else ""
        return f"{who}: студент {student} убран из потока {cohort}{tail}"
    if a in ("certificate.issue", "certificate.reissue", "certificate.revoke", "certificate.pdf"):
        student, cohort = _pieces(lab)
        number = _pair(e.diff.get("number"))[1]
        # a certificate from an Excel list has no cohort
        where = "" if cohort == "массовая выдача" else f" (поток {cohort})"
        if a == "certificate.pdf":
            return f"{who}: скачан сертификат {number} студента {student}{where}"
        if a == "certificate.revoke":
            reason = _pair(e.diff.get("reason"))[1]
            return f"{who}: отозван сертификат {number} студента {student}{where}: {reason}"
        verb = "выдан" if a == "certificate.issue" else "перевыпущен"
        tail = ""
        if a == "certificate.issue" and e.diff.get("non_graduate"):
            tail = ", не выпускнику"
        if comment := _pair(e.diff.get("comment"))[1]:
            tail += f": {comment}"
        if a == "certificate.issue" and e.diff.get("bulk"):
            return f"{who}: выдан сертификат {number} для {student} (массовая выдача из Excel)"
        return f"{who}: {verb} сертификат {number} студенту {student}{where}{tail}"
    if a == "certificate.bulk_zip":
        count = _pair(e.diff.get("count"))[1] or 0
        return f"{who}: скачан архив сертификатов массовой выдачи ({count} шт.)"
    if a == "certificate.bulk_issue":
        count = _pair(e.diff.get("count"))[1] or 0
        template = _pair(e.diff.get("template"))[1]
        skipped = _pair(e.diff.get("skipped"))[1] or 0
        tail = f", пропущено строк: {skipped}" if skipped else ""
        return (
            f"{who}: массовая выдача сертификатов из Excel «{lab}»: "
            f"выдано {count}, шаблон {template}{tail}"
        )
    if a == "enrollment.certificate_pdf":
        student, cohort = _pieces(lab)
        _, number = _pair(e.diff.get("certificate_no"))
        return f"{who}: скачан сертификат {number} студента {student} (поток {cohort})"
    if a == "enrollment.certificate":
        student, cohort = _pieces(lab)
        _, number = _pair(e.diff.get("certificate_no"))
        return f"{who}: выдан сертификат {number} студенту {student} (поток {cohort})"
    if a.startswith("employment."):
        # an update's diff has no «student»: the label (the student's name) names them
        student = _pair(e.diff.get("student"))[0 if a.endswith("delete") else 1] or lab
        verb, _ = ACTIONS[a]
        diff = {k: v for k, v in e.diff.items() if k != "student"}
        return _with_changes(
            f"{who}: {verb} трудоустройство студента {student}", diff, names, sections
        )
    if a == "enrollment.update":
        student, cohort = _pieces(lab)
        diff = {k: v for k, v in e.diff.items() if k != "cohort"}
        return _with_changes(
            f"{who}: изменено зачисление студента {student} в потоке {cohort}",
            diff,
            names,
            sections,
        )
    if a == "course.merge":
        # migration 0033: a dated duplicate («Python (23 янв)») folded into the course «Python»
        _, into = _pair(e.diff.get("into"))
        moved = []
        for key, forms in (
            ("cohorts", ("поток", "потока", "потоков")),
            ("leads", ("лид", "лида", "лидов")),
            ("campaigns", ("кампания", "кампании", "кампаний")),
            ("certificates", ("сертификат", "сертификата", "сертификатов")),
            ("notes", ("заметка", "заметки", "заметок")),
        ):
            n = int(_pair(e.diff.get(key))[1] or 0)
            if n:
                moved.append(_count(n, *forms))
        tail = f" — перенесено: {', '.join(moved)}" if moved else ""
        return f"{who}: курс {lab} объединён с курсом {into}{tail}"
    if a == "cohort.finish":
        grads = _pair(e.diff.get("graduates"))[1]
        done = _pair(e.diff.get("completed"))[1]
        freed = _pair(e.diff.get("lessons_cancelled"))[1]
        tail = f", отменено уроков: {freed}" if freed else ""
        return f"{who}: завершил поток {lab}: выпускников {grads}, завершили {done}{tail}"
    if a == "cohort.auto_close":
        days = _pair(e.diff.get("idle_days"))[1]
        grads = _pair(e.diff.get("graduates"))[1]
        done = _pair(e.diff.get("completed"))[1]
        freed = _pair(e.diff.get("lessons_cancelled"))[1]
        return (
            f"{who}: поток {lab} закрыт автоматически: нет отметок {days} "
            f"{_plural(int(days or 0), 'день', 'дня', 'дней')} "
            f"(выпускников {grads}, завершили {done}, отменено уроков: {freed or 0})"
        )
    if a == "academy_settings.update":
        parts = []
        if "stale_days" in e.diff:
            old, new = _pair(e.diff.get("stale_days"))
            parts.append(f"дней без отметок {old} → {new}")
        if "stale_auto_close" in e.diff:
            on = _pair(e.diff.get("stale_auto_close"))[1]
            parts.append("автозакрытие потоков без отметок " + ("включено" if on else "выключено"))
        return f"{who}: изменены настройки академии: " + ", ".join(parts)
    if a == "cohort.reopen":
        n = _pair(e.diff.get("restored"))[1]
        back = _pair(e.diff.get("lessons_restored"))[1]
        busy = _pair(e.diff.get("lessons_busy"))[1]
        tail = f", уроков возвращено: {back}" if back else ""
        tail += f", не возвращено (аудитория занята): {busy}" if busy else ""
        return f"{who}: вернул поток {lab} в активные, статусов студентов восстановлено: {n}{tail}"
    if a == "cohort.close_enrollments":
        _, n = _pair(e.diff.get("enrollments_completed"))
        _, grads = _pair(e.diff.get("graduates"))
        tail = f", из них выпускников: {grads}" if grads else ""
        return f"{who}: поток {lab} закончился, зачислений завершено: {n}{tail}"
    if a == "lead.convert":
        student = _pair(e.diff.get("student"))[1]
        _, new = _pair(e.diff.get("student_new"))
        how = "создан новый студент" if new else "найден студент по телефону"
        return f"{who}: лид {lab} записан — {how} {student}"
    if a == "lead.import":
        _, n = _pair(e.diff.get("created"))
        _, review = _pair(e.diff.get("needs_review"))
        tail = f", из них на проверку: {review}" if review else ""
        return f"{who}: импортировано лидов из CSV: {n}{tail}"
    if a in GRADING:
        diff = {k: v for k, v in e.diff.items() if k != "archived"}
        _, archived = _pair(e.diff.get("archived"))
        tail = f"; оценки сохранены в архиве: {archived}" if archived else ""
        return _with_changes(GRADING[a].format(who=who, lab=lab), diff, names, sections) + tail
    if a == "grade.update":
        student, cohort = _pieces(lab)
        return _with_changes(
            f"{who}: оценки студента {student} в потоке {cohort}", e.diff, names, sections
        )
    if a == "attendance.mark":
        code, _, day = (lab or "").partition(", ")
        student = _pair(e.diff.get("student"))[1]
        old, new = _pair(e.diff.get("present"))
        _, reason = _pair(e.diff.get("reason"))
        _, excused = _pair(e.diff.get("excused"))
        if excused:
            tail = f", причина: {reason}" if reason else ""
            return f"{who}: отметил уважительную причину {student} ({code}, {day}){tail}"
        head = (
            f"{who}: посещаемость {student} ({code}, {day}) — {_PRESENCE[old]} → {_PRESENCE[new]}"
        )
        return head + (f", причина: {reason}" if reason else "")
    if a == "attendance.import":
        _, marks = _pair(e.diff.get("marks"))
        _, lessons = _pair(e.diff.get("lessons"))
        _, over = _pair(e.diff.get("overwritten"))
        tail = f", перезаписано: {over}" if over else ""
        head = f"{who}: импорт посещаемости {lab}"
        return (
            f"{head} — {_count(marks or 0, 'отметка', 'отметки', 'отметок')}, "
            f"{_count(lessons or 0, 'урок', 'урока', 'уроков')} "
            f"{_plural(lessons or 0, 'добавлен', 'добавлено', 'добавлено')}{tail}"
        )
    if a == "attendance.mark_all":
        code, _, day = (lab or "").partition(", ")
        _, n = _pair(e.diff.get("marked"))
        return f"{who}: урок {code} за {day} — все присутствуют, отмечено: {n}"

    if a.startswith("lesson.") and a in ACTIONS:
        verb, what = ACTIONS[a]
        code, _, day = (lab or "").partition(", ")
        head = f"{who}: {verb} {what} {code}" + (f" за {day}" if day else "")
        if a != "lesson.move":
            return head
        return _with_changes(
            head, {k: v for k, v in e.diff.items() if k != "cancelled"}, names, sections
        )

    if a in ACTIONS:
        verb, what = ACTIONS[a]
        head = f"{who}: {verb} {what}{_tail(lab)}"
        discounted = "discount_percent" in e.diff or "discount_amount" in e.diff
        if a in ("payment.create", "payment.update") and discounted:
            return _payment(head, e, names, sections)
        with_changes = a.endswith(".update") or a in WITH_VALUES
        return _with_changes(head, e.diff, names, sections) if with_changes else head
    return f"{who}: {a}{_tail(lab)}"

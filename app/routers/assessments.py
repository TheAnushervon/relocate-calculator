"""Оценки: расчёт без записи (preview), сохранение одной транзакцией, история.

Сохранение (POST /assessments) за один запрос в одной транзакции записывает:
  1) строку assessments (итог + снимки профиля и показателей страны на этот момент),
  2) четыре строки assessment_items.
Либо сохраняется всё, либо ничего: любая ошибка откатывает транзакцию (см. app/db.py).

Повторы: заголовок Idempotency-Key + UNIQUE (user_id, idempotency_key) в БД.
  * тот же ключ и то же тело            -> 200 и уже сохранённая оценка (дубля нет);
  * тот же ключ, но другое тело         -> 409;
  * два одновременных запроса с ключом  -> один создаёт (201), другой ждёт и получает 200.
"""
import json
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Path, Query, Response
from psycopg.types.json import Jsonb

from app.config import get_settings
from app.deps import Conn, CurrentUser
from app.schemas_assessments import (
    AssessmentIn,
    AssessmentOut,
    AssessmentPreviewIn,
    AssessmentPreviewOut,
    AssessmentSummary,
    ItemOut,
)
from app.scoring import AssessmentResult, IndicatorInput, ProfileInput, assess

router = APIRouter(prefix="/assessments", tags=["assessments"])

BIGINT_MAX = 9223372036854775807
AssessmentId = Annotated[int, Path(ge=1, le=BIGINT_MAX)]
# Printable ASCII без пробелов, 1..100 символов (как CHECK в БД)
IdempotencyKey = Annotated[
    str,
    Header(alias="Idempotency-Key", pattern=r"^[\x21-\x7e]{1,100}$",
           description="Уникальный ключ запроса: повтор с тем же ключом не создаёт дубль"),
]

PROFILE_COLS = (
    "id, name, net_income_usd, savings_usd, monthly_expenses_usd, profession, experience_years, age, "
    "languages, citizenship, residence_status, diploma_recognized, criminal_record, target_runway_months, dependents"
)
IND_COLS = (
    "id, country_id, collected_at, cost_living_usd, rent_1br_usd, avg_net_salary_usd, tax_rate_pct, "
    "entry_type, visa_free_days, min_savings_usd, min_income_usd, note, source_url"
)


ENTRY_COLS = "country_id, citizenship, collected_at, entry_type, visa_free_days, min_savings_usd, min_income_usd, note, source_url"


def apply_entry_rules(conn, citizenship: str, inds: dict[int, dict]) -> dict[int, dict]:
    """Условия въезда зависят от гражданства. inds: {country_id: показатели страны}.

    * для страны есть правило этого гражданства -> берём его (entry_*, и в снимок попадает entry_rule с источником);
    * у страны правила есть, но не для этого гражданства -> entry_type = 'unknown' (пункт «Въезд» будет «Внимание»);
    * у страны вообще нет правил по гражданствам -> остаётся прежнее общее правило страны из country_indicators.
    """
    ids = list(inds)
    if not ids:
        return inds
    mine = {
        r["country_id"]: r
        for r in conn.execute(
            f"SELECT DISTINCT ON (country_id) {ENTRY_COLS} FROM entry_rules WHERE citizenship = %s AND country_id = ANY(%s) "
            "ORDER BY country_id, collected_at DESC, id DESC",
            (citizenship, ids),
        ).fetchall()
    }
    with_rules = {r["country_id"] for r in conn.execute(
        "SELECT DISTINCT country_id FROM entry_rules WHERE country_id = ANY(%s)", (ids,)).fetchall()}
    out = {}
    for cid, ind in inds.items():
        rule = mine.get(cid)
        if rule is not None:
            out[cid] = dict(ind) | {
                "entry_type": rule["entry_type"], "visa_free_days": rule["visa_free_days"],
                "min_savings_usd": rule["min_savings_usd"], "min_income_usd": rule["min_income_usd"],
                "entry_rule": dict(rule),
            }
        elif cid in with_rules:
            out[cid] = dict(ind) | {
                "entry_type": "unknown", "visa_free_days": None, "min_savings_usd": None, "min_income_usd": None,
                "entry_rule": {"citizenship": citizenship, "entry_type": "unknown"},
            }
        else:
            out[cid] = ind
    return out


def _jsonb(obj: dict) -> Jsonb:
    # Decimal и даты сохраняются строками (точные значения без потери копеек)
    return Jsonb(obj, dumps=lambda o: json.dumps(o, default=str, ensure_ascii=False))


# ---------- общие шаги расчёта ----------

def load_inputs(conn, user_id: int, profile_id: int, country_id: int):
    """Профиль только свой и не архивный (чужой = несуществующий = 404), страна не архивная,
    показатели последние по дате."""
    profile = conn.execute(
        f"SELECT {PROFILE_COLS} FROM profiles WHERE id = %s AND user_id = %s AND archived_at IS NULL",
        (profile_id, user_id),
    ).fetchone()
    if profile is None:
        raise HTTPException(status_code=404, detail="Профиль не найден")

    country = conn.execute(
        "SELECT id, code, name FROM countries WHERE id = %s AND archived_at IS NULL", (country_id,)
    ).fetchone()
    if country is None:
        raise HTTPException(status_code=404, detail="Страна не найдена")

    ind = conn.execute(
        f"SELECT {IND_COLS} FROM country_indicators WHERE country_id = %s "
        "ORDER BY collected_at DESC, id DESC LIMIT 1",
        (country_id,),
    ).fetchone()
    if ind is None:
        raise HTTPException(status_code=422, detail="Для этой страны ещё нет показателей")
    ind = apply_entry_rules(conn, profile["citizenship"], {country["id"]: ind})[country["id"]]
    return profile, country, ind


def compute_result(profile: dict, ind: dict, expected_income) -> AssessmentResult:
    return assess(
        ProfileInput(
            net_income_usd=profile["net_income_usd"],
            savings_usd=profile["savings_usd"],
            monthly_expenses_usd=profile["monthly_expenses_usd"],
            diploma_recognized=profile["diploma_recognized"],
            criminal_record=profile["criminal_record"],
            target_runway_months=profile["target_runway_months"],
        ),
        IndicatorInput(
            cost_living_usd=ind["cost_living_usd"],
            rent_1br_usd=ind["rent_1br_usd"],
            tax_rate_pct=ind["tax_rate_pct"],
            entry_type=ind["entry_type"],
            visa_free_days=ind["visa_free_days"],
            min_savings_usd=ind["min_savings_usd"],
            min_income_usd=ind["min_income_usd"],
        ),
        expected_income,
    )


# ---------- расчёт без записи ----------

@router.post("/preview", response_model=AssessmentPreviewOut)
def preview(data: AssessmentPreviewIn, user: CurrentUser, conn: Conn):
    """Считает оценку по последним показателям страны. Ничего не записывает в БД."""
    profile, _country, ind = load_inputs(conn, user["id"], data.profile_id, data.country_id)
    result = compute_result(profile, ind, data.expected_income_usd)
    return AssessmentPreviewOut(
        verdict=result.verdict,
        items=[ItemOut(kind=i.kind, status=i.status, value=i.value, threshold=i.threshold, note=i.note) for i in result.items],
        net_income_usd=result.net_income_usd,
        monthly_cost_usd=result.monthly_cost_usd,
        free_money_usd=result.free_money_usd,
        runway_months=result.runway_months,
        shortfall_usd=result.shortfall_usd,
        months_to_ready=result.months_to_ready,
        country_id=data.country_id,
        indicator_id=ind["id"],
        indicator_collected_at=ind["collected_at"],
        source_url=ind["source_url"],
        entry_citizenship=profile["citizenship"],
        entry_type=ind["entry_type"],
        entry_source_url=(ind.get("entry_rule") or {}).get("source_url"),
        entry_collected_at=(ind.get("entry_rule") or {}).get("collected_at"),
    )


# ---------- чтение сохранённой оценки ----------

_ITEM_ORDER = "CASE kind WHEN 'budget' THEN 1 WHEN 'runway' THEN 2 WHEN 'entry' THEN 3 ELSE 4 END"


def _load(conn, assessment_id: int, user_id: int, *, allow_archived: bool = False) -> AssessmentOut:
    row = conn.execute(
        "SELECT id, profile_id, country_id, indicator_id, expected_income_usd, verdict, shortfall_usd, "
        "months_to_ready, created_at, profile_snapshot, indicators_snapshot FROM assessments "
        "WHERE id = %s AND user_id = %s" + ("" if allow_archived else " AND archived_at IS NULL"),
        (assessment_id, user_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Оценка не найдена")
    items = conn.execute(
        f"SELECT kind, status, value, threshold, note FROM assessment_items WHERE assessment_id = %s ORDER BY {_ITEM_ORDER}",
        (assessment_id,),
    ).fetchall()
    return AssessmentOut(**row, items=items)


# ---------- сохранение ----------

def _find_by_key(conn, user_id: int, key: str):
    return conn.execute(
        "SELECT id, profile_id, country_id, expected_income_usd FROM assessments "
        "WHERE user_id = %s AND idempotency_key = %s",
        (user_id, key),
    ).fetchone()


def _replay(conn, existing: dict, data: AssessmentIn, user_id: int, response: Response) -> AssessmentOut:
    """Повтор запроса с тем же ключом: возвращаем уже сохранённую оценку, ничего не пересчитывая."""
    same = (
        existing["profile_id"] == data.profile_id
        and existing["country_id"] == data.country_id
        and existing["expected_income_usd"] == data.expected_income_usd
    )
    if not same:
        raise HTTPException(status_code=409, detail="Этот Idempotency-Key уже использован для другого запроса")
    response.status_code = 200
    return _load(conn, existing["id"], user_id, allow_archived=True)


@router.post("", response_model=AssessmentOut, status_code=201)
def create_assessment(
    data: AssessmentIn, user: CurrentUser, conn: Conn, response: Response, idempotency_key: IdempotencyKey
):
    """Сохраняет оценку одной транзакцией (оценка + 4 пункта + снимки). Повтор с тем же ключом дубля не создаёт."""
    uid = user["id"]

    # 1) ключ уже использован: возвращаем сохранённое (даже если профиль с тех пор изменили или архивировали)
    existing = _find_by_key(conn, uid, idempotency_key)
    if existing is not None:
        return _replay(conn, existing, data, uid, response)

    # 2) расчёт
    profile, country, ind = load_inputs(conn, uid, data.profile_id, data.country_id)
    result = compute_result(profile, ind, data.expected_income_usd)

    # 3) запись. ON CONFLICT: если параллельный запрос с тем же ключом успел раньше, вставка ждёт его
    #    завершения и ничего не вставляет (защита работает в БД, а не в кнопке интерфейса)
    row = conn.execute(
        "INSERT INTO assessments (user_id, profile_id, country_id, indicator_id, expected_income_usd, "
        "profile_snapshot, indicators_snapshot, verdict, shortfall_usd, months_to_ready, idempotency_key) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (user_id, idempotency_key) DO NOTHING RETURNING id",
        (
            uid, profile["id"], country["id"], ind["id"], data.expected_income_usd,
            _jsonb(dict(profile)), _jsonb(dict(ind) | {"country": dict(country)}),
            result.verdict, result.shortfall_usd, result.months_to_ready, idempotency_key,
        ),
    ).fetchone()
    if row is None:
        existing = _find_by_key(conn, uid, idempotency_key)
        return _replay(conn, existing, data, uid, response)

    # контролируемый сбой между двумя связанными записями (только APP_ENV=test): проверка отката
    if get_settings().fail_after_assessment:
        raise RuntimeError("FAIL_AFTER_ASSESSMENT: контролируемый сбой после записи оценки, до записи пунктов")

    for item in result.items:
        conn.execute(
            "INSERT INTO assessment_items (assessment_id, kind, status, value, threshold, note) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (row["id"], item.kind, item.status, item.value, item.threshold, item.note),
        )
    return _load(conn, row["id"], uid)


# ---------- история ----------

HISTORY_PAGE_SIZE = 50
HISTORY_MAX_LIMIT = 200


def history_sql(with_country: bool) -> str:
    """Самый частый запрос приложения: история оценок пользователя, новые сверху, постранично.

    Под него создан индекс assessments_history_idx (миграция 003): условие и порядок совпадают с индексом,
    а LIMIT позволяет остановиться после первых строк. Тест tests/test_history_index.py проверяет план именно этого SQL.
    """
    return (
        "SELECT a.id, a.country_id, c.code AS country_code, a.verdict, a.expected_income_usd, "
        "a.shortfall_usd, a.months_to_ready, a.created_at FROM assessments a "
        "JOIN countries c ON c.id = a.country_id WHERE a.user_id = %(user_id)s AND a.archived_at IS NULL"
        + (" AND a.country_id = %(country_id)s" if with_country else "")
        + " ORDER BY a.created_at DESC, a.id DESC LIMIT %(limit)s OFFSET %(offset)s"
    )


@router.get("", response_model=list[AssessmentSummary])
def list_assessments(
    user: CurrentUser, conn: Conn,
    country_id: Annotated[int | None, Query(ge=1, le=BIGINT_MAX)] = None,
    limit: Annotated[int, Query(ge=1, le=HISTORY_MAX_LIMIT, description="Сколько оценок вернуть")] = HISTORY_PAGE_SIZE,
    offset: Annotated[int, Query(ge=0, le=1_000_000, description="Сколько самых новых пропустить")] = 0,
):
    """Свои оценки, новые сверху, постранично (по умолчанию 50); необязательный фильтр по стране."""
    params = {"user_id": user["id"], "country_id": country_id, "limit": limit, "offset": offset}
    return conn.execute(history_sql(country_id is not None), params).fetchall()


@router.get("/{assessment_id}", response_model=AssessmentOut)
def get_assessment(assessment_id: AssessmentId, user: CurrentUser, conn: Conn):
    return _load(conn, assessment_id, user["id"])


@router.delete("/{assessment_id}", status_code=204)
def archive_assessment(assessment_id: AssessmentId, user: CurrentUser, conn: Conn):
    """Архивирование: из истории исчезает, строка остаётся в БД."""
    row = conn.execute(
        "UPDATE assessments SET archived_at = now() WHERE id = %s AND user_id = %s AND archived_at IS NULL RETURNING id",
        (assessment_id, user["id"]),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Оценка не найдена")
    return Response(status_code=204)

"""Оценки. Сейчас только расчёт без записи (preview); сохранение оценки добавится на шаге 5."""
from fastapi import APIRouter, HTTPException

from app.deps import Conn, CurrentUser
from app.schemas_assessments import AssessmentPreviewIn, AssessmentPreviewOut, ItemOut
from app.scoring import IndicatorInput, ProfileInput, assess

router = APIRouter(prefix="/assessments", tags=["assessments"])


@router.post("/preview", response_model=AssessmentPreviewOut)
def preview(data: AssessmentPreviewIn, user: CurrentUser, conn: Conn):
    """Считает оценку по последним показателям страны. Ничего не записывает в БД."""
    # профиль только свой и не архивный; чужой и несуществующий дают одинаковый 404
    profile = conn.execute(
        "SELECT net_income_usd, savings_usd, monthly_expenses_usd, diploma_recognized, criminal_record, "
        "target_runway_months FROM profiles WHERE id = %s AND user_id = %s AND archived_at IS NULL",
        (data.profile_id, user["id"]),
    ).fetchone()
    if profile is None:
        raise HTTPException(status_code=404, detail="Профиль не найден")

    country = conn.execute(
        "SELECT id FROM countries WHERE id = %s AND archived_at IS NULL", (data.country_id,)
    ).fetchone()
    if country is None:
        raise HTTPException(status_code=404, detail="Страна не найдена")

    ind = conn.execute(
        "SELECT id, collected_at, cost_living_usd, rent_1br_usd, tax_rate_pct, entry_type, visa_free_days, "
        "min_savings_usd, source_url FROM country_indicators WHERE country_id = %s "
        "ORDER BY collected_at DESC, id DESC LIMIT 1",
        (data.country_id,),
    ).fetchone()
    if ind is None:
        raise HTTPException(status_code=422, detail="Для этой страны ещё нет показателей")

    result = assess(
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
        ),
        data.expected_income_usd,
    )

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
    )

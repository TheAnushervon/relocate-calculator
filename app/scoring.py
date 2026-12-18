"""Расчёт оценки «профиль × страна». Чистые функции: без БД и без FastAPI, только Decimal.

Правила описаны в docs/tz.md, раздел 5. Все сравнения идут по точным значениям (Decimal),
округление до сотых применяется только к числам в результате.
"""
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from math import ceil

ZERO = Decimal("0")
HUNDRED = Decimal("100")
BUDGET_PASS_SHARE = Decimal("0.2")  # свободных денег не меньше 20% чистого дохода: budget = pass
VISA_FREE_PASS_DAYS = 365           # безвиз от года считаем достаточным: entry = pass

CENT = Decimal("0.01")


def money(x: Decimal) -> Decimal:
    """Округление до сотых (как NUMERIC(12,2))."""
    return x.quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class ProfileInput:
    net_income_usd: Decimal
    savings_usd: Decimal
    monthly_expenses_usd: Decimal
    diploma_recognized: bool
    criminal_record: bool
    target_runway_months: int


@dataclass(frozen=True)
class IndicatorInput:
    cost_living_usd: Decimal
    rent_1br_usd: Decimal
    tax_rate_pct: Decimal
    entry_type: str                      # visa_free | evisa | visa_required | citizen | unknown
    visa_free_days: int | None = None
    min_savings_usd: Decimal | None = None
    min_income_usd: Decimal | None = None  # миграция 002; None = условия по доходу нет


@dataclass(frozen=True)
class Item:
    kind: str                # budget | runway | entry | legal
    status: str              # pass | warn | fail
    value: Decimal | None
    threshold: Decimal | None
    note: str


@dataclass(frozen=True)
class AssessmentResult:
    verdict: str             # ready | almost | not_ready
    items: list[Item]
    net_income_usd: Decimal      # ожидаемый доход после налога в стране
    monthly_cost_usd: Decimal    # стоимость жизни + аренда в стране
    free_money_usd: Decimal      # net_income - monthly_cost
    runway_months: Decimal | None  # на сколько месяцев хватит сбережений (None, если расходы 0)
    shortfall_usd: Decimal
    months_to_ready: int | None


# ---------- четыре пункта ----------

def _budget(net_income: Decimal, monthly_cost: Decimal) -> Item:
    free = net_income - monthly_cost
    threshold = net_income * BUDGET_PASS_SHARE
    if free < ZERO:
        status, note = "fail", "Доход после налога не покрывает стоимость жизни и аренду"
    elif free < threshold:
        status, note = "warn", "Денег хватает впритык: свободно меньше 20% дохода"
    else:
        status, note = "pass", "Свободно не меньше 20% дохода после налога"
    return Item("budget", status, money(free), money(threshold), note)


def _runway(savings: Decimal, monthly_cost: Decimal, target_months: int) -> tuple[Item, Decimal | None]:
    target = Decimal(target_months)
    if monthly_cost == ZERO:
        # расходы нулевые: подушка не нужна, делить нельзя
        return Item("runway", "pass", None, money(target), "Ежемесячные расходы в стране равны нулю"), None
    months = savings / monthly_cost
    if months >= target:
        status, note = "pass", "Сбережений хватает на целевой срок"
    elif months >= target / 2:
        status, note = "warn", "Сбережений хватает больше чем на половину целевого срока"
    else:
        status, note = "fail", "Сбережений хватает меньше чем на половину целевого срока"
    return Item("runway", status, money(months), money(target), note), months


def _entry(profile: ProfileInput, expected_income: Decimal, ind: IndicatorInput) -> Item:
    if ind.entry_type == "citizen":
        return Item("entry", "pass", None, None, "Вы гражданин этой страны: виза не нужна")
    if ind.entry_type == "unknown":
        # данных о въезде для этого гражданства нет: не показываем зелёный, пока нет подтверждения
        return Item("entry", "warn", None, None, "Нет данных о въезде для вашего гражданства: проверьте условия на сайте МИД страны")
    if ind.entry_type == "visa_free":
        days = ind.visa_free_days or 0
        if days >= VISA_FREE_PASS_DAYS:
            return Item("entry", "pass", Decimal(days), Decimal(VISA_FREE_PASS_DAYS), "Безвиз на год и больше")
        return Item(
            "entry", "warn", Decimal(days), Decimal(VISA_FREE_PASS_DAYS),
            "Безвиз короче года: для долгой жизни и работы нужен вид на жительство или разрешение на работу",
        )
    if ind.entry_type == "evisa":
        return Item("entry", "warn", None, None, "Нужна электронная виза; для долгой жизни нужен вид на жительство")
    # visa_required
    min_savings, min_income = ind.min_savings_usd, ind.min_income_usd
    reasons = []
    if min_savings is not None and profile.savings_usd < min_savings:
        reasons.append(f"сбережения меньше требуемых {money(min_savings)} USD")
    if min_income is not None and expected_income < min_income:
        reasons.append(f"доход меньше требуемых {money(min_income)} USD")
    if reasons:
        return Item("entry", "fail", None, None, "Нужна виза, условия не выполнены: " + "; ".join(reasons))
    return Item("entry", "warn", None, None, "Нужна виза: условия по сбережениям и доходу не нарушены, но визу нужно оформлять")


def _legal(profile: ProfileInput) -> Item:
    if profile.criminal_record:
        return Item("legal", "fail", None, None, "Есть судимость: въезд и разрешения обычно затруднены")
    if not profile.diploma_recognized:
        return Item("legal", "warn", None, None, "Диплом не признан: признание может понадобиться для работы по профессии")
    return Item("legal", "pass", None, None, "Юридических препятствий по профилю не выявлено")


# ---------- общий расчёт ----------

def assess(profile: ProfileInput, indicator: IndicatorInput, expected_income_usd: Decimal) -> AssessmentResult:
    net_income = expected_income_usd * (HUNDRED - indicator.tax_rate_pct) / HUNDRED
    monthly_cost = indicator.cost_living_usd + indicator.rent_1br_usd
    free_money = net_income - monthly_cost

    runway_item, runway_months = _runway(profile.savings_usd, monthly_cost, profile.target_runway_months)
    items = [
        _budget(net_income, monthly_cost),
        runway_item,
        _entry(profile, expected_income_usd, indicator),
        _legal(profile),
    ]

    statuses = {i.status for i in items}
    verdict = "not_ready" if "fail" in statuses else "almost" if "warn" in statuses else "ready"

    # сколько денег не хватает до целевой подушки и через сколько месяцев накопится
    shortfall = max(ZERO, Decimal(profile.target_runway_months) * monthly_cost - profile.savings_usd)
    saving_rate = profile.net_income_usd - profile.monthly_expenses_usd  # сколько человек откладывает сейчас
    if shortfall == ZERO:
        months_to_ready = 0
    elif saving_rate > ZERO:
        months_to_ready = ceil(shortfall / saving_rate)
    else:
        months_to_ready = None  # при текущих накоплениях цель не достигается

    return AssessmentResult(
        verdict=verdict,
        items=items,
        net_income_usd=money(net_income),
        monthly_cost_usd=money(monthly_cost),
        free_money_usd=money(free_money),
        runway_months=None if runway_months is None else money(runway_months),
        shortfall_usd=money(shortfall),
        months_to_ready=months_to_ready,
    )

"""Юнит-тесты формулы оценки (app/scoring.py). Без БД: чистые функции.

Базовый набор данных даёт «всё хорошо»: стоимость жизни + аренда = 1000 USD, налог 0%,
ожидаемый доход 2000, сбережения 10 000, цель 6 месяцев, безвиз на год, диплом признан.
Каждый тест меняет одно значение и проверяет границу порога.
"""
from decimal import Decimal as D

import pytest

from app.scoring import IndicatorInput, ProfileInput, assess

BASE_INCOME = D("2000")


def profile(**kw) -> ProfileInput:
    base = dict(
        net_income_usd=D("3000"), savings_usd=D("10000"), monthly_expenses_usd=D("1000"),
        diploma_recognized=True, criminal_record=False, target_runway_months=6,
    )
    return ProfileInput(**(base | kw))


def indicator(**kw) -> IndicatorInput:
    base = dict(
        cost_living_usd=D("500"), rent_1br_usd=D("500"), tax_rate_pct=D("0"),
        entry_type="visa_free", visa_free_days=365, min_savings_usd=None, min_income_usd=None,
    )
    return IndicatorInput(**(base | kw))


def item(result, kind):
    return next(i for i in result.items if i.kind == kind)


def status(kind, p=None, ind=None, income=BASE_INCOME):
    return item(assess(p or profile(), ind or indicator(), income), kind).status


# ---------- базовый набор ----------

def test_base_case_is_ready_with_four_items_in_fixed_order():
    r = assess(profile(), indicator(), BASE_INCOME)
    assert r.verdict == "ready"
    assert [i.kind for i in r.items] == ["budget", "runway", "entry", "legal"]
    assert {i.status for i in r.items} == {"pass"}
    assert r.shortfall_usd == 0 and r.months_to_ready == 0


# ---------- budget: свободно >= 20% чистого дохода (pass), >= 0 (warn), иначе fail ----------

@pytest.mark.parametrize(
    "income,expected",
    [
        ("1250", "pass"),      # свободно 250 = ровно 20% от 1250
        ("1249", "warn"),      # свободно 249 < 249.8 (20% от 1249)
        ("1000", "warn"),      # свободно ровно 0
        ("999.99", "fail"),    # свободно -0.01
        ("0", "fail"),
    ],
)
def test_budget_thresholds(income, expected):
    assert status("budget", income=D(income)) == expected


def test_budget_applies_tax():
    r = assess(profile(), indicator(tax_rate_pct=D("25")), D("2000"))
    b = item(r, "budget")
    assert r.net_income_usd == D("1500.00")           # 2000 * (1 - 0.25)
    assert r.free_money_usd == D("500.00")            # 1500 - 1000
    assert b.value == D("500.00") and b.threshold == D("300.00") and b.status == "pass"


def test_budget_zero_income_and_zero_cost_is_pass():
    r = assess(profile(), indicator(cost_living_usd=D("0"), rent_1br_usd=D("0")), D("0"))
    assert item(r, "budget").status == "pass"


# ---------- runway: сбережения / расходы страны ----------

@pytest.mark.parametrize(
    "savings,expected",
    [
        ("6000", "pass"),      # ровно 6 месяцев
        ("5999.99", "warn"),
        ("3000", "warn"),      # ровно половина цели (3 месяца)
        ("2999.99", "fail"),
        ("0", "fail"),
    ],
)
def test_runway_thresholds_target_6(savings, expected):
    assert status("runway", p=profile(savings_usd=D(savings))) == expected


@pytest.mark.parametrize("savings,expected", [("2500", "warn"), ("2499.99", "fail"), ("5000", "pass")])
def test_runway_thresholds_target_5_half_is_fractional(savings, expected):
    assert status("runway", p=profile(savings_usd=D(savings), target_runway_months=5)) == expected


def test_runway_value_and_zero_cost():
    r = assess(profile(savings_usd=D("4500")), indicator(), BASE_INCOME)
    assert item(r, "runway").value == D("4.50") and r.runway_months == D("4.50")
    free_life = assess(profile(), indicator(cost_living_usd=D("0"), rent_1br_usd=D("0")), BASE_INCOME)
    assert item(free_life, "runway").status == "pass" and free_life.runway_months is None


# ---------- entry ----------

@pytest.mark.parametrize(
    "ind,expected",
    [
        (dict(entry_type="visa_free", visa_free_days=365), "pass"),
        (dict(entry_type="visa_free", visa_free_days=364), "warn"),
        (dict(entry_type="visa_free", visa_free_days=30), "warn"),
        (dict(entry_type="evisa"), "warn"),
        (dict(entry_type="visa_required"), "warn"),
    ],
)
def test_entry_basic_types(ind, expected):
    assert status("entry", ind=indicator(**ind)) == expected


@pytest.mark.parametrize(
    "min_savings,savings,expected",
    [
        ("11000", "10000", "fail"),
        ("10000", "10000", "warn"),      # ровно столько, сколько нужно: условие выполнено
        ("9999.99", "10000", "warn"),
        ("10000.01", "10000", "fail"),
    ],
)
def test_entry_visa_required_min_savings(min_savings, savings, expected):
    ind = indicator(entry_type="visa_required", visa_free_days=None, min_savings_usd=D(min_savings))
    assert status("entry", p=profile(savings_usd=D(savings)), ind=ind) == expected


@pytest.mark.parametrize("income,expected", [("2999.99", "fail"), ("3000", "warn"), ("3500", "warn")])
def test_entry_visa_required_min_income(income, expected):
    ind = indicator(entry_type="visa_required", visa_free_days=None, min_income_usd=D("3000"))
    assert status("entry", ind=ind, income=D(income)) == expected


def test_entry_min_requirements_are_ignored_for_visa_free():
    ind = indicator(entry_type="visa_free", visa_free_days=365, min_savings_usd=D("999999"))
    assert status("entry", ind=ind) == "pass"


def test_entry_fail_note_names_the_reason():
    ind = indicator(entry_type="visa_required", visa_free_days=None, min_savings_usd=D("20000"))
    note = item(assess(profile(), ind, BASE_INCOME), "entry").note
    assert "сбережения" in note and "20000.00" in note


# ---------- legal ----------

@pytest.mark.parametrize(
    "diploma,crim,expected",
    [(True, False, "pass"), (False, False, "warn"), (True, True, "fail"), (False, True, "fail")],
)
def test_legal(diploma, crim, expected):
    assert status("legal", p=profile(diploma_recognized=diploma, criminal_record=crim)) == expected


# ---------- вердикт ----------

def test_verdict_almost_when_only_warnings():
    assert assess(profile(diploma_recognized=False), indicator(), BASE_INCOME).verdict == "almost"


def test_verdict_not_ready_when_any_fail_even_with_other_pass_and_warn():
    r = assess(profile(criminal_record=True, diploma_recognized=False), indicator(), BASE_INCOME)
    assert r.verdict == "not_ready"


def test_verdict_not_ready_when_only_one_fail():
    assert assess(profile(), indicator(), D("500")).verdict == "not_ready"  # budget: fail


# ---------- нехватка и срок до готовности ----------

def test_shortfall_and_months_to_ready_rounds_up():
    # цель 6 * 1000 = 6000, накоплено 4000 -> не хватает 2000; откладывает 3000 - 1000 = 2000 в месяц
    r = assess(profile(savings_usd=D("4000")), indicator(), BASE_INCOME)
    assert r.shortfall_usd == D("2000.00") and r.months_to_ready == 1


@pytest.mark.parametrize(
    "net,expenses,months",
    [
        ("3000", "2300", 3),     # откладывает 700: 2000 / 700 = 2.857 -> 3
        ("3000", "2000", 2),     # откладывает 1000: ровно 2, а не 3
        ("3000", "2999.99", 200000),  # откладывает 0.01
        ("3000", "3000", None),  # откладывает 0: цель не достигается
        ("3000", "3500", None),  # тратит больше, чем зарабатывает
    ],
)
def test_months_to_ready(net, expenses, months):
    r = assess(profile(savings_usd=D("4000"), net_income_usd=D(net), monthly_expenses_usd=D(expenses)), indicator(), BASE_INCOME)
    assert r.months_to_ready == months


def test_no_shortfall_means_zero_months_even_when_not_saving():
    r = assess(profile(net_income_usd=D("1000"), monthly_expenses_usd=D("5000")), indicator(), BASE_INCOME)
    assert r.shortfall_usd == 0 and r.months_to_ready == 0


# ---------- расчёты, проверенные вручную ----------

def test_hand_checked_example_kazakhstan_like():
    """Ожидаемый доход 2000, налог 10%, жизнь 604.20 + аренда 396.30 = 1000.50 в месяц."""
    r = assess(
        profile(savings_usd=D("8000.50"), diploma_recognized=False),
        indicator(cost_living_usd=D("604.20"), rent_1br_usd=D("396.30"), tax_rate_pct=D("10"),
                  entry_type="visa_free", visa_free_days=30),
        D("2000"),
    )
    assert r.net_income_usd == D("1800.00")
    assert r.monthly_cost_usd == D("1000.50")
    assert r.free_money_usd == D("799.50")
    assert item(r, "budget").threshold == D("360.00") and item(r, "budget").status == "pass"
    assert r.runway_months == D("8.00")           # 8000.50 / 1000.50 = 7.9965...
    assert item(r, "runway").status == "pass"
    assert item(r, "entry").status == "warn"      # безвиз всего 30 дней
    assert item(r, "legal").status == "warn"      # диплом не признан
    assert r.verdict == "almost"
    assert r.shortfall_usd == 0 and r.months_to_ready == 0


def test_hand_checked_example_switzerland_like_not_ready():
    """Доход 4000, налог 15% (чистыми 3400), жизнь 3000 + аренда 2200 = 5200; нужна виза, нужно 20 000."""
    r = assess(
        profile(savings_usd=D("8000"), net_income_usd=D("2500"), monthly_expenses_usd=D("900")),
        indicator(cost_living_usd=D("3000"), rent_1br_usd=D("2200"), tax_rate_pct=D("15"),
                  entry_type="visa_required", visa_free_days=None, min_savings_usd=D("20000")),
        D("4000"),
    )
    assert r.net_income_usd == D("3400.00") and r.monthly_cost_usd == D("5200.00")
    assert r.free_money_usd == D("-1800.00") and item(r, "budget").status == "fail"
    assert item(r, "runway").status == "fail"     # 8000 / 5200 = 1.54 < 3
    assert item(r, "entry").status == "fail"      # 8000 < 20000
    assert r.verdict == "not_ready"
    assert r.shortfall_usd == D("23200.00")       # 6 * 5200 - 8000
    assert r.months_to_ready == 15                # 23200 / (2500 - 900) = 14.5


def test_results_are_decimals_rounded_to_cents():
    r = assess(profile(savings_usd=D("1000")), indicator(cost_living_usd=D("333.333"), rent_1br_usd=D("0.007")), BASE_INCOME)
    for value in (r.net_income_usd, r.monthly_cost_usd, r.free_money_usd, r.shortfall_usd):
        assert isinstance(value, D) and value == value.quantize(D("0.01"))

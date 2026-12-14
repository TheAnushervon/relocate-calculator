"""Интерфейс в настоящем браузере (Chrome через Playwright).

Сервер поднимается на тестовой БД. Если Playwright или Chrome нет, тесты пропускаются (pytest.skip),
а не падают: остальной набор от них не зависит.
"""
import json
import time

import pytest

playwright_sync = pytest.importorskip("playwright.sync_api")

PASSWORD = "correct-horse-battery"
SRC = "https://www.numbeo.com/cost-of-living/country_result.jsp?country=Kazakhstan"


@pytest.fixture(scope="module")
def base_url(live_server):
    return live_server


@pytest.fixture(scope="module")
def browser():
    with playwright_sync.sync_playwright() as p:
        try:
            b = p.chromium.launch(channel="chrome", headless=True, args=["--no-sandbox"])
        except Exception as e:  # нет Chrome
            pytest.skip(f"Chrome недоступен: {e}")
        yield b
        b.close()


@pytest.fixture
def page(browser, base_url):
    ctx = browser.new_context(viewport={"width": 1100, "height": 800}, locale="ru-RU")
    pg = ctx.new_page()
    pg.set_default_timeout(8000)
    pg.problems = []                                                    # ошибки консоли и страницы, в т.ч. нарушения CSP
    pg.on("console", lambda m: m.type == "error" and pg.problems.append(m.text))
    pg.on("pageerror", lambda e: pg.problems.append(str(e)))
    pg.goto(base_url + "/")
    pg.get_by_role("heading", name="Вход").wait_for()
    yield pg
    ctx.close()


# ---------------------------------------------------------------- помощники

def ui_register(page, email="ui@example.com"):
    page.get_by_role("button", name="Нет аккаунта? Зарегистрироваться").click()
    page.get_by_label("Email").fill(email)
    page.get_by_label("Пароль").fill(PASSWORD)
    page.get_by_role("button", name="Зарегистрироваться", exact=True).click()
    try:
        page.get_by_role("heading", name="Профили").wait_for()
    except Exception as e:                                               # при сбое показываем, что было на экране
        raise AssertionError(
            f"после регистрации нет страницы «Профили». URL={page.url}; на экране: {page.locator('main').inner_text()[:400]!r}; "
            f"консоль: {page.problems}; токен: {page.evaluate('!!localStorage.getItem(\'relocate_token\')')}") from e


def fill_profile(page, name="Базовый", income="3000", savings="8 000,50", expenses="1000", age="28"):
    page.get_by_label("Название профиля").fill(name)
    page.get_by_label("Доход сейчас").fill(income)
    page.get_by_label("Сбережения, USD").fill(savings)
    page.get_by_label("Расходы сейчас").fill(expenses)
    page.get_by_label("Возраст").fill(age)


def make_admin(db, email="ui@example.com"):
    db.execute("UPDATE users SET role = 'admin' WHERE email = %s", (email,))


def add_indicator(page, country="Казахстан", cost="604,20", rent="396,30", salary="748", tax="10", days="30"):
    page.get_by_label("Стоимость жизни одного человека").fill(cost)
    page.get_by_label("Аренда 1-комнатной").fill(rent)
    page.get_by_label("Средняя зарплата").fill(salary)
    page.get_by_label("Ставка налога").fill(tax)
    page.get_by_label("Срок безвиза").fill(days)
    page.get_by_label("Ссылка на источник").fill(SRC)
    page.get_by_role("button", name="Сохранить показатели").click()


def count(db, table):
    return db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def go(page, section):
    page.get_by_role("link", name=section, exact=True).click()


def prepare_world(page, db):
    """Пользователь-админ, профиль и показатели Казахстана; возвращает страницу «Оценка»."""
    ui_register(page)
    make_admin(db)
    page.get_by_role("button", name="Новый профиль").click()
    fill_profile(page)
    page.get_by_role("button", name="Сохранить профиль").click()
    page.get_by_text("Профиль сохранён").wait_for()
    page.reload()
    go(page, "Страны")
    page.get_by_label("Страна", exact=True).first.select_option(label="Казахстан")
    add_indicator(page)
    page.get_by_text("Показатели сохранены").wait_for()
    go(page, "Оценка")
    page.get_by_label("Страна").select_option(label="Казахстан (KZ)")
    page.get_by_label("Ожидаемый доход").fill("2000")


# ---------------------------------------------------------------- тесты

def test_login_page_and_registration_flow(page, db):
    assert page.get_by_role("heading", name="Вход").is_visible()
    page.get_by_role("button", name="Войти").click()                    # пустая форма: подсказки, а не запрос
    assert page.get_by_text("Введите email").is_visible() and page.get_by_text("Введите пароль").is_visible()
    ui_register(page)
    assert "ui@example.com" in page.locator("#whoami").inner_text()
    page.get_by_text("Профилей пока нет").wait_for()                    # понятное пустое состояние
    assert count(db, "users") == 1
    page.get_by_role("button", name="Выйти").click()
    page.get_by_role("heading", name="Вход").wait_for()
    assert "login" in page.url
    assert page.evaluate("localStorage.getItem('relocate_token')") is None
    assert page.problems == []


def test_wrong_password_shows_error_and_no_session(page):
    ui_register(page)
    page.get_by_role("button", name="Выйти").click()
    page.get_by_label("Email").fill("ui@example.com")
    page.get_by_label("Пароль").fill("wrong-password-123")
    page.get_by_role("button", name="Войти", exact=True).click()
    page.get_by_role("alert").filter(has_text="парол").first.wait_for()
    assert page.evaluate("localStorage.getItem('relocate_token')") is None


def test_invalid_profile_shows_field_errors_and_does_not_claim_success(page, db):
    ui_register(page)
    page.get_by_role("button", name="Новый профиль").click()
    fill_profile(page, name="Плохой", income="abc", savings="-5", expenses="1,234", age="200")
    page.get_by_role("button", name="Сохранить профиль").click()
    assert page.get_by_text("Проверьте выделенные поля.").first.is_visible()
    assert page.get_by_label("Доход сейчас").get_attribute("aria-invalid") == "true"
    assert page.get_by_label("Расходы сейчас").get_attribute("aria-invalid") == "true"
    assert page.get_by_text("Профиль сохранён").count() == 0
    assert count(db, "profiles") == 0
    assert page.get_by_label("Название профиля").input_value() == "Плохой"      # введённое не потеряно
    # ошибки, которые видит только сервер (возраст 200): показаны у своего поля
    fill_profile(page, name="Плохой", income="3000", savings="8000", expenses="1000", age="200")
    page.get_by_role("button", name="Сохранить профиль").click()
    page.locator("[data-field='age'] .err").filter(has_text="Не больше").wait_for()
    assert count(db, "profiles") == 0


def test_profile_crud_in_browser(page, db):
    ui_register(page)
    page.get_by_role("button", name="Новый профиль").click()
    fill_profile(page)
    page.get_by_role("button", name="Сохранить профиль").click()
    page.get_by_text("Профиль сохранён").wait_for()
    row = page.get_by_role("row", name="Базовый")
    assert "8 000,50" in row.inner_text().replace("\xa0", " ")                                       # «8 000,50» понят как 8000.50
    assert str(db.execute("SELECT savings_usd FROM profiles").fetchone()[0]) == "8000.50"
    row.get_by_role("button", name="Изменить").click()
    page.get_by_label("Название профиля").fill("Переименован")
    page.get_by_role("button", name="Сохранить профиль").click()
    page.get_by_role("row", name="Переименован").wait_for()
    page.once("dialog", lambda d: d.accept())
    page.get_by_role("row", name="Переименован").get_by_role("button", name="В архив").click()
    page.get_by_text("Профилей пока нет").wait_for()
    assert db.execute("SELECT archived_at IS NOT NULL FROM profiles").fetchone()[0] is True   # не удалён физически
    assert page.problems == []


def test_user_text_is_rendered_as_text_not_html(page, db):
    ui_register(page)
    page.get_by_role("button", name="Новый профиль").click()
    fill_profile(page, name="<img src=x onerror=\"window.__xss=1\">")
    page.get_by_role("button", name="Сохранить профиль").click()
    page.get_by_text("Профиль сохранён").wait_for()
    page.locator("td", has_text="<img src=x").wait_for()                          # имя показано буквально, как текст
    assert page.locator("td", has_text="<img src=x").count() == 1
    assert page.locator("main img").count() == 0
    assert page.evaluate("window.__xss") is None


def test_assessment_preview_save_history_and_lost_response_retry(page, db):
    prepare_world(page, db)

    page.get_by_role("button", name="Рассчитать (без сохранения)").click()
    page.get_by_text("Это расчёт без сохранения").wait_for()
    assert page.locator("#result .badge").first.is_visible()
    assert count(db, "assessments") == 0                                        # предпросмотр ничего не пишет

    # запрос доходит до сервера, а ответ теряется
    keys = []
    page.on("request", lambda r: r.method == "POST" and r.url.endswith("/assessments")
            and keys.append(r.headers.get("idempotency-key")))

    def lose_response(route):
        if route.request.method == "POST":
            route.fetch()                                                       # сервер обработал запрос
            route.abort()                                                       # браузер ответа не получил
        else:
            route.continue_()
    page.route("**/assessments", lose_response)
    page.get_by_role("button", name="Рассчитать и сохранить").click()
    page.get_by_text("неизвестно, сохранилась ли оценка").wait_for()
    assert page.get_by_text("Оценка сохранена").count() == 0                    # уверенного «сохранено» нет
    assert count(db, "assessments") == 1                                        # а в БД оценка есть

    # повтор кнопкой: тот же ключ, дубля нет
    page.unroute("**/assessments")
    page.get_by_role("button", name="Рассчитать и сохранить").click()
    page.get_by_text("уже была сохранена ранее").wait_for()
    assert count(db, "assessments") == 1 and count(db, "assessment_items") == 4
    assert len(keys) == 2 and keys[0] == keys[1] and keys[0]

    # изменили сумму: это уже другой запрос, другой ключ, вторая оценка
    page.get_by_label("Ожидаемый доход").fill("2500")
    page.get_by_role("button", name="Рассчитать и сохранить").click()
    page.get_by_text("Оценка сохранена").wait_for()
    assert count(db, "assessments") == 2 and keys[2] != keys[0]

    go(page, "История")
    page.get_by_role("row", name="KZ").first.wait_for()
    assert page.get_by_role("row").filter(has_text="KZ").count() == 2
    page.get_by_role("row").filter(has_text="KZ").first.get_by_role("button", name="Открыть").click()
    page.get_by_role("heading", name="Оценка №").wait_for()
    assert page.problems == [] or all("ERR_FAILED" in p or "Failed to load resource" in p for p in page.problems)


def test_server_error_shows_error_and_nothing_saved(page, db):
    prepare_world(page, db)
    page.route("**/assessments", lambda r: r.fulfill(status=500, json={"detail": "boom"}) if r.request.method == "POST" else r.continue_())
    page.get_by_role("button", name="Рассчитать и сохранить").click()
    page.get_by_text("Ошибка на сервере").wait_for()
    assert page.get_by_text("Оценка сохранена").count() == 0
    assert count(db, "assessments") == 0
    assert page.get_by_label("Ожидаемый доход").input_value() == "2000"         # ввод сохранён
    assert page.get_by_role("button", name="Рассчитать и сохранить").is_enabled()  # кнопка снова доступна


def test_button_is_disabled_while_saving(page, db):
    prepare_world(page, db)

    def slow(route):
        if route.request.method == "POST":
            time.sleep(1.0)
        route.continue_()
    page.route("**/assessments", slow)
    btn = page.get_by_role("button", name="Рассчитать и сохранить")
    btn.click()
    page.get_by_role("button", name="Сохраняем…").wait_for()
    assert page.get_by_role("button", name="Сохраняем…").is_disabled()           # двойной клик невозможен
    page.get_by_text("Оценка сохранена").wait_for()
    assert count(db, "assessments") == 1


def test_expired_session_returns_to_login_with_message(page, db):
    ui_register(page)
    page.evaluate("localStorage.setItem('relocate_token', 'expired.invalid.token')")
    page.reload()
    page.get_by_role("heading", name="Вход").wait_for()
    page.get_by_text("Сессия истекла").wait_for()
    assert page.evaluate("localStorage.getItem('relocate_token')") is None


def test_network_failure_on_start_keeps_session_and_offers_retry(page, db):
    ui_register(page)
    token = page.evaluate("localStorage.getItem('relocate_token')")
    page.route("**/me", lambda r: r.abort())
    page.reload()
    page.get_by_role("button", name="Повторить").wait_for()
    assert page.get_by_role("heading", name="Вход").count() == 0               # не выкидываем на вход из-за сети
    assert page.evaluate("localStorage.getItem('relocate_token')") == token     # и не стираем токен
    page.unroute("**/me")
    page.get_by_role("button", name="Повторить").click()
    page.get_by_role("heading", name="Профили").wait_for()


def test_compare_page_sorts_and_marks_missing_data(page, db):
    prepare_world(page, db)
    go(page, "Сравнение")
    page.get_by_role("heading", name="Все страны сразу").wait_for()
    page.get_by_label("Ожидаемый доход").fill("2000")
    page.get_by_role("button", name="Сравнить").click()
    page.get_by_role("row").filter(has_text="Казахстан").wait_for()
    assert page.get_by_role("row").filter(has_text="Нет данных").count() == 5
    first_row = page.locator("tbody tr").first.inner_text()
    assert "Казахстан" in first_row                                            # страна с данными выше стран без данных
    page.get_by_role("button", name="Страна").click()
    assert page.locator("th[aria-sort='ascending']").count() == 1


def test_non_admin_has_no_edit_forms_and_admin_has(page, db):
    ui_register(page)
    go(page, "Страны")
    page.get_by_text("Вносить и менять показатели может только администратор").wait_for()
    assert page.get_by_role("button", name="Сохранить показатели").count() == 0
    make_admin(db)
    page.reload()
    go(page, "Страны")
    page.get_by_role("button", name="Сохранить показатели").wait_for()
    assert "(admin)" in page.locator("#whoami").inner_text()


def test_indicator_form_requires_days_for_visa_free(page, db):
    ui_register(page)
    make_admin(db)
    page.reload()
    go(page, "Страны")
    add_indicator(page, days="")
    page.locator("[data-field='visa_free_days'] .err").filter(has_text="срок в днях").wait_for()
    assert count(db, "country_indicators") == 0


@pytest.mark.parametrize("width", [360, 390])
def test_no_horizontal_page_scroll_on_phone(browser, base_url, db, width):
    ctx = browser.new_context(viewport={"width": width, "height": 800}, is_mobile=True, has_touch=True, locale="ru-RU")
    pg = ctx.new_page()
    pg.set_default_timeout(8000)
    pg.goto(base_url + "/")
    pg.get_by_role("heading", name="Вход").wait_for()
    ui_register(pg)
    for section in ("Профили", "Оценка", "История", "Сравнение", "Страны"):
        go(pg, section)
        pg.wait_for_timeout(300)
        overflow = pg.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        assert overflow <= 1, f"{section}: страница шире экрана на {overflow}px при ширине {width}"
    ctx.close()


def test_only_http_links_become_clickable(page):
    """safeLink: адрес источника из БД не должен превращаться в javascript: или data: ссылку."""
    got = page.evaluate("""() => ['javascript:alert(1)', 'data:text/html,x', 'vbscript:x', 'не ссылка',
        'https://www.numbeo.com/a?b=1', 'http://example.com'].map((u) => {
        const el = safeLink(u, 'ссылка');
        return [el.tagName, el.getAttribute('href'), el.getAttribute('rel')];
    })""")
    assert [g[0] for g in got] == ["SPAN", "SPAN", "SPAN", "SPAN", "A", "A"]
    assert got[4][1] == "https://www.numbeo.com/a?b=1" and got[4][2] == "noopener noreferrer"


def test_no_technical_garbage_on_any_screen(page, db):
    """На экранах не должно быть «null», «undefined», «NaN», «[object Object]» (найдено на странице «Профили»)."""
    prepare_world(page, db)
    page.get_by_role("button", name="Рассчитать и сохранить").click()
    page.get_by_text("Оценка сохранена").wait_for()
    for section, heading in (("Профили", "Профили"), ("Оценка", "Оценка"), ("История", "История оценок"),
                             ("Сравнение", "Сравнение стран"), ("Страны", "Страны и показатели")):
        go(page, section)
        page.get_by_role("heading", name=heading, exact=True).wait_for()
        page.wait_for_timeout(300)
        text = page.locator("main").inner_text()
        for bad in ("null", "undefined", "NaN", "[object", "Infinity"):
            assert bad not in text, f"на экране «{section}» найден технический мусор: {bad!r}"
    go(page, "Профили")
    page.get_by_role("row", name="Базовый").get_by_role("button", name="Изменить").click()
    page.get_by_role("button", name="Сохранить профиль").wait_for()
    assert "null" not in page.locator("main").inner_text()

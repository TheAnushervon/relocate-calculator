"""Статика интерфейса: раздача, заголовки безопасности, отсутствие небезопасных приёмов."""
import re
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "app" / "static"


def test_root_redirects_to_ui(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code in (302, 307) and r.headers["location"] == "/ui/"


def test_ui_index_is_served_with_security_headers(client):
    r = client.get("/ui/")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    csp = r.headers["content-security-policy"]
    assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp and "object-src 'none'" in csp
    assert "unsafe-inline" not in csp and "unsafe-eval" not in csp
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "no-referrer"


def test_assets_are_served(client):
    js, css = client.get("/ui/app.js"), client.get("/ui/style.css")
    assert js.status_code == 200 and "javascript" in js.headers["content-type"]
    assert css.status_code == 200 and "css" in css.headers["content-type"]
    assert "content-security-policy" in js.headers


def test_swagger_and_api_are_not_affected_by_ui_policy(client):
    docs = client.get("/docs")
    assert docs.status_code == 200 and "content-security-policy" not in docs.headers   # Swagger грузит скрипты с CDN
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/profiles").status_code == 401        # маршруты API не перекрыты статикой


def test_static_server_does_not_expose_project_files(client):
    for path in ("/ui/../.env", "/ui/%2e%2e/.env", "/ui/..%2f.env", "/ui/%2e%2e/%2e%2e/.env", "/ui/../app/config.py"):
        r = client.get(path)
        assert r.status_code in (400, 404), (path, r.status_code)
        assert "SECRET_KEY" not in r.text and "POSTGRES_PASSWORD" not in r.text


def test_index_has_no_inline_scripts_styles_or_handlers():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert re.search(r"<script(?![^>]*\bsrc=)", html) is None, "встроенный скрипт нарушил бы политику CSP"
    assert not re.search(r"\sstyle\s*=", html), "встроенные стили нарушили бы политику CSP"
    assert not re.search(r"\son[a-z]+\s*=", html, re.I), "встроенные обработчики событий нарушили бы политику CSP"
    assert 'lang="ru"' in html and 'name="viewport"' in html


def test_javascript_uses_no_dangerous_dom_apis():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
        assert bad not in js, f"в app.js найдено {bad}: данные пользователя должны вставляться только как текст"
    assert not re.search(r"setAttribute\(\s*['\"]style['\"]", js)


def test_favicon_is_served_so_browsers_do_not_log_404(client):
    r = client.get("/favicon.ico", follow_redirects=False)
    assert r.status_code in (302, 307) and r.headers["location"] == "/ui/favicon.svg"
    icon = client.get("/ui/favicon.svg")
    assert icon.status_code == 200 and icon.headers["content-type"].startswith("image/svg+xml")
    assert 'rel="icon"' in (STATIC / "index.html").read_text(encoding="utf-8")


def test_dom_is_replaced_only_through_null_safe_helper():
    """Встроенный replaceChildren(null) выводит на странице слово «null»: используем только setChildren."""
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert js.count(".replaceChildren(") == 1, "replaceChildren допустим только внутри setChildren"
    assert "function setChildren" in js and "!== null" in js


def test_ui_files_are_revalidated_so_old_design_is_not_served_from_cache(client):
    for path in ("/ui/", "/ui/app.js", "/ui/style.css"):
        r = client.get(path)
        assert r.status_code == 200 and r.headers["cache-control"] == "no-cache", path
        assert r.headers.get("etag"), path                                  # без ETag no-cache каждый раз качал бы файл заново
    first = client.get("/ui/style.css")
    again = client.get("/ui/style.css", headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304                                          # файл не изменился: передавать его заново не нужно

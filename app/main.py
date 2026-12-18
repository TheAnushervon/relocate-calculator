"""Точка входа FastAPI: uvicorn app.main:app"""
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.config import get_settings
from app.db import make_pool
from app.routers import assessments, auth, compare, countries, profiles

STATIC_DIR = Path(__file__).resolve().parent / "static"

# Интерфейс не использует встроенные скрипты и стили: всё грузится только с нашего же адреса.
UI_CSP = "default-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()  # падает сразу, если окружение не настроено
    app.state.pool = make_pool(settings.database_url)
    try:
        yield
    finally:
        app.state.pool.close()


def create_app() -> FastAPI:
    app = FastAPI(title="Релокейт-калькулятор", lifespan=lifespan)
    app.include_router(auth.router)
    app.include_router(profiles.router)
    app.include_router(countries.router)
    app.include_router(assessments.router)
    app.include_router(compare.router)

    @app.middleware("http")
    async def ui_security_headers(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/ui"):  # Swagger (/docs) подключает скрипты с CDN, ему политику не ставим
            response.headers["Content-Security-Policy"] = UI_CSP
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["Referrer-Policy"] = "no-referrer"
            # браузер каждый раз сверяется с сервером (ETag): после обновления интерфейса не остаётся старый вид из кэша
            response.headers["Cache-Control"] = "no-cache"
        return response

    @app.get("/health")
    def health():
        with app.state.pool.connection() as conn:
            conn.execute("SELECT 1")
        return {"status": "ok"}

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        return RedirectResponse("/ui/favicon.svg")

    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse("/ui/")

    app.mount("/ui", StaticFiles(directory=STATIC_DIR, html=True), name="ui")
    return app


app = create_app()

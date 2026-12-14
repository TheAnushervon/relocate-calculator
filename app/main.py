"""Точка входа FastAPI: uvicorn app.main:app"""
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.config import get_settings
from app.db import make_pool
from app.routers import assessments, auth, countries, profiles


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

    @app.get("/health")
    def health():
        with app.state.pool.connection() as conn:
            conn.execute("SELECT 1")
        return {"status": "ok"}

    return app


app = create_app()

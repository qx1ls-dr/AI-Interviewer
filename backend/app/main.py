"""FastAPI. Изолируем демонстрацию от режима сбора ответов."""

import hashlib
from collections import OrderedDict
from contextlib import asynccontextmanager
from pathlib import Path
from weakref import WeakValueDictionary

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy.exc import SQLAlchemyError

from app import __version__, access
from app.api.admin import router as admin_router
from app.api.analysis import router as analysis_router
from app.api.health import router as health_router
from app.api.interview import router as interview_router
from app.api.surveys import router as surveys_router
from app.config import Settings, get_settings
from app.database import create_database_engine, create_tables
from app.llm.factory import create_llm_provider
from app.llm.gigachat import (
    GigaChatProvider,
    GigaChatRateLimitError,
    GigaChatResponseError,
    survey_context,
)
from app.llm.provider import LLMProvider, LLMResponseError
from app.llm.queue import QueueBusyError
from app.models import Base
from app.privacy.anonymize import PrivacyMiddleware, configure_privacy
from app.records import PRIVATE_TABLES


def create_app(
    database_url: str | None = None,
    llm_provider: LLMProvider | None = None,
    crisis_contacts: str | None = None,
    *,
    settings: Settings | None = None,
) -> FastAPI:
    cfg = settings or get_settings()
    url = database_url or cfg.analytics_database_url or cfg.database_url
    identity_url = cfg.identity_database_url or (
        url + ".identity.sqlite3"
        if url.startswith("sqlite:///") and ":memory:" not in url
        else "sqlite://"
    )
    production = cfg.app_env in {"pilot", "production"}
    if production and (
        not cfg.analytics_database_url
        or not cfg.identity_database_url
        or not url.startswith(("postgresql://", "postgresql+psycopg://"))
        or not identity_url.startswith(("postgresql://", "postgresql+psycopg://"))
        or not cfg.crisis_contacts.strip()
        or not cfg.retention_days
        or cfg.retention_days < 1
        or url == identity_url
        or not cfg.redis_url
        or cfg.llm_provider != "gigachat"
    ):
        raise ValueError("Проверьте PostgreSQL, Redis, GigaChat, CRISIS_CONTACTS и RETENTION_DAYS")
    if not url.startswith("sqlite") and not cfg.identity_database_url:
        raise ValueError("Задайте IDENTITY_DATABASE_URL")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        state = app.state
        state.settings = cfg
        if production and not cfg.consent_file:
            raise ValueError("Для пилота нужен утверждённый текст CONSENT_FILE")
        state.consent = (
            Path(cfg.consent_file).read_text(encoding="utf-8-sig").strip()
            if cfg.consent_file
            else "Условия демонстрационного опроса\n\n"
            "Используйте только вымышленные ответы. Участие добровольное. "
            "Ответы сохраняются для анализа. В режиме GigaChat обезличенный текст передаётся "
            "модели для уточнений, резюме и сводки. В режиме fake модель не вызывается. "
            "До начала анализа ответы можно удалить на странице интервью. "
            "В открытом демо результаты доступны всем, у кого есть доступ к приложению."
        )
        if not state.consent:
            raise ValueError("CONSENT_FILE пуст")
        state.consent_version = hashlib.sha256(state.consent.encode()).hexdigest()
        state.locks = WeakValueDictionary()
        state.openings = OrderedDict()
        state.database_engine = create_database_engine(url)
        state.identity_engine = create_database_engine(identity_url)
        try:
            if (
                cfg.identity_database_url
                and url == identity_url
                and url not in {"sqlite://", "sqlite:///:memory:"}
            ):
                raise ValueError("Для identity и analytics нужны разные подключения")
            create_tables(state.database_engine)
            Base.metadata.create_all(state.identity_engine, tables=PRIVATE_TABLES)
            access.bootstrap_access(app, cfg)
            state.redactor = configure_privacy(cfg)
            state.llm_provider = llm_provider or (
                GigaChatProvider(cfg)
                if cfg.llm_provider == "gigachat"
                else create_llm_provider("fake")
            )
            if isinstance(state.llm_provider, GigaChatProvider):
                state.llm_provider.engine = state.database_engine
            state.crisis_contacts = crisis_contacts or cfg.crisis_contacts
            yield
        finally:
            provider = getattr(state, "llm_provider", None)
            if hasattr(provider, "aclose"):
                await provider.aclose()
            state.database_engine.dispose()
            state.identity_engine.dispose()

    app = FastAPI(
        title="AI-интервьюер",
        version=__version__,
        lifespan=lifespan,
        docs_url=None if production else "/docs",
        redoc_url=None,
    )
    app.add_middleware(PrivacyMiddleware)

    @app.exception_handler(SQLAlchemyError)
    async def storage_unavailable(request: Request, exc: SQLAlchemyError):
        return JSONResponse(
            status_code=503,
            content={"detail": "Не удалось сохранить или прочитать данные. Повторите попытку."},
        )

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422, content={"detail": "Проверьте заполнение полей и длину ответа."}
        )

    @app.exception_handler(QueueBusyError)
    async def busy(request: Request, exc: QueueBusyError):
        return JSONResponse(
            status_code=503,
            headers={"Retry-After": "5"},
            content={"detail": "Интервьюер занят. Повторите попытку через несколько секунд."},
        )

    async def unavailable(request: Request, exc: Exception):
        status = 429 if isinstance(exc, GigaChatRateLimitError) else 502
        return JSONResponse(
            status_code=status,
            content={
                "detail": "Лимит GigaChat исчерпан. Повторите позже."
                if status == 429
                else "Не удалось получить ответ модели. Повторите попытку."
            },
        )

    for error in (LLMResponseError, GigaChatResponseError, GigaChatRateLimitError, TimeoutError):
        app.add_exception_handler(error, unavailable)

    @app.middleware("http")
    async def prevent_caching(request: Request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.get("/api/consent", response_class=PlainTextResponse)
    def consent(request: Request):
        return request.app.state.consent

    @app.get("/api/config")
    def config(request: Request):
        return dict(
            auth_required=request.app.state.auth_required,
            provider=cfg.llm_provider,
            version=__version__,
        )

    async def usage_scope(request: Request):
        from sqlalchemy.orm import Session

        from app.models import InterviewSession

        params = request.path_params
        raw = str(params.get("survey_id", "0"))
        sid = int(raw) if raw.isascii() and raw.isdigit() and len(raw) < 19 else 0
        raw = str(params.get("session_id", ""))
        if raw.isascii() and raw.isdigit() and len(raw) < 19:
            with Session(request.app.state.database_engine) as db:
                session = db.get(InterviewSession, int(raw))
                if session:
                    sid = session.survey_id
        token = survey_context.set(sid)
        try:
            yield
        finally:
            survey_context.reset(token)

    for router in (
        admin_router,
        health_router,
        access.router,
        analysis_router,
        surveys_router,
        interview_router,
    ):
        app.include_router(
            router, prefix="/api", dependencies=[Depends(access.check_origin), Depends(usage_scope)]
        )
    return app


app = create_app()

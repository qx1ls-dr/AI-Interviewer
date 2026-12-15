"""Одинаковая обработка закрытого опроса в HTTP-запросе и в RQ."""

import asyncio

from redis import Redis
from redis.exceptions import RedisError
from rq import Queue
from rq.exceptions import NoSuchJobError
from rq.job import Callback, Job
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.analysis.summary import SurveySummary, analyze_survey
from app.config import get_settings
from app.database import create_database_engine
from app.llm.factory import create_llm_provider
from app.llm.gigachat import survey_context
from app.llm.provider import LLMProvider
from app.models import Survey
from app.privacy.anonymize import configure_privacy, privacy_scope
from app.records import Plan


def _current(survey_id: int, job_id: str):
    return update(Plan).where(
        Plan.survey_id == survey_id,
        Plan.state == "analyzing",
        Plan.job_id == job_id,
    )


def mark_failed(database: Session, survey_id: int, job_id: str) -> None:
    database.rollback()
    database.execute(_current(survey_id, job_id).values(state="error", job_id=None))
    database.commit()


async def process_analysis(
    database: Session,
    provider: LLMProvider,
    survey_id: int,
    job_id: str,
    *,
    protected: bool,
    model: str,
) -> SurveySummary:
    # В PostgreSQL ожидаем фиксации запуска, даже если RQ забрал задачу сразу.
    plan = database.get(Plan, survey_id, populate_existing=True, with_for_update=True)
    survey = database.get(Survey, survey_id)
    if not survey or not plan or plan.state != "analyzing" or plan.job_id != job_id:
        raise RuntimeError("Задача анализа устарела")
    try:
        report = await analyze_survey(database, provider, survey, protected=protected, model=model)
        saved = database.execute(
            _current(survey_id, job_id).values(
                state="ready",
                job_id=None,
                report=report.model_dump(mode="json"),
                analyzed_at=report.analyzed_at,
            )
        )
        if not saved.rowcount:
            raise RuntimeError("Задача анализа устарела")
        database.commit()
        return report
    except Exception:
        mark_failed(database, survey_id, job_id)
        raise


async def _worker(survey_id: int, job_id: str, protected: bool) -> None:
    settings = get_settings()
    engine = create_database_engine(settings.analytics_database_url or settings.database_url)
    token = survey_context.set(survey_id)
    try:
        with Session(engine) as database, privacy_scope(configure_privacy(settings)):
            provider = create_llm_provider(settings.llm_provider)
            provider.engine = engine
            try:
                await process_analysis(
                    database,
                    provider,
                    survey_id,
                    job_id,
                    protected=protected or settings.protected,
                    model=settings.gigachat_model,
                )
            finally:
                if hasattr(provider, "aclose"):
                    await provider.aclose()
    finally:
        survey_context.reset(token)
        engine.dispose()


def run_analysis_job(survey_id: int, job_id: str, protected: bool) -> None:
    try:
        asyncio.run(_worker(survey_id, job_id, protected))
    except Exception:
        # В журнал RQ не должны попасть тела запросов и внутренние ошибки SDK.
        raise RuntimeError("Анализ опроса не завершён") from None


def _failed_job(job, *_args) -> None:
    """Обрабатывает в том числе таймаут RQ и сбой до запуска модели."""
    settings = get_settings()
    engine = create_database_engine(settings.analytics_database_url or settings.database_url)
    try:
        with Session(engine) as database:
            mark_failed(database, job.args[0], job.id)
    finally:
        engine.dispose()


def enqueue(redis_url: str, survey_id: int, job_id: str, protected: bool) -> None:
    with Redis.from_url(redis_url, socket_connect_timeout=5, socket_timeout=5) as connection:
        Queue("analysis", connection=connection).enqueue(
            run_analysis_job,
            survey_id,
            job_id,
            protected,
            job_id=job_id,
            job_timeout=3600,
            result_ttl=0,
            on_failure=Callback(_failed_job),
        )


def job_lost(redis_url: str, job_id: str) -> bool:
    """Недоступность Redis ещё не означает, что задача утрачена."""
    try:
        with Redis.from_url(redis_url, socket_connect_timeout=2, socket_timeout=2) as connection:
            status = Job.fetch(job_id, connection=connection).get_status()
            return status in {"failed", "stopped", "canceled", "finished"}
    except NoSuchJobError:
        return True
    except RedisError:
        return False

"""Запуск, просмотр и выгрузка анализа с проверкой владельца опроса."""

from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request, Response
from sqlalchemy import update
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.analysis.export import pdf_report, xlsx_report
from app.analysis.jobs import enqueue, job_lost, mark_failed, process_analysis
from app.analysis.summary import (
    NoCompletedInterviewsError,
    SurveySummary,
    analyze_survey,
    eligible_sessions,
)
from app.api.dependencies import DatabaseDependency, LLMProviderDependency
from app.api.policy import audit, owned
from app.models import Survey
from app.privacy.anonymize import anonymize_text
from app.records import Plan

router = APIRouter()


def _status(database: Session, survey: Survey, plan: Plan | None, protected: bool) -> SurveySummary:
    if protected and (not plan or plan.state in {"draft", "published"}):
        raise HTTPException(409, "Сначала закройте опрос")
    threshold = max(5, plan.threshold) if protected and plan else 1
    if plan and plan.state in {"ready", "archived"} and plan.report:
        report = SurveySummary.model_validate(plan.report)
        if report.threshold < threshold or report.completed_interviews < threshold:
            raise HTTPException(409, "Недостаточно интервью для публикации")
        report.state = plan.state
        return report
    return SurveySummary(
        survey_id=survey.id,
        title=anonymize_text(survey.title),
        state=plan.state if plan else "published",
        completed_interviews=len(eligible_sessions(database, survey, protected)),
        threshold=threshold,
    )


@router.get("/surveys/{survey_id}/analysis")
def get_analysis(survey_id: int, request: Request, database: DatabaseDependency) -> SurveySummary:
    survey = owned(database, request, survey_id)
    plan = database.get(Plan, survey_id)
    redis_url = request.app.state.settings.redis_url
    if plan and plan.state == "analyzing" and redis_url and plan.job_id:
        job_id = plan.job_id
        if job_lost(redis_url, job_id):
            # CAS не перезапишет уже готовый отчёт или повторно запущенную задачу.
            mark_failed(database, survey_id, job_id)
    return _status(database, survey, plan, request.app.state.auth_required)


@router.post("/surveys/{survey_id}/analysis")
async def analyze_survey_endpoint(
    survey_id: int,
    request: Request,
    database: DatabaseDependency,
    provider: LLMProviderDependency,
) -> SurveySummary:
    survey = owned(database, request, survey_id)
    protected = request.app.state.auth_required
    settings = request.app.state.settings
    plan = database.get(Plan, survey_id, with_for_update=True)
    status = _status(database, survey, plan, protected)
    if status.state in {"analyzing", "ready", "archived"}:
        return status
    if status.completed_interviews < status.threshold:
        raise HTTPException(400, f"Нужно не менее {status.threshold} завершённых интервью")

    # В локальном демо допускается предварительный просмотр без закрытия и кэша.
    if not protected and (not plan or plan.state == "published"):
        return await analyze_survey(database, provider, survey, model=settings.gigachat_model)

    job_id = uuid4().hex
    claimed = database.execute(
        update(Plan)
        .where(Plan.survey_id == survey_id, Plan.state.in_(["closed", "error"]))
        .values(state="analyzing", job_id=job_id, report=None, analyzed_at=None)
    )
    if not claimed.rowcount:
        raise HTTPException(409, "Опрос недоступен для анализа")

    def dispatch():
        # Освобождаем блокировку плана прямо в потоке постановки задачи.
        # Конкурирующий запрос может ожидать её в основном цикле событий.
        try:
            audit(request, "analysis_started", survey_id)
            if settings.redis_url:
                enqueue(settings.redis_url, survey_id, job_id, protected)
            database.commit()
        except Exception:
            database.rollback()
            raise HTTPException(503, "Не удалось запустить анализ. Повторите запуск.") from None

    await run_in_threadpool(dispatch)
    if settings.redis_url:
        status.state = "analyzing"
        return status
    try:
        return await process_analysis(
            database,
            provider,
            survey_id,
            job_id,
            protected=protected,
            model=settings.gigachat_model,
        )
    except NoCompletedInterviewsError as error:
        raise HTTPException(400, str(error)) from error


@router.get("/surveys/{survey_id}/export")
def export_analysis(
    survey_id: int,
    format: Literal["pdf", "xlsx"],
    request: Request,
    database: DatabaseDependency,
) -> Response:
    survey = owned(database, request, survey_id)
    plan = database.get(Plan, survey_id)
    report = _status(database, survey, plan, request.app.state.auth_required)
    if not plan or not plan.report or report.state not in {"ready", "archived"}:
        raise HTTPException(409, "Для выгрузки нужен готовый отчёт по закрытому опросу")
    if format == "pdf":
        try:
            data = pdf_report(report)
        except FileNotFoundError as error:
            raise HTTPException(503, str(error)) from error
        media_type = "application/pdf"
    else:
        data = xlsx_report(report)
        media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    audit(request, "export_" + format, survey_id)
    return Response(
        data,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="survey-{survey_id}.{format}"',
            "Cache-Control": "no-store",
        },
    )

"""Метрики без содержимого сообщений."""

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.access import require_admin
from app.api.dependencies import DatabaseDependency, LLMProviderDependency
from app.api.policy import audit
from app.records import Event, Plan, Usage

router = APIRouter(prefix="/admin")


class Limit(BaseModel):
    token_limit: int = Field(ge=0, le=1_000_000_000)


@router.get("/stats")
def stats(request: Request, database: DatabaseDependency):
    require_admin(request)
    cfg = request.app.state.settings
    with Session(request.app.state.identity_engine) as private:
        events = [
            dict(action=e.action, survey_id=e.survey_id, created_at=e.created_at)
            for e in private.scalars(select(Event).order_by(Event.id.desc()).limit(100))
        ]
    q = (
        select(
            func.coalesce(Plan.survey_id, Usage.survey_id),
            Plan.token_limit,
            func.count(Usage.id),
            func.sum(Usage.input_tokens),
            func.sum(Usage.output_tokens),
            func.sum(case((Usage.error, 1), else_=0)),
            func.avg(Usage.elapsed_ms),
            func.sum(case((Usage.retry, 1), else_=0)),
        )
        .select_from(Plan)
        .outerjoin(Usage, Usage.survey_id == Plan.survey_id, full=True)
        .group_by(Plan.survey_id, Usage.survey_id, Plan.token_limit)
    )
    usage = [
        dict(
            survey_id=sid,
            token_limit=limit or cfg.token_limit,
            requests=n,
            tokens=(i or 0) + (o or 0),
            input_tokens=i or 0,
            output_tokens=o or 0,
            errors=errors,
            estimated_rub=round(((i or 0) + (o or 0)) * cfg.rub_per_million_tokens / 1_000_000, 4)
            if cfg.rub_per_million_tokens is not None
            else None,
            mean_ms=int(ms or 0),
            retries=retries,
        )
        for sid, limit, n, i, o, errors, ms, retries in database.execute(q)
    ]
    return dict(model=cfg.gigachat_model, provider=cfg.llm_provider, events=events, usage=usage)


@router.patch("/limits/{survey_id}")
def limits(survey_id: int, form: Limit, request: Request, database: DatabaseDependency):
    require_admin(request)
    plan = database.get(Plan, survey_id)
    if not plan:
        raise HTTPException(404, "Опрос не найден")
    plan.token_limit = form.token_limit
    database.commit()
    audit(request, "limit", survey_id)
    return form


@router.post("/check")
async def check(request: Request, provider: LLMProviderDependency):
    require_admin(request)
    if request.app.state.settings.llm_provider == "gigachat":
        await provider.get_response([{"role": "user", "content": "Ответь одним словом OK."}])
    return {"ok": True, "provider": request.app.state.settings.llm_provider}

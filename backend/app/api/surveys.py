"""Кабинет организатора, публикация и одноразовые приглашения."""

import json
import re
import secrets
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.analysis.summary import has_answer
from app.api.dependencies import DatabaseDependency, LLMProviderDependency
from app.api.policy import actor, audit, check_open, digest, owned
from app.interview.rules import OPTIONS, question_key
from app.llm.fake import FakeProvider
from app.models import InterviewSession, Survey
from app.privacy.anonymize import anonymize_text
from app.records import Invite, Owner, Participation, Plan, now

router = APIRouter()
DEFAULT_TOPICS = [
    "Качество преподавания",
    "Доступность объяснений",
    "Практические занятия",
    "Учебные материалы",
    "Нагрузка",
    "Расписание",
    "Обратная связь",
    "Организация обучения",
    "Прочее",
]
PLAN_PROMPT = (Path(__file__).parents[1] / "llm/prompts/plan.md").read_text(encoding="utf-8")


class Questions(BaseModel):
    questions: list[str] = Field(min_length=3, max_length=5)

    @field_validator("questions")
    @classmethod
    def clean(cls, values):
        if any(not q.strip() or len(q) > 500 for q in values):
            raise ValueError("Вопрос должен содержать от 1 до 500 символов")
        return [q.strip() for q in values]


class GeneratedQuestions(Questions):
    """Проверяем предложения модели, сохраняя ручные формулировки организатора."""

    @field_validator("questions")
    @classmethod
    def open_questions(cls, values):
        result = {}
        for value in values:
            # Модель иногда дописывает к открытому вопросу список подсказок.
            text = re.sub(r"\s*\([^()]*?(?:,|\bили\b)[^()]*\)\s*\?$", "?", value)
            if text.count("?") != 1 or not text.endswith("?") or OPTIONS.search(text):
                continue
            if re.search(r"\bи (?:что|как|какие|почему|насколько)\b", text, re.I):
                continue
            key = question_key(text)
            if key:
                result.setdefault(key, text)
        if len(result) < 3:
            raise ValueError("Нужны три разных открытых вопроса")
        return list(result.values())


class Goal(BaseModel):
    goal: str = Field(min_length=1, max_length=2000)
    course: str = Field(default="", max_length=200)

    @field_validator("goal")
    @classmethod
    def clean_goal(cls, value):
        if not value.strip():
            raise ValueError("Введите цель")
        return value.strip()


class SurveyCreate(Questions, Goal):
    title: str = Field(min_length=1, max_length=200)
    threshold: int = Field(default=5, ge=5, le=500)
    max_clarifications: int = Field(default=1, ge=0, le=2)
    deadline: datetime | None = None
    codebook: list[str] = Field(
        default_factory=lambda: DEFAULT_TOPICS.copy(), min_length=1, max_length=30
    )

    @field_validator("title")
    @classmethod
    def clean_title(cls, v):
        if not v.strip():
            raise ValueError("Введите название")
        return v.strip()

    @field_validator("deadline")
    @classmethod
    def clean_deadline(cls, v):
        if v and not v.tzinfo:
            raise ValueError("Нужен часовой пояс")
        return v.astimezone(UTC) if v else None

    @field_validator("codebook")
    @classmethod
    def clean_topics(cls, values):
        topics = list(dict.fromkeys(t.strip() for t in values))
        if any(not t or len(t) > 100 for t in topics):
            raise ValueError("Проверьте список тем")
        return topics


def info(s, p):
    return dict(
        id=s.id,
        title=s.title,
        goal=s.goal,
        questions=s.questions,
        course=p.course if p else "",
        threshold=p.threshold if p else 5,
        deadline=p.deadline.replace(tzinfo=UTC) if p and p.deadline else None,
        max_clarifications=p.max_clarifications if p else 1,
        codebook=p.codebook if p else DEFAULT_TOPICS,
        state=p.state if p else "published",
    )


def apply_form(s, p, form, secure):
    for k, v in form.model_dump().items():
        if secure:
            if isinstance(v, str):
                v = anonymize_text(v)
            elif isinstance(v, list):
                v = [anonymize_text(x) for x in v]
        setattr(s if k in {"title", "goal", "questions"} else p, k, v)


@router.post("/surveys", status_code=201)
def create_survey(form: SurveyCreate, request: Request, database: DatabaseDependency):
    user = actor(request)
    survey = Survey()
    plan = Plan(state="draft" if user else "published")
    apply_form(survey, plan, form, bool(user))
    database.add(survey)
    database.flush()
    plan.survey_id = survey.id
    database.add(plan)
    database.commit()
    if user:
        with Session(request.app.state.identity_engine) as private:
            private.add(Owner(survey_id=survey.id, user_id=user.id))
            private.commit()
    audit(request, "created", survey.id)
    return info(survey, plan)


@router.get("/surveys")
def list_surveys(request: Request, database: DatabaseDependency):
    user = actor(request)
    with Session(request.app.state.identity_engine) as private:
        owners = select(Owner.survey_id)
        if user and user.role != "admin":
            owners = owners.where(Owner.user_id == user.id)
        ids = list(private.scalars(owners))
        invited = dict(
            private.execute(
                select(Invite.survey_id, func.count())
                .where(Invite.revoked.is_(False))
                .group_by(Invite.survey_id)
            ).all()
        )
    q = select(Survey, Plan).outerjoin(Plan, Plan.survey_id == Survey.id).order_by(Survey.id.desc())
    q = q.where(Survey.id.in_(ids) if user else Survey.id.not_in(ids))
    completed = dict(
        database.execute(
            select(InterviewSession.survey_id, func.count())
            .join(Participation, Participation.session_id == InterviewSession.id)
            .where(
                Participation.status == "confirmed",
                InterviewSession.is_crisis.is_(False),
                has_answer(),
            )
            .group_by(InterviewSession.survey_id)
        ).all()
    )
    return [
        dict(
            **info(s, p),
            invited=invited.get(s.id, 0),
            completed=p.report["completed_interviews"]
            if p and p.report
            else completed.get(s.id, 0),
        )
        for s, p in database.execute(q)
    ]


@router.get("/surveys/{survey_id}")
def get_survey(survey_id: int, request: Request, database: DatabaseDependency):
    result = info(owned(database, request, survey_id), database.get(Plan, survey_id))
    if not request.app.state.auth_required:
        return result
    with Session(request.app.state.identity_engine) as private:
        result["invited"] = private.scalar(
            select(func.count())
            .select_from(Invite)
            .where(Invite.survey_id == survey_id, Invite.revoked.is_(False))
        )
    return result


@router.patch("/surveys/{survey_id}")
def edit(survey_id: int, form: SurveyCreate, request: Request, database: DatabaseDependency):
    s = owned(database, request, survey_id)
    p = database.get(Plan, survey_id, with_for_update=True)
    if not p or p.state != "draft":
        raise HTTPException(409, "Изменять можно только черновик")
    apply_form(s, p, form, True)
    database.commit()
    return info(s, p)


@router.post("/surveys/generate-plan")
@router.post("/surveys/{survey_id}/generate-plan")
async def generate(
    form: Goal,
    request: Request,
    database: DatabaseDependency,
    provider: LLMProviderDependency,
    survey_id: int | None = None,
):
    actor(request)
    if survey_id is not None:
        owned(database, request, survey_id)
        database.rollback()
    if isinstance(provider, FakeProvider):
        return Questions(
            questions=[
                "Что вам запомнилось на занятиях?",
                "Какие трудности возникали?",
                "Что вы хотели бы изменить?",
            ]
        )
    data = {k: anonymize_text(v) for k, v in form.model_dump().items()}
    return await provider.get_json_response(
        [
            {"role": "system", "content": PLAN_PROMPT},
            {"role": "user", "content": json.dumps(data, ensure_ascii=False)},
        ],
        GeneratedQuestions,
    )


@router.post("/surveys/{survey_id}/publish")
@router.post("/surveys/{survey_id}/close")
@router.post("/surveys/{survey_id}/archive")
def transition(survey_id: int, request: Request, database: DatabaseDependency):
    s = owned(database, request, survey_id)
    action = request.url.path.split("/")[-1]
    before, after = {
        "publish": (["draft"], "published"),
        "close": (["published"], "closed"),
        "archive": (["ready"], "archived"),
    }[action]
    q = update(Plan).where(Plan.survey_id == survey_id, Plan.state.in_(before))
    if after == "published":
        q = q.where(Plan.deadline.is_(None) | (Plan.deadline > now()))
    if not database.execute(q.values(state=after)).rowcount:
        raise HTTPException(409, "Проверьте статус и срок опроса")
    database.commit()
    audit(request, action, survey_id)
    return info(s, database.get(Plan, survey_id))


class Batch(BaseModel):
    count: int = Field(ge=1, le=500)


@router.post("/surveys/{survey_id}/invitations")
def invite(survey_id: int, batch: Batch, request: Request, database: DatabaseDependency):
    owned(database, request, survey_id)
    check_open(database.get(Plan, survey_id))
    with Session(request.app.state.identity_engine) as private:
        result = []
        for _ in range(batch.count):
            key = secrets.token_urlsafe(32)
            item = Invite(survey_id=survey_id, digest=digest(key))
            private.add(item)
            private.flush()
            result.append({"id": item.id, "token": key})
        private.commit()
    audit(request, "invitations", survey_id)
    return result


@router.delete("/surveys/{survey_id}/invitations/{invite_id}")
def revoke(survey_id: int, invite_id: int, request: Request, database: DatabaseDependency):
    owned(database, request, survey_id)
    with Session(request.app.state.identity_engine) as private:
        if not private.execute(
            update(Invite)
            .where(Invite.survey_id == survey_id, Invite.id == invite_id, Invite.browser.is_(None))
            .values(revoked=True)
        ).rowcount:
            raise HTTPException(409, "Приглашение использовано или отсутствует")
        private.commit()
    return {"ok": True}


class Token(BaseModel):
    token: str = Field(min_length=32, max_length=128)


@router.post("/invitations/preview")
def preview(form: Token, request: Request, database: DatabaseDependency):
    with Session(request.app.state.identity_engine) as private:
        item = private.scalar(
            select(Invite).where(Invite.digest == digest(form.token), Invite.revoked.is_(False))
        )
        if not item or (
            item.browser and item.browser != digest(request.headers.get("X-Interview-Key", ""))
        ):
            raise HTTPException(404, "Приглашение недействительно или уже использовано")
        s = database.get(Survey, item.survey_id)
        p = database.get(Plan, item.survey_id)
        if not s or not p:
            raise HTTPException(404, "Опрос не найден")
        if not item.session_id:
            check_open(p)
        return dict(
            id=s.id, title=s.title, goal=s.goal, count=len(s.questions), session_id=item.session_id
        )

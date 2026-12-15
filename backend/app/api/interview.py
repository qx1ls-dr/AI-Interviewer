"""Сессия участника и повторяемые команды чата."""

import asyncio
import json
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.analysis.summary import SKIP_ANSWER
from app.api.dependencies import CrisisContactsDependency, DatabaseDependency, LLMProviderDependency
from app.api.policy import access_session, check_open, digest
from app.interview.engine import THANK_YOU_MESSAGE, formulate_question, get_next_interviewer_message
from app.llm.fake import FakeProvider
from app.llm.queue import QueueBusyError
from app.models import InterviewSession, Message, Survey
from app.privacy.anonymize import anonymize_text
from app.privacy.crisis import CRISIS_MESSAGE, contains_crisis_phrase
from app.records import Invite, Original, Participation, Plan, Turn, now

router = APIRouter()
RECAP = (Path(__file__).parents[1] / "llm/prompts/recap.md").read_text(encoding="utf-8")


class Start(BaseModel):
    token: str = Field(default="", max_length=128)
    consent: bool = Field(default=False, strict=True)


class RespondentMessage(BaseModel):
    content: str | None = Field(default=None, min_length=1, max_length=2000)
    client_message_id: str | None = Field(default=None, min_length=1, max_length=100)
    version: int | None = Field(default=None, ge=0)

    @field_validator("content")
    @classmethod
    def clean(cls, v):
        if v is None:
            return v
        if not v.strip():
            raise ValueError("Введите ответ")
        return v.strip()


class Summary(BaseModel):
    summary: str = Field(min_length=1, max_length=2000)


class Confirm(Summary):
    rating: int | None = Field(default=None, ge=1, le=5)


@asynccontextmanager
async def exclusive(request, kind, key):
    # Один локальный замок на активную сессию или старт опроса, без коллизий по ID.
    lock = request.app.state.locks.setdefault((kind, key), asyncio.Lock())
    limit = asyncio.timeout(85)
    try:
        async with limit, lock:
            yield
    except TimeoutError:
        if limit.expired():
            raise QueueBusyError from None
        raise


def load(db, request, sid):
    access_session(request, sid)
    interview = db.get(InterviewSession, sid)
    part = db.get(Participation, sid)
    if not interview or not part:
        raise HTTPException(404, "Интервью не найдено")
    survey = db.get(Survey, interview.survey_id)
    plan = db.get(Plan, interview.survey_id)
    return interview, part, survey, plan


def history(db, sid):
    return [
        {"role": m.role, "content": m.content}
        for m in db.scalars(select(Message).where(Message.session_id == sid).order_by(Message.id))
    ]


def start_reply(db, sid):
    text = db.scalar(
        select(Message.content).where(Message.session_id == sid).order_by(Message.id).limit(1)
    )
    return dict(session_id=sid, message=text, is_complete=False, version=0)


@router.post("/surveys/{survey_id}/sessions", status_code=201)
async def start_interview(
    survey_id: int,
    request: Request,
    database: DatabaseDependency,
    provider: LLMProviderDependency,
    form: Start | None = None,
):
    form = form or Start()
    browser = request.headers.get("X-Interview-Key", "")
    protected = request.app.state.auth_required or bool(form.token)
    if protected and (not form.consent or not form.token or not 32 <= len(browser) <= 128):
        raise HTTPException(403, "Нужны приглашение и согласие")
    async with exclusive(request, "survey", survey_id):
        survey = database.get(Survey, survey_id)
        if not survey or not survey.questions:
            raise HTTPException(404, "Опрос не найден")
        check_open(database.get(Plan, survey_id))
        if protected:
            with Session(request.app.state.identity_engine) as private:
                item = private.scalar(
                    select(Invite).where(
                        Invite.digest == digest(form.token),
                        Invite.survey_id == survey_id,
                        Invite.revoked.is_(False),
                    )
                )
                if not item or item.browser and item.browser != digest(browser):
                    raise HTTPException(403, "Приглашение недействительно")
                if item.session_id:
                    return start_reply(database, item.session_id)
                if private.scalar(select(Invite.id).where(Invite.browser == digest(browser))):
                    raise HTTPException(409, "Эта вкладка уже привязана к другой сессии")
                invite_id = item.id
        question, goal = survey.questions[0], survey.goal
        database.rollback()
        # Здесь ещё нет истории участника. Для одного плана нужна одна формулировка.
        cache = request.app.state.openings
        key = digest(json.dumps([survey_id, question, goal], ensure_ascii=False))
        if key not in cache:
            cache[key] = await formulate_question(provider, question, goal=goal)
            if len(cache) > 128:
                cache.popitem(last=False)
        cache.move_to_end(key)
        text = cache[key]
        check_open(database.get(Plan, survey_id, with_for_update=True))
        session = InterviewSession(survey_id=survey_id)
        if protected:
            session.id = secrets.randbelow(1 << 29) + (1 << 29)
        database.add(session)
        database.flush()
        sid = session.id
        database.add_all(
            [Participation(session_id=sid), Message(session_id=sid, role="assistant", content=text)]
        )
        if protected:
            with Session(request.app.state.identity_engine) as private:
                changed = private.execute(
                    update(Invite)
                    .where(
                        Invite.id == invite_id, Invite.revoked.is_(False), Invite.browser.is_(None)
                    )
                    .values(
                        browser=digest(browser),
                        session_id=sid,
                        consent_at=now(),
                        consent_version=request.app.state.consent_version,
                    )
                )
                if not changed.rowcount:
                    raise HTTPException(409, "Приглашение уже использовано")
                database.commit()
                private.commit()
        else:
            database.commit()
        return start_reply(database, sid)


@router.get("/sessions/{session_id}")
def resume(session_id: int, request: Request, database: DatabaseDependency):
    s, p, survey, plan = load(database, request, session_id)
    return dict(
        session_id=s.id,
        version=p.version,
        status=p.status,
        summary=p.summary,
        pending=p.pending,
        question_index=s.current_question_index,
        count=len(survey.questions),
        messages=history(database, s.id),
        can_delete=not plan or plan.state in ("published", "closed"),
        crisis_contacts=request.app.state.crisis_contacts if s.is_crisis else None,
    )


@router.post("/sessions/{session_id}/messages")
async def send_message(
    session_id: int,
    form: RespondentMessage,
    request: Request,
    database: DatabaseDependency,
    provider: LLMProviderDependency,
    crisis_contacts: CrisisContactsDependency,
):
    async with exclusive(request, "session", session_id):
        s, p, survey, plan = load(database, request, session_id)
        secure = request.app.state.auth_required
        if secure and (not form.client_message_id or form.version is None):
            raise HTTPException(422, "Укажите номер шага и идентификатор сообщения")
        key = form.client_message_id or p.pending or uuid4().hex
        turn = database.get(Turn, (session_id, key))
        if form.content is None:
            if not turn or not form.client_message_id or form.version is None:
                raise HTTPException(422, "Для нового шага нужен ответ")
            # При восстановлении берём текст из БД. Метки могут быть длиннее исходника.
            clean = database.get(Message, turn.message_id).content
            crisis = s.is_crisis or contains_crisis_phrase(clean)
        else:
            crisis = s.is_crisis or contains_crisis_phrase(form.content)
            clean = anonymize_text(form.content)
        if turn:
            if database.get(Message, turn.message_id).content != clean:
                raise HTTPException(409, "Изменено содержимое отправленного сообщения")
            if turn.reply:
                return turn.reply
        check_open(plan)
        if p.status != "active" or (form.version is not None and form.version != p.version):
            raise HTTPException(409, "Шаг изменился. Обновите интервью")
        if p.pending and p.pending != key:
            raise HTTPException(409, "Повторите отправку предыдущего ответа")
        if not turn:
            if not database.execute(
                update(Participation)
                .where(
                    Participation.session_id == session_id,
                    Participation.pending.is_(None),
                    Participation.status == "active",
                    Participation.version == p.version,
                )
                .values(pending=key)
            ).rowcount:
                raise HTTPException(409, "Ответ уже обрабатывается")
            msg = Message(session_id=session_id, role="user", content=clean)
            database.add(msg)
            database.flush()
            turn = Turn(session_id=session_id, client_message_id=key, message_id=msg.id)
            database.add(turn)
            s.is_crisis = crisis
            if secure:
                # Сначала исходник. Если фиксация шага не прошла, повтор с тем же
                # ключом использует существующую запись. Сессия уже есть в обеих БД.
                with Session(request.app.state.identity_engine) as private:
                    original = private.scalar(
                        select(Original).where(
                            Original.session_id == session_id, Original.client_message_id == key
                        )
                    )
                    if original and original.content != form.content:
                        raise HTTPException(409, "Изменено содержимое отправленного сообщения")
                    if not original:
                        private.add(
                            Original(
                                session_id=session_id, client_message_id=key, content=form.content
                            )
                        )
                        private.commit()
            database.commit()
        questions, goal = survey.questions, survey.goal
        idx, count = s.current_question_index, s.clarification_count
        limit = plan.max_clarifications if plan else 1
        prior = history(database, session_id)[:-1]
        version = p.version
        database.rollback()
        if crisis:
            text, idx, count, complete = CRISIS_MESSAGE, len(questions), 0, True
        else:
            text, idx, count, complete = await get_next_interviewer_message(
                provider,
                questions,
                idx,
                count,
                clean,
                goal=goal,
                history=prior,
                max_clarifications=limit,
            )
        stage = (
            "crisis" if crisis else ("review" if secure else "confirmed") if complete else "active"
        )
        reply = dict(
            message=text,
            is_complete=complete,
            is_crisis=crisis,
            crisis_contacts=crisis_contacts if crisis else None,
            version=version + 1,
            status=stage,
        )
        if not database.execute(
            update(Participation)
            .where(
                Participation.session_id == session_id,
                Participation.pending == key,
                Participation.version == version,
            )
            .values(status=stage, pending=None, version=version + 1)
        ).rowcount:
            raise HTTPException(409, "Шаг уже обработан")
        s.current_question_index = idx
        s.clarification_count = count
        s.is_crisis = crisis
        turn.reply = reply
        content = (
            text if not crisis else f"{text}\nКонтакты психологической службы: {crisis_contacts}"
        )
        database.add(Message(session_id=session_id, role="assistant", content=content))
        database.commit()
        return reply


@router.post("/sessions/{session_id}/finish")
async def finish(
    session_id: int, request: Request, database: DatabaseDependency, provider: LLMProviderDependency
):
    async with exclusive(request, "session", session_id):
        s, p, survey, plan = load(database, request, session_id)
        if p.status not in {"active", "review"} or p.pending:
            raise HTTPException(409, "Нельзя завершить интервью на этом шаге")
        check_open(plan)
        if p.summary:
            return {"summary": p.summary}
        answers = [m["content"] for m in history(database, session_id) if m["role"] == "user"]
        if not answers:
            raise HTTPException(409, "Сначала ответьте на вопрос")
        answers = [a for a in answers if a != SKIP_ANSWER]
        if not answers:
            summary = "Все вопросы пропущены."
        elif isinstance(provider, FakeProvider):
            summary = " ".join(answers)[:2000]
        else:
            version = p.version
            database.rollback()
            draft = await provider.get_json_response(
                [
                    {"role": "system", "content": RECAP},
                    {"role": "user", "content": json.dumps(answers, ensure_ascii=False)},
                ],
                Summary,
            )
            s, p, survey, plan = load(database, request, session_id)
            check_open(plan)
            if p.version != version or p.pending or p.status not in {"active", "review"}:
                raise HTTPException(409, "Шаг изменился. Обновите интервью")
            if p.summary:
                return {"summary": p.summary}
            summary = anonymize_text(draft.summary)
        p.status = "review"
        p.summary = summary
        s.current_question_index = len(survey.questions)
        database.commit()
        return {"summary": summary}


@router.post("/sessions/{session_id}/confirm")
async def confirm(session_id: int, form: Confirm, request: Request, database: DatabaseDependency):
    async with exclusive(request, "session", session_id):
        s, p, survey, plan = load(database, request, session_id)
        # Ответ на подтверждение мог потеряться уже после записи и закрытия опроса.
        if (
            p.status == "confirmed"
            and p.rating == form.rating
            and p.summary == anonymize_text(form.summary)
        ):
            return {"message": THANK_YOU_MESSAGE}
        check_open(plan)
        if p.status != "review" or not p.summary or not form.summary.strip():
            raise HTTPException(409, "Сначала проверьте резюме")
        if contains_crisis_phrase(form.summary):
            s.is_crisis = True
            p.status = "crisis"
            p.summary = ""
            database.commit()
            return {
                "message": CRISIS_MESSAGE,
                "is_crisis": True,
                "crisis_contacts": request.app.state.crisis_contacts,
            }
        p.status = "confirmed"
        p.rating = form.rating
        p.summary = anonymize_text(form.summary)
        database.commit()
        return {"message": THANK_YOU_MESSAGE}


@router.delete("/sessions/{session_id}")
async def remove(session_id: int, request: Request, database: DatabaseDependency):
    async with exclusive(request, "session", session_id):
        access_session(request, session_id)
        s = database.get(InterviewSession, session_id)
        if s:
            plan = database.get(Plan, s.survey_id, with_for_update=True, populate_existing=True)
            if plan and plan.state not in ("published", "closed"):
                raise HTTPException(409, "Анализ уже начат")
        with Session(request.app.state.identity_engine) as private:
            # Повтор после сбоя между фиксациями разрешён только по ключу
            # ещё привязанного приглашения, проверенному в access_session.
            if not s and not private.scalar(
                select(Invite.id).where(Invite.session_id == session_id)
            ):
                raise HTTPException(404, "Интервью не найдено")
            private.execute(delete(Original).where(Original.session_id == session_id))
            private.commit()
            if s:
                for table in (Turn, Message, Participation):
                    database.execute(delete(table).where(table.session_id == session_id))
                database.delete(s)
                database.commit()
            private.execute(
                update(Invite)
                .where(Invite.session_id == session_id)
                .values(
                    revoked=True,
                    session_id=None,
                    browser=None,
                    consent_at=None,
                    consent_version=None,
                )
            )
            private.commit()
        return {"ok": True}

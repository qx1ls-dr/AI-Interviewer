"""Проверки, общие для маршрутов опросов, интервью и сводок."""

import hashlib
from datetime import UTC

from fastapi import HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.access import require_user
from app.models import Survey
from app.records import Event, Invite, Owner, Plan, now


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def actor(request: Request):
    if request.app.state.auth_required:
        return require_user(request)
    return None


def owned(db: Session, request: Request, sid: int):
    user = actor(request)
    survey = db.get(Survey, sid)
    with Session(request.app.state.identity_engine) as private:
        owner = private.get(Owner, sid)
        if (
            not survey
            or (owner and (not user or user.role != "admin" and user.id != owner.user_id))
            or (user and not owner)
        ):
            raise HTTPException(404, "Опрос не найден")
    return survey


def audit(request: Request, action: str, sid: int):
    user = actor(request)
    with Session(request.app.state.identity_engine) as private:
        private.add(Event(actor=user.id if user else 0, action=action, survey_id=sid))
        private.commit()


def check_open(plan: Plan | None):
    if plan and (
        plan.state != "published" or (plan.deadline and plan.deadline.replace(tzinfo=UTC) <= now())
    ):
        raise HTTPException(409, "Приём ответов закрыт")


def access_session(request: Request, sid: int):
    with Session(request.app.state.identity_engine) as private:
        invite = private.scalar(select(Invite).where(Invite.session_id == sid))
        if invite:
            if invite.revoked or invite.browser != digest(
                request.headers.get("X-Interview-Key", "")
            ):
                raise HTTPException(404, "Интервью не найдено")
        elif request.app.state.auth_required:
            raise HTTPException(404, "Интервью не найдено")

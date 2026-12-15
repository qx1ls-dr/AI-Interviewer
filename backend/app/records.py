"""Новые таблицы отделены от формата SQLite 0.1 для совместимого обновления."""

from datetime import UTC, datetime

from sqlalchemy import JSON, DateTime, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


def now():
    return datetime.now(UTC)


class Plan(Base):
    __tablename__ = "survey_plans"
    survey_id: Mapped[int] = mapped_column(primary_key=True)
    state: Mapped[str] = mapped_column(default="draft")
    threshold: Mapped[int] = mapped_column(default=5)
    max_clarifications: Mapped[int] = mapped_column(default=1)
    course: Mapped[str] = mapped_column(default="")
    deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    codebook: Mapped[list[str]] = mapped_column(JSON, default=list)
    report: Mapped[dict | None] = mapped_column(JSON)
    analyzed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    job_id: Mapped[str | None]
    token_limit: Mapped[int] = mapped_column(default=0)


class Participation(Base):
    __tablename__ = "participations"
    session_id: Mapped[int] = mapped_column(primary_key=True)
    status: Mapped[str] = mapped_column(default="active")
    summary: Mapped[str] = mapped_column(Text, default="")
    rating: Mapped[int | None]
    version: Mapped[int] = mapped_column(default=0)
    pending: Mapped[str | None]
    result: Mapped[dict | None] = mapped_column(JSON)


class Turn(Base):
    __tablename__ = "turns"
    session_id: Mapped[int] = mapped_column(primary_key=True)
    client_message_id: Mapped[str] = mapped_column(primary_key=True)
    message_id: Mapped[int]
    reply: Mapped[dict | None] = mapped_column(JSON)


class Usage(Base):
    __tablename__ = "llm_usage"
    id: Mapped[int] = mapped_column(primary_key=True)
    survey_id: Mapped[int] = mapped_column(index=True)
    input_tokens: Mapped[int]
    output_tokens: Mapped[int]
    elapsed_ms: Mapped[int]
    error: Mapped[bool]
    retry: Mapped[bool]


# Эти таблицы создаются только в identity (вместе с учётными записями).
class Owner(Base):
    __tablename__ = "survey_owners"
    survey_id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(index=True)


class Invite(Base):
    __tablename__ = "invitations"
    id: Mapped[int] = mapped_column(primary_key=True)
    survey_id: Mapped[int] = mapped_column(index=True)
    digest: Mapped[str] = mapped_column(unique=True)
    revoked: Mapped[bool] = mapped_column(default=False)
    browser: Mapped[str | None] = mapped_column(unique=True)
    session_id: Mapped[int | None] = mapped_column(unique=True)
    consent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consent_version: Mapped[str | None]


class Original(Base):
    __tablename__ = "original_answers"
    __table_args__ = (UniqueConstraint("session_id", "client_message_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(index=True)
    client_message_id: Mapped[str]
    content: Mapped[str] = mapped_column(Text)


class Event(Base):
    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    actor: Mapped[int]
    action: Mapped[str]
    survey_id: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


PRIVATE_TABLES = [cls.__table__ for cls in (Owner, Invite, Original, Event)]

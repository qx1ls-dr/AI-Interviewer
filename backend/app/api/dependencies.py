"""Зависимости API для SQLite и настроек приложения."""

from collections.abc import Generator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.database import get_database_session
from app.llm.provider import LLMProvider


def get_database(request: Request) -> Generator[Session, None, None]:
    yield from get_database_session(request.app.state.database_engine)


def get_llm_provider(request: Request) -> LLMProvider:
    return request.app.state.llm_provider


def get_crisis_contacts(request: Request) -> str:
    return request.app.state.crisis_contacts


DatabaseDependency = Annotated[Session, Depends(get_database)]
LLMProviderDependency = Annotated[LLMProvider, Depends(get_llm_provider)]
CrisisContactsDependency = Annotated[str, Depends(get_crisis_contacts)]

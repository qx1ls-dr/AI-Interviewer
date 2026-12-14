"""Единый интерфейс вызова языковой модели."""

import json
from abc import ABC, abstractmethod
from collections.abc import Sequence
from contextvars import ContextVar
from typing import Literal, TypedDict, TypeVar

from pydantic import BaseModel, ValidationError

attempts: ContextVar[list[int] | None] = ContextVar("attempts", default=None)


class ChatMessage(TypedDict):
    role: Literal["system", "user", "assistant"]
    content: str


ResponseModel = TypeVar("ResponseModel", bound=BaseModel)


class LLMResponseError(RuntimeError):
    """Модель не вернула JSON, соответствующий запрошенной схеме."""


class LLMProvider(ABC):
    @abstractmethod
    async def get_response(self, messages: Sequence[ChatMessage]) -> str:
        """Возвращает текстовый ответ на список сообщений."""

    async def get_json_response(
        self, messages: Sequence[ChatMessage], response_model: type[ResponseModel]
    ) -> ResponseModel:
        token = attempts.set([3])
        try:
            return await self._validate_json(messages, response_model)
        finally:
            attempts.reset(token)

    async def _validate_json(
        self, messages: Sequence[ChatMessage], response_model: type[ResponseModel]
    ) -> ResponseModel:
        for attempt in range(3):
            response = await self.get_response(messages)
            try:
                payload = json.loads(response)
                return response_model.model_validate(payload)
            except (json.JSONDecodeError, ValidationError) as error:
                if attempt == 2:
                    raise LLMResponseError(
                        "LLM не вернула корректный JSON после трёх попыток"
                    ) from error

        raise AssertionError("Цикл проверки JSON завершился неожиданно")

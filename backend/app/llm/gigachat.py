"""Единый клиент GigaChat, ограничение потока и учёт запросов."""

import asyncio
import ssl
import time
from collections.abc import Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from pathlib import Path

import httpx
from gigachat import GigaChat
from gigachat.context import chat_url_cvar
from gigachat.exceptions import GigaChatException, RateLimitError, ServerError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.llm.provider import ChatMessage, LLMProvider, attempts
from app.records import Plan, Usage

RATE_LIMIT_RETRY_DELAY_SECONDS = 1
survey_context: ContextVar[int] = ContextVar("survey", default=0)


class GigaChatRateLimitError(RuntimeError):
    """Исчерпана квота."""


class GigaChatResponseError(RuntimeError):
    """Временная недоступность сервиса."""


def certificate(value):
    if not value or not value.strip():
        return None
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = Path(__file__).resolve().parents[3] / path
    try:
        ssl.create_default_context(cafile=str(path))
    except (OSError, ValueError):
        raise ValueError(
            "GIGACHAT_CA_BUNDLE_FILE: проверьте наличие и формат сертификата PEM"
        ) from None
    return str(path)


class GigaChatProvider(LLMProvider):
    engine = None
    _client = None
    _redis = None
    _lock = None
    _usage = (0, 0)

    def __init__(self, settings: Settings | None = None):
        self._settings = settings or get_settings()
        self._credentials = self._settings.gigachat_credentials.get_secret_value().strip()
        if not self._credentials:
            raise ValueError("Для GigaChat задайте GIGACHAT_CREDENTIALS в .env")
        self._cert = certificate(self._settings.gigachat_ca_bundle_file)
        if self._settings.redis_url:
            from redis.asyncio import Redis

            self._redis = Redis.from_url(self._settings.redis_url, socket_timeout=5)

    async def aclose(self):
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        if self._redis is not None:
            await self._redis.aclose()

    @asynccontextmanager
    async def _slot(self):
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            if self._redis is None:
                yield
            else:
                from redis.exceptions import RedisError

                try:
                    async with self._redis.lock("gigachat:slot", timeout=65, blocking_timeout=25):
                        yield
                except RedisError:
                    raise GigaChatResponseError("Очередь временно недоступна") from None

    def _quota(self, sid):
        if self.engine is None:
            return
        with Session(self.engine) as db:
            plan = db.get(Plan, sid) if sid else None
            limit = (plan and plan.token_limit) or self._settings.token_limit
            if limit:
                used = (
                    db.scalar(
                        select(func.sum(Usage.input_tokens + Usage.output_tokens)).where(
                            Usage.survey_id == sid
                        )
                    )
                    or 0
                )
                if used >= limit:
                    raise GigaChatRateLimitError("Лимит токенов исчерпан")

    async def get_response(self, messages: Sequence[ChatMessage]) -> str:
        budget = attempts.get() or [3]
        while budget[0] > 0:
            delay = RATE_LIMIT_RETRY_DELAY_SECONDS * 2 ** (3 - budget[0])
            async with self._slot():
                sid = survey_context.get()
                self._quota(sid)
                start = time.monotonic()
                budget[0] -= 1
                self._usage = (0, 0)
                failed = True
                try:
                    response = await asyncio.wait_for(self._request(messages), timeout=20)
                    failed = False
                    return response
                except (RateLimitError, GigaChatRateLimitError) as e:
                    delay = max(delay, getattr(e, "retry_after", 0))
                    if not budget[0] or delay > 20:
                        raise GigaChatRateLimitError("Лимит GigaChat") from None
                except (httpx.TransportError, TimeoutError, ServerError):
                    if not budget[0]:
                        raise GigaChatResponseError("Сервис временно недоступен") from None
                except (GigaChatException, httpx.HTTPError, ValueError):
                    raise GigaChatResponseError("Проверьте параметры GigaChat") from None
                finally:
                    if self.engine is not None:
                        with Session(self.engine) as db:
                            db.add(
                                Usage(
                                    survey_id=sid,
                                    input_tokens=self._usage[0],
                                    output_tokens=self._usage[1],
                                    elapsed_ms=int(1000 * (time.monotonic() - start)),
                                    error=failed,
                                    retry=budget[0] < 2,
                                )
                            )
                            db.commit()
            await asyncio.sleep(delay)
        raise GigaChatResponseError("Исчерпан лимит попыток")

    async def _request(self, messages):
        if self._client is None:
            self._client = GigaChat(
                credentials=self._credentials,
                scope=self._settings.gigachat_scope,
                model=self._settings.gigachat_model,
                base_url=self._settings.gigachat_base_url,
                auth_url=self._settings.gigachat_auth_url,
                verify_ssl_certs=True,
                ca_bundle_file=self._cert,
                max_retries=0,
                timeout=18,
            )
        token = chat_url_cvar.set("/v1/chat/completions")
        try:
            response = await self._client.achat(
                {"model": self._settings.gigachat_model, "messages": list(messages)}
            )
        finally:
            chat_url_cvar.reset(token)
        usage = getattr(response, "usage", None)
        if usage:
            self._usage = (usage.prompt_tokens, usage.completion_tokens)
        for choice in response.choices:
            if choice.message.role == "assistant" and (choice.message.content or "").strip():
                return choice.message.content
        raise GigaChatResponseError("Пустой ответ GigaChat")

"""Единый клиент GigaChat, ограничение потока и учёт запросов."""

import asyncio
import logging
import math
import ssl
import time
from collections.abc import Sequence
from contextvars import ContextVar
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx
from gigachat import GigaChat
from gigachat.context import chat_url_cvar
from gigachat.exceptions import GigaChatException, RateLimitError, ServerError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.llm.provider import CallBudget, ChatMessage, LLMProvider, attempts
from app.llm.queue import QueueBusyError, RedisQueue, background, local_queue, slot
from app.records import Plan, Usage

logger = logging.getLogger("uvicorn.error")
RATE_LIMIT_RETRY_DELAY_SECONDS = 1
INTERACTIVE_TIMEOUT = 80
BACKGROUND_TIMEOUT = 240
survey_context: ContextVar[int] = ContextVar("survey", default=0)


class GigaChatRateLimitError(RuntimeError):
    """Исчерпана квота."""


class GigaChatResponseError(RuntimeError):
    """Временная недоступность сервиса."""


def retry_seconds(error):
    headers = getattr(error, "headers", None) or {}
    value = headers.get("Retry-After") or getattr(error, "retry_after", None)
    if not value:
        return 0
    try:
        delay = float(value)
    except (ValueError, TypeError):
        try:
            delay = parsedate_to_datetime(value).timestamp() - time.time()
        except (ValueError, TypeError, OverflowError):
            return 0
    return min(3600, max(0, delay)) if math.isfinite(delay) else 0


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
    _queue = None
    _usage = (0, 0)

    def __init__(self, settings: Settings | None = None):
        self._settings = settings or get_settings()
        self._credentials = self._settings.gigachat_credentials.get_secret_value().strip()
        if not self._credentials:
            raise ValueError("Для GigaChat задайте GIGACHAT_CREDENTIALS в .env")
        self._cert = certificate(self._settings.gigachat_ca_bundle_file)
        if self._settings.redis_url:
            from redis.asyncio import Redis
            from redis.asyncio.retry import Retry
            from redis.backoff import NoBackoff

            self._redis = Redis.from_url(
                self._settings.redis_url,
                socket_timeout=2,
                socket_connect_timeout=2,
                retry=Retry(NoBackoff(), 0),
            )
            self._queue = RedisQueue(self._redis)

    async def aclose(self):
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        if self._redis is not None:
            await self._redis.aclose()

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
        budget = attempts.get() or CallBudget()
        limit = BACKGROUND_TIMEOUT if background.get() else INTERACTIVE_TIMEOUT
        timeout = asyncio.timeout(limit - (time.monotonic() - budget.started))
        try:
            async with timeout:
                return await self._generate(messages, budget)
        except TimeoutError:
            if timeout.expired():
                raise QueueBusyError from None
            raise

    async def _generate(self, messages, budget):
        if self._queue is None:
            self._queue = local_queue(self._credentials)
        while budget.remaining > 0:
            delay = RATE_LIMIT_RETRY_DELAY_SECONDS * 2 ** (3 - budget.remaining)
            queued = time.monotonic()
            async with slot(self._queue, budget.started) as lease:
                sid = survey_context.get()
                self._quota(sid)
                start = time.monotonic()
                budget.remaining -= 1
                self._usage = (0, 0)
                failed = True
                try:
                    response = await asyncio.wait_for(self._request(messages), timeout=20)
                    failed = False
                    return response
                except (RateLimitError, GigaChatRateLimitError) as e:
                    delay = lease.cooldown = max(delay, retry_seconds(e))
                    if not budget.remaining or delay > 20:
                        raise GigaChatRateLimitError("Лимит GigaChat") from None
                except (httpx.TransportError, TimeoutError, ServerError) as e:
                    if isinstance(e, ServerError) and (pause := retry_seconds(e)):
                        delay = lease.cooldown = max(delay, pause)
                    if not budget.remaining or delay > 20:
                        raise GigaChatResponseError("Сервис временно недоступен") from None
                except (GigaChatException, httpx.HTTPError, ValueError):
                    raise GigaChatResponseError("Проверьте параметры GigaChat") from None
                finally:
                    end = time.monotonic()
                    logger.info(
                        "gigachat background=%s queue_ms=%d api_ms=%d total_ms=%d error=%s",
                        background.get(),
                        (start - queued) * 1000,
                        (end - start) * 1000,
                        (end - budget.started) * 1000,
                        failed,
                    )
                    if self.engine is not None:
                        with Session(self.engine) as db:
                            db.add(
                                Usage(
                                    survey_id=sid,
                                    input_tokens=self._usage[0],
                                    output_tokens=self._usage[1],
                                    elapsed_ms=int(1000 * (end - start)),
                                    error=failed,
                                    retry=budget.remaining < 2,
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

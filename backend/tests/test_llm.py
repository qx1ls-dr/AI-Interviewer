import asyncio
from collections.abc import Sequence
from types import SimpleNamespace

import pytest
from gigachat.exceptions import RateLimitError
from pydantic import BaseModel

from app.config import Settings
from app.llm.factory import create_llm_provider
from app.llm.fake import FakeProvider
from app.llm.gigachat import (
    GigaChatProvider,
    GigaChatRateLimitError,
)
from app.llm.provider import ChatMessage, LLMResponseError


class SampleResponse(BaseModel):
    message: str


class CountingFakeProvider(FakeProvider):
    def __init__(self, responses: list[str]) -> None:
        super().__init__(responses)
        self.calls = 0

    async def get_response(self, messages: Sequence[ChatMessage]) -> str:
        self.calls += 1
        return await super().get_response(messages)


def test_fake_provider_returns_prepared_response() -> None:
    provider = FakeProvider(["заготовленный ответ"])
    messages: list[ChatMessage] = [{"role": "user", "content": "вопрос"}]

    response = asyncio.run(provider.get_response(messages))

    assert response == "заготовленный ответ"


def test_provider_retries_invalid_json_and_validates_schema() -> None:
    provider = CountingFakeProvider(["не JSON", '{"other": "значение"}', '{"message": "готово"}'])
    messages: list[ChatMessage] = [{"role": "user", "content": "ответь JSON"}]

    response = asyncio.run(provider.get_json_response(messages, SampleResponse))

    assert response.message == "готово"
    assert provider.calls == 3


def test_provider_stops_after_two_json_retries() -> None:
    provider = CountingFakeProvider(["не JSON"] * 4)
    messages: list[ChatMessage] = [{"role": "user", "content": "ответь JSON"}]

    with pytest.raises(LLMResponseError):
        asyncio.run(provider.get_json_response(messages, SampleResponse))

    assert provider.calls == 3


def test_provider_factory_uses_fake_by_default() -> None:
    assert isinstance(create_llm_provider("fake"), FakeProvider)


def test_gigachat_retries_once_after_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    class RateLimitedProvider(GigaChatProvider):
        calls = 0

        async def _request(self, messages: Sequence[ChatMessage]) -> str:
            del messages
            self.calls += 1
            if self.calls == 1:
                raise GigaChatRateLimitError("rate limited")
            return "ответ"

    monkeypatch.setattr("app.llm.gigachat.RATE_LIMIT_RETRY_DELAY_SECONDS", 0)
    provider = RateLimitedProvider(Settings(gigachat_credentials="test"))
    messages: list[ChatMessage] = [{"role": "user", "content": "вопрос"}]

    response = asyncio.run(provider.get_response(messages))

    assert response == "ответ"
    assert provider.calls == 2


def test_gigachat_sdk_request_uses_settings_and_retries_rate_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0
    requests: list[dict[str, object]] = []
    client_options: list[dict[str, object]] = []
    response = SimpleNamespace(
        choices=[
            SimpleNamespace(message=SimpleNamespace(role="assistant", content="Ответ GigaChat"))
        ]
    )

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            client_options.append(kwargs)
            self.achat = self

        async def __aenter__(self) -> "FakeClient":
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def __call__(self, request: dict[str, object]) -> SimpleNamespace:
            nonlocal calls
            from gigachat.context import chat_url_cvar

            assert chat_url_cvar.get() == "/v1/chat/completions"
            requests.append(request)
            calls += 1
            if calls == 1:
                raise RateLimitError("https://api.giga.chat/v1/chat/completions", 429, b"", None)
            return response

    monkeypatch.setattr("app.llm.gigachat.GigaChat", FakeClient)
    monkeypatch.setattr("app.llm.gigachat.RATE_LIMIT_RETRY_DELAY_SECONDS", 0)
    provider = GigaChatProvider(
        Settings(
            gigachat_credentials="synthetic-authorization-key",
            gigachat_scope="GIGACHAT_API_PERS",
            gigachat_model="GigaChat-3-Ultra",
            gigachat_base_url="https://api.giga.chat/v1",
            gigachat_auth_url="https://ngw.devices.sberbank.ru:9443/api/v2/oauth",
        )
    )
    messages: list[ChatMessage] = [{"role": "user", "content": "Тестовый запрос"}]

    answer = asyncio.run(provider.get_response(messages))

    assert answer == "Ответ GigaChat"
    assert calls == 2
    assert requests[0] == {"model": "GigaChat-3-Ultra", "messages": messages}
    assert client_options[0]["credentials"] == "synthetic-authorization-key"
    assert client_options[0]["scope"] == "GIGACHAT_API_PERS"
    assert client_options[0]["verify_ssl_certs"] is True
    assert client_options[0]["max_retries"] == 0


def test_gigachat_requires_authorization_key() -> None:
    with pytest.raises(ValueError, match="GIGACHAT_CREDENTIALS"):
        GigaChatProvider(Settings(gigachat_credentials=""))

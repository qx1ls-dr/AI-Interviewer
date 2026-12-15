"""Создание провайдера по настройке LLM_PROVIDER."""

from app.config import get_settings
from app.llm.fake import FakeProvider
from app.llm.gigachat import GigaChatProvider
from app.llm.provider import LLMProvider


def create_llm_provider(provider_name: str | None = None) -> LLMProvider:
    settings = get_settings()
    selected_provider = provider_name or settings.llm_provider
    if selected_provider == "fake":
        return FakeProvider()
    if selected_provider == "gigachat":
        return GigaChatProvider(settings)
    raise ValueError(f"Неизвестный LLM_PROVIDER: {selected_provider}")

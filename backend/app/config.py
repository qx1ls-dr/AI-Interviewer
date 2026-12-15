"""Настройки платформы. Значения берутся из переменных окружения или файла .env.

Пример всех параметров лежит в .env.example в корне репозитория.
"""

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(".env", "../.env"), extra="ignore")

    app_env: Literal["development", "pilot", "production", "test"] = "development"
    admin_username: str = "admin"
    admin_password: SecretStr = SecretStr("")
    public_origin: str = ""
    blocked_names_csv: str = ""
    identity_database_url: str = ""
    analytics_database_url: str = ""
    redis_url: str = ""
    token_limit: int = 0
    rub_per_million_tokens: float | None = None
    retention_days: int | None = None

    @property
    def protected(self) -> bool:
        return bool(self.admin_password.get_secret_value()) or self.app_env in {
            "pilot",
            "production",
        }

    database_url: str = "sqlite:///./ai_interviewer.sqlite3"
    llm_provider: Literal["fake", "gigachat"] = "fake"
    consent_file: str = ""
    crisis_contacts: str = ""
    gigachat_credentials: SecretStr = SecretStr("")
    gigachat_scope: str = "GIGACHAT_API_PERS"
    gigachat_model: str = "GigaChat-3-Ultra"
    gigachat_base_url: str = "https://api.giga.chat/v1"
    gigachat_auth_url: str = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
    gigachat_ca_bundle_file: str | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()

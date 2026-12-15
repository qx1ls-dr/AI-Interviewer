"""Тесты никогда не должны подключаться к рабочим БД, Redis или GigaChat."""

import os

from app.config import Settings, get_settings

# До импорта app.main в тестовых модулях. Отдельные тесты задают свои
# параметры через Settings(...) или monkeypatch с очисткой кэша.
Settings.model_config["env_file"] = None
for field in Settings.model_fields:
    os.environ.pop(field.upper(), None)
os.environ.update(APP_ENV="test", DATABASE_URL="sqlite://", LLM_PROVIDER="fake")
get_settings.cache_clear()

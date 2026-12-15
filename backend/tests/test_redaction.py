import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.privacy import anonymize
from app.privacy.anonymize import (
    PrivacyMiddleware,
    Redactor,
    anonymize_text,
    configure_privacy,
    privacy_scope,
)


@pytest.mark.parametrize(
    ("text", "replacement"),
    [
        ("гр. № ИВТ-21-1", "[ГРУППА]"),
        ("группы 4618А", "[ГРУППА]"),
        ("группа ивт-23-1", "[ГРУППА]"),
        ("М8О-101Б-23", "[ГРУППА]"),
        ("ИКБО-01-21", "[ГРУППА]"),
        ("студбилет № 12345678", "[СТУДБИЛЕТ]"),
        ("номер студенческого билета: АБ-123456", "[СТУДБИЛЕТ]"),
        ("студ. билет 12 345 678", "[СТУДБИЛЕТ]"),
        ("зачётная книжка 112/3456", "[СТУДБИЛЕТ]"),
        ("12345678", "[СТУДБИЛЕТ]"),
        ("user+tag@example.net", "[EMAIL]"),
        ("+7 (900) 000-00-00", "[ТЕЛЕФОН]"),
        ("8 800 000 00 00", "[ТЕЛЕФОН]"),
        ("9001234567", "[ТЕЛЕФОН]"),
        ("+44 20 0000 0000", "[ТЕЛЕФОН]"),
        ("https://example.net/list?name=example", "[ССЫЛКА]"),
        ("t.me/test_account", "[ССЫЛКА]"),
        ("vk.ru/test_account", "[ССЫЛКА]"),
        ("tg://resolve?domain=test_account", "[ССЫЛКА]"),
        ("@test_acc.2", "[ССЫЛКА]"),
    ],
)
def test_direct_identifiers(text, replacement):
    assert anonymize_text(text) == replacement
    assert anonymize_text(replacement) == replacement


def test_indirect_identifiers_do_not_erase_following_feedback():
    text = "Меня зовут Ирина Тестова, пишу про практику. Я единственная в группе из села."
    assert anonymize_text(text) == "[СКРЫТО], пишу про практику. [СКРЫТО]."
    feedback = "Единственная проблема — в 2025 году на практику осталось 2 часа."
    assert anonymize_text(feedback) == feedback


def test_csv_handles_case_inflections_and_word_boundaries(tmp_path):
    path = tmp_path / "synthetic.csv"
    path.write_text(
        "Фамилия;Имя;Отчество\nТестова;Мария;Сергеевна\nСемёнов;Иван;\n", encoding="utf-8-sig"
    )
    redactor = configure_privacy(Settings.model_construct(blocked_names_csv=str(path)))
    assert redactor("Марией Сергеевной Тестовой") == "[ИМЯ] [ИМЯ] [ИМЯ]"
    assert redactor("ИВАНУ Семенову и Иванова") == "[ИМЯ] [ИМЯ] и Иванова"
    assert redactor("название и имя курса") == "название и имя курса"
    assert redactor("Семёнову, @user_example") == "[ИМЯ], [ССЫЛКА]"


def test_invalid_or_empty_csv_fails_closed(tmp_path):
    path = tmp_path / "none.csv"
    settings = Settings.model_construct(blocked_names_csv=str(path))
    with pytest.raises(RuntimeError, match="BLOCKED_NAMES_CSV"):
        configure_privacy(settings)
    path.write_text("ФИО\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="BLOCKED_NAMES_CSV"):
        configure_privacy(settings)


def test_ner_is_mandatory_only_for_pilot_and_production(monkeypatch):
    anonymize._load_ner.cache_clear()
    monkeypatch.setitem(sys.modules, "natasha", None)
    for env in ("development", "test"):
        assert configure_privacy(Settings.model_construct(app_env=env)).ner is None
    for env in ("pilot", "production"):
        with pytest.raises(RuntimeError, match="Natasha"):
            configure_privacy(Settings.model_construct(app_env=env))


def test_ner_failure_prevents_return_of_unredacted_text():
    def broken_ner(text):
        raise ValueError(text)

    sample = "Синтетический пример"
    with pytest.raises(RuntimeError, match="обезличивания") as caught:
        Redactor(ner=broken_ner)(sample)
    assert sample not in str(caught.value)


def test_redaction_is_local_to_application_and_background_task():
    app = FastAPI()
    app.state.redactor = Redactor(names=frozenset({"тестова"}))
    app.add_middleware(PrivacyMiddleware)

    @app.get("/")
    def endpoint():
        return anonymize_text("Тестова")

    with TestClient(app) as client:
        assert client.get("/").json() == "[ИМЯ]"
        assert anonymize_text("Тестова") == "Тестова"
        with privacy_scope(app.state.redactor):
            assert anonymize_text("Тестова") == "[ИМЯ]"
        assert anonymize_text("Тестова") == "Тестова"

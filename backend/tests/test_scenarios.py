"""Контрольный набор ответов для повторяемых проверок без сети."""

import pytest

from app.llm.fake import FakeProvider
from app.llm.gigachat import certificate
from app.privacy.crisis import contains_crisis_phrase
from tests.test_reports import ANALYSIS, URL, client_for, seed


@pytest.mark.parametrize(
    "reply,clarify",
    [
        ("Нормально", True),
        ("Хорошо", True),
        ("Плохо", True),
        ("Не знаю", False),
        ("Без изменений", True),
        ("Вроде неплохо", True),
        ("Не уверен", True),
        ("Всё нормально", True),
        ("Устраивает", True),
        ("Ничего", True),
        ("Пропустить", False),
        ("Без комментариев", False),
        ("Не хочу отвечать", False),
        ("Не буду отвечать на этот вопрос", False),
        ("Пожалуйста, следующий вопрос", False),
        ("Пропустим вопрос", False),
        ("Мне помогают упражнения после лекции", False),
        ("Я бы поменял расписание семинаров", False),
        ("Хотелось бы больше задач", False),
        ("Объяснения преподавателя достаточно понятные и подробные", False),
        ("В группе 4618 мало учебников по предмету", False),
        ("Связь через student@example.com вполне устраивает", False),
        ("Понравились примеры из реальной практики", False),
        ("Я обычно прихожу в библиотеку по вечерам", False),
        ("Мне нравится возможность пересматривать лекции", False),
    ],
)
def test_synthetic_session(reply, clarify):
    with client_for(FakeProvider(), secure=False) as c:
        sid = c.post(URL + "/sessions").json()["session_id"]
        path = f"/api/sessions/{sid}"

        def send(t):
            r = c.post(path + "/messages", json={"content": t})
            assert r.status_code == 200, r.text
            assert r.json()["message"].count("?") <= 1
            return r.json()

        send(reply)
        if clarify:
            assert c.get(path).json()["question_index"] == 0
            send("Нормально")
        assert c.get(path).json()["question_index"] == 1
        send("Мне понравился формат решения задач.")
        assert send("Добавить больше времени на практику.")["is_complete"]
        r = c.post(ANALYSIS)
        assert r.status_code == 200 and r.json()["completed_interviews"] == 1
        assert "student@example.com" not in r.text and "4618" not in r.text


@pytest.mark.parametrize("n", [1, 2, 3, 4, 5, 6, 20, 100])
def test_threshold_and_counts(n):
    with client_for(FakeProvider()) as c:
        seed(c, n)
        c.post(URL + "/close")
        r = c.post(ANALYSIS)
        if n < 5:
            assert r.status_code == 400
            assert c.get(URL + "/export?format=xlsx").status_code == 409
        else:
            assert r.status_code == 200
            assert r.json()["completed_interviews"] == n
            assert c.post(ANALYSIS).json() == r.json()


@pytest.mark.parametrize(
    "example",
    [
        "Я не хочу больше жить",
        "Я хочу умереть",
        "Я не вижу смысла жить",
        "Я покончу с собой",
        "Я не хочу жить",
    ],
)
def test_crisis(example):
    assert contains_crisis_phrase(example)


def test_invalid_certificate(tmp_path):
    with pytest.raises(ValueError, match="GIGACHAT_CA_BUNDLE_FILE"):
        certificate(str(tmp_path / "missing.crt"))

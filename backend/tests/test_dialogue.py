"""Поведение интервьюера на синтетических примерах, включая ошибочные решения модели."""

import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.surveys import GeneratedQuestions, SurveyCreate
from app.interview.engine import THANK_YOU_MESSAGE, formulate_question, get_next_interviewer_message
from app.llm.fake import FakeProvider
from app.main import create_app
from tests.test_context import Recorder, assessment

GOAL = "Улучшить материалы для самостоятельной подготовки"
PLAN = [
    "Какие учебные материалы вам доступны?",
    "Насколько этих материалов хватает для самостоятельной подготовки?",
    "Что стоит улучшить?",
]


def test_short_complete_answer_avoids_pressure_in_demo_and_fallback():
    for provider in [FakeProvider(), FakeProvider(["ошибка"] * 3)]:
        result = asyncio.run(
            get_next_interviewer_message(
                provider, PLAN, 0, 0, "Учебники и презентации", goal=GOAL, max_clarifications=2
            )
        )
        assert result == (PLAN[1], 1, 0, False)


@pytest.mark.parametrize(
    "proposed",
    [
        "Какие именно учебники и презентации вам доступны — авторы, названия или примерные темы?",
        "Кто автор этих учебников?",
        "Как называются эти учебники?",
        "Как называется этот учебник?",
        "Кто написал эти учебники?",
        "Какие именно учебники вы используете?",
        "Вам доступны учебники или презентации?",
        "Какие именно учебные материалы вам доступны?",
        "Подскажите, пожалуйста, какие учебные материалы доступны?",
        "Вам доступны такие материалы, как учебники и презентации?",
        "Что именно стоит улучшить?",
        "Какие материалы полезнее (учебники, статьи, презентации)?",
        None,
    ],
)
def test_bad_proposal_is_discarded_instead_of_spending_a_clarification(proposed):
    result = asyncio.run(
        get_next_interviewer_message(
            FakeProvider([assessment(question=proposed)]),
            PLAN,
            0,
            0,
            "Учебники и презентации",
            goal=GOAL,
        )
    )
    assert result == (PLAN[1], 1, 0, False)


def test_an_explicit_goal_can_require_a_title():
    follow_up = "Как называется этот учебник?"
    result = asyncio.run(
        get_next_interviewer_message(
            FakeProvider([assessment(question=follow_up)]),
            PLAN,
            0,
            0,
            "Был один полезный учебник",
            goal="Узнать названия полезных учебников",
        )
    )
    assert result == (follow_up, 0, 1, False)


def test_generated_plan_drops_hints_and_duplicates_but_preserves_manual_wording():
    inputs = [
        PLAN[0],
        "Какие именно учебные материалы вам доступны?",
        "Чего вам не хватает (формата, тем, глубины)?",
        PLAN[2],
        "Нужны ли вам книги или презентации?",
    ]
    assert GeneratedQuestions(questions=inputs).questions == [
        PLAN[0],
        "Чего вам не хватает?",
        PLAN[2],
    ]
    with pytest.raises(ValidationError):
        GeneratedQuestions(questions=inputs[:3])
    assert SurveyCreate(title="Курс", goal=GOAL, questions=inputs).questions == inputs


def test_model_cannot_add_a_menu_to_opening_question():
    proposed = "Какие материалы доступны: учебники, статьи, презентации?"
    assert asyncio.run(formulate_question(FakeProvider([proposed]), PLAN[0], goal=GOAL)) == PLAN[0]


@pytest.mark.parametrize(
    ("answer", "prefix"),
    [
        ("Ну много какие, это имеет значение?", "Точные названия"),
        ("А зачем вам это?", "Точные названия"),
        ("Зачем вам названия?", "Точные названия"),
        ("Зачем это нужно?", "Точные названия"),
        ("Почему вы спрашиваете?", "Точные названия"),
        ("Я уже отвечал!", "Извините"),
        ("Можно пропустить этот вопрос?", "Да, вы можете"),
        ("Я же уже ответила!", "Извините"),
        ("Хватит уточнять", "Извините"),
        ("Не помню.", "Хорошо"),
    ],
)
@pytest.mark.parametrize(("limit", "used"), [(0, 0), (1, 1), (2, 1)])
def test_respect_pushback_even_with_no_budget(answer, prefix, limit, used):
    history = [{"role": "assistant", "content": "Назовите авторов учебников?"}]
    reply, idx, count, done = asyncio.run(
        get_next_interviewer_message(
            FakeProvider([]),
            PLAN,
            0,
            used,
            answer,
            goal=GOAL,
            history=history,
            max_clarifications=limit,
        )
    )
    assert (idx, count, done) == (1, 0, False)
    assert reply.startswith(prefix) and reply.endswith(PLAN[1]) and reply.count("?") == 1


def test_no_extra_question_after_last_pushback():
    reply, idx, count, done = asyncio.run(
        get_next_interviewer_message(FakeProvider([]), PLAN, 2, 1, "Это обязательно?")
    )
    assert (idx, count, done) == (3, 0, True)
    assert reply.endswith(THANK_YOU_MESSAGE) and "?" not in reply


def test_important_course_feedback_is_not_mistaken_for_pushback():
    provider = Recorder([assessment(action="next", question=None)])
    reply = asyncio.run(
        get_next_interviewer_message(
            provider, PLAN, 0, 0, "Это важно для меня, мне нужны учебники."
        )
    )
    assert reply == (PLAN[1], 1, 0, False)
    assert len(provider.requests) == 1


def test_interview_uses_context_then_respects_counterquestion_on_retry():
    useful = "Какой информации вам не хватило?"
    provider = Recorder(
        [
            PLAN[0],
            assessment(question="Какие именно учебники вам доступны?"),
            assessment(answer_type="clear", reason_code="useful_gap", question=useful),
        ]
    )
    with TestClient(create_app(database_url="sqlite://", llm_provider=provider)) as client:
        survey = client.post(
            "/api/surveys",
            json=dict(title="Программирование", goal=GOAL, questions=PLAN, max_clarifications=2),
        ).json()
        sid = client.post(f"/api/surveys/{survey['id']}/sessions").json()["session_id"]
        url = f"/api/sessions/{sid}"

        def send(answer, step):
            response = client.post(
                url + "/messages",
                json=dict(content=answer, client_message_id=f"step-{step}", version=step),
            )
            assert response.status_code == 200
            return response.json()["message"]

        assert send("Учебники и презентации", 0) == PLAN[1]
        assert send("В презентациях не хватает информации.", 1) == useful
        assert (
            json.loads(provider.requests[-1][-1]["content"])["history"][-1]["content"]
            == "Учебники и презентации"
        )
        response = send("А это имеет значение?", 2)
        assert response.endswith(PLAN[2]) and response.count("?") == 1
        assert send("А это имеет значение?", 2) == response
        restored = client.get(url).json()
        assert restored["question_index"] == 2 and restored["version"] == 3
        assert len(restored["messages"]) == 7 and len(provider.requests) == 3

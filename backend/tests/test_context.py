"""Синтетические диалоги для проверки решений сервера без внешней модели."""

import asyncio
import json
from collections.abc import Sequence

import pytest

from app.analysis.summary import SummaryDraft
from app.interview.engine import THANK_YOU_MESSAGE, formulate_question, get_next_interviewer_message
from app.llm.fake import FakeProvider
from app.llm.provider import ChatMessage

PLAN = ["Что запомнилось?", "Что стоит улучшить?"]


class Recorder(FakeProvider):
    def __init__(self, responses: list[str] | None = None) -> None:
        super().__init__(responses)
        self.requests: list[list[ChatMessage]] = []

    async def get_response(self, messages: Sequence[ChatMessage]) -> str:
        self.requests.append(list(messages))
        return await super().get_response(messages)


def assessment(**changes: object) -> str:
    fields = {
        "answer_type": "vague",
        "action": "clarify",
        "question": "Что именно вам запомнилось?",
        "covered_topics": [],
        "reason_code": "needs_detail",
    }
    return json.dumps(fields | changes, ensure_ascii=False)


def test_one_request_includes_only_recent_anonymized_context() -> None:
    provider = Recorder([assessment(question="Какая часть разбора была полезна? А почему?")])
    history: list[ChatMessage] = [
        {"role": "assistant", "content": "Забытый вопрос?"},
        {"role": "user", "content": "Забытый ответ"},
        {"role": "assistant", "content": "Чем пользовалась группа 1234?"},
        {"role": "user", "content": "Конспекты https://t.me/notes"},
        {"role": "assistant", "content": "Что ещё?"},
        {"role": "user", "content": "Обсуждения"},
        {"role": "assistant", "content": "Пример?"},
        {"role": "user", "content": "Проект"},
        {"role": "assistant", "content": "Как проходил разбор у группы 8642?"},
    ]
    reply = asyncio.run(
        get_next_interviewer_message(
            provider,
            ["Как занималась группа 2468?", "Будущий вопрос?"],
            0,
            1,
            "Разбор был в целом довольно полезен, +7 (900) 123-45-67.",
            goal="Обсудить формат с staff@example.org",
            history=history,
            max_clarifications=2,
        )
    )
    assert reply == ("Какая часть разбора была полезна?", 0, 2, False)
    assert len(provider.requests) == 1
    request = provider.requests[0]
    assert [message["role"] for message in request] == ["system", "user"]
    prompt = "\n".join(message["content"] for message in request)
    assert all(
        item not in prompt
        for item in (
            "Забытый",
            "Будущий",
            "t.me/notes",
            "staff@example.org",
            "123-45-67",
            "1234",
            "2468",
            "8642",
        )
    )
    payload = json.loads(request[-1]["content"])
    assert payload["goal"] == "Обсудить формат с [EMAIL]"
    assert payload["current_question"] == "Как занималась [ГРУППА]?"
    assert payload["asked_question"] == "Как проходил разбор у [ГРУППА]?"
    assert payload["answer"] == "Разбор был в целом довольно полезен, [ТЕЛЕФОН]."
    assert payload["clarification_count"] == 1
    assert payload["max_clarifications"] == 2
    assert len(payload["history"]) == 6
    assert payload["history"][0]["content"] == "Чем пользовалась [ГРУППА]?"
    assert payload["history"][1]["content"] == "Конспекты [ССЫЛКА]"
    assert payload["history"][-1] == history[-2]
    assert len(history) == 9
    assert "t.me/notes" in history[3]["content"]


def test_start_uses_anonymized_plan_if_model_does_not_send_a_question() -> None:
    provider = Recorder(["Неверный формат"])
    text = asyncio.run(
        formulate_question(
            provider,
            "Как прошли занятия в группе 2468? Что мешало?",
            goal="Отзывы для example@example.com",
        )
    )
    assert text == "Как прошли занятия в [ГРУППА]?"
    payload = json.loads(provider.requests[0][-1]["content"])
    assert payload["question"] == text
    assert payload["goal"] == "Отзывы для [EMAIL]"


@pytest.mark.parametrize(
    "answer",
    [
        "Я не хочу отвечать на этот вопрос.",
        "Пропустить",
        "Я не готов об этом говорить",
        "Без комментариев.",
        "Давайте дальше!",
        "Предпочитаю не отвечать.",
    ],
)
def test_explicit_refusal_skips_clarification_without_llm(answer: str) -> None:
    reply = asyncio.run(get_next_interviewer_message(FakeProvider([]), PLAN, 0, 0, answer))
    assert reply == (PLAN[1], 1, 0, False)


@pytest.mark.parametrize(("limit", "used"), [(0, 0), (-1, 0), (1, 1), (2, 2), (99, 2)])
def test_limit_is_enforced_by_server_before_call(limit: int, used: int) -> None:
    reply = asyncio.run(
        get_next_interviewer_message(
            FakeProvider([]), PLAN, 1, used, "Нормально", max_clarifications=limit
        )
    )
    assert reply == (THANK_YOU_MESSAGE, 2, 0, True)


@pytest.mark.parametrize(
    "result",
    [
        assessment(answer_type="clear", action="next", question=None, reason_code="sufficient"),
        assessment(answer_type="refusal", reason_code="refusal"),
        assessment(action="next", question="Посторонний вопрос?"),
        assessment(question="ЧТО  ЗАПОМНИЛОСЬ???"),
        assessment(question="Что стоит улучшить?"),
        assessment(question="Какой семинар, например?"),
    ],
)
def test_no_pressure_or_repeated_questions_and_next_topic_from_plan(result: str) -> None:
    history: list[ChatMessage] = [{"role": "assistant", "content": "Какой семинар например?"}]
    reply = asyncio.run(
        get_next_interviewer_message(
            FakeProvider([result]), PLAN, 0, 0, "Второй семинар", history=history
        )
    )
    assert reply == (PLAN[1], 1, 0, False)


def test_model_can_clarify_a_long_answer_when_it_is_off_topic() -> None:
    provider = Recorder(
        [
            assessment(
                answer_type="off_topic",
                reason_code="off_topic",
                question="Какое задание осталось в памяти?",
            )
        ]
    )
    answer = "Мне пришлось пропустить два занятия по другому предмету."
    reply = asyncio.run(get_next_interviewer_message(provider, PLAN, 0, 0, answer))
    assert reply == ("Какое задание осталось в памяти?", 0, 1, False)
    assert len(provider.requests) == 1


@pytest.mark.parametrize("answer", ["Нормально", "Совместный разбор задач помог закрепить тему"])
def test_invalid_json_and_unknown_state_fields_trigger_local_fallback(answer: str) -> None:
    provider = Recorder(["не JSON", assessment(answer_type="finish"), assessment(next_index=500)])
    reply = asyncio.run(get_next_interviewer_message(provider, PLAN, 0, 0, answer))
    assert len(provider.requests) == 3
    if answer == "Нормально":
        assert reply == ("Что именно вы имеете в виду?", 0, 1, False)
    else:
        assert reply == (PLAN[1], 1, 0, False)


def test_default_fake_is_deterministic_for_two_independent_interviews() -> None:
    provider = FakeProvider()
    for _ in range(2):
        assert asyncio.run(formulate_question(provider, PLAN[0])) == PLAN[0]
        first = asyncio.run(
            get_next_interviewer_message(provider, PLAN, 0, 0, "Хорошо", max_clarifications=2)
        )
        second = asyncio.run(
            get_next_interviewer_message(provider, PLAN, 0, 1, "Нормально", max_clarifications=2)
        )
        assert first[1:] == (0, 1, False)
        assert second[1:] == (0, 2, False)
        assert first[0] != second[0]


def test_demo_summary_uses_supplied_session_ids_and_quotes_only() -> None:
    interviews = [
        {
            "session_id": index,
            "messages": [
                {"role": "assistant", "content": "Что помогло?"},
                {"role": "user", "content": text},
            ],
        }
        for index, text in [(17, "Практика помогает"), (23, "Не хватает времени")]
    ]
    payload = {"interviews": interviews, "response_schema": SummaryDraft.model_json_schema()}
    messages: list[ChatMessage] = [{"role": "user", "content": json.dumps(payload)}]
    summary = asyncio.run(FakeProvider().get_json_response(messages, SummaryDraft))
    assert len(summary.topics) == 1
    topic = summary.topics[0]
    assert topic.respondent_session_ids == [17, 23]
    assert [(quote.session_id, quote.text) for quote in topic.quotes] == [
        (17, "Практика помогает"),
        (23, "Не хватает времени"),
    ]

import json
from collections.abc import Sequence

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session as DatabaseSession

from app.interview.engine import is_unclear_answer
from app.llm.fake import FakeProvider
from app.llm.provider import ChatMessage
from app.main import create_app
from app.models import InterviewSession, Message, Survey


class RecordingFakeProvider(FakeProvider):
    def __init__(self, responses: Sequence[str]) -> None:
        super().__init__(responses)
        self.requests: list[list[ChatMessage]] = []

    async def get_response(self, messages: Sequence[ChatMessage]) -> str:
        self.requests.append(list(messages))
        return await super().get_response(messages)


def test_unclear_answers_depend_on_meaning_instead_of_length() -> None:
    assert is_unclear_answer("Нормально.")
    assert is_unclear_answer("Мне понравилось")
    assert not is_unclear_answer("Учебники и презентации")
    assert not is_unclear_answer("Вечером")
    assert not is_unclear_answer("Мне понравились практические занятия")


def test_interview_follows_question_order_and_limits_clarification() -> None:
    provider = RecordingFakeProvider(
        [
            "Что вам запомнилось?",
            json.dumps(
                {
                    "answer_type": "vague",
                    "action": "clarify",
                    "question": "Какое задание вам запомнилось?",
                    "covered_topics": [],
                    "reason_code": "needs_detail",
                }
            ),
            json.dumps(
                {
                    "answer_type": "clear",
                    "action": "next",
                    "question": None,
                    "covered_topics": ["Практика"],
                    "reason_code": "sufficient",
                }
            ),
        ]
    )
    app = create_app(database_url="sqlite://", llm_provider=provider)

    with TestClient(app) as client:
        with DatabaseSession(app.state.database_engine) as database:
            survey = Survey(
                title="Учебный процесс",
                goal="Собрать обратную связь",
                questions=["Что запомнилось?", "Что стоит улучшить?"],
            )
            database.add(survey)
            database.commit()
            survey_id = survey.id

        assert client.get(f"/api/surveys/{survey_id}").status_code == 200
        started = client.post(f"/api/surveys/{survey_id}/sessions")
        assert started.status_code == 201
        session_id = started.json()["session_id"]
        assert started.json()["message"] == "Что вам запомнилось?"

        clarification = client.post(
            f"/api/sessions/{session_id}/messages",
            json={"content": "Нормально."},
        )
        assert clarification.json()["message"] == "Какое задание вам запомнилось?"
        assert clarification.json()["is_complete"] is False

        next_question = client.post(
            f"/api/sessions/{session_id}/messages",
            json={"content": "Мне понравилось."},
        )
        assert next_question.json()["message"] == "Что стоит улучшить?"
        assert next_question.json()["is_complete"] is False

        finished = client.post(
            f"/api/sessions/{session_id}/messages",
            json={"content": "Нужно добавить больше практических занятий."},
        )
        assert finished.json()["message"] == "Спасибо за ответы! Интервью завершено."
        assert finished.json()["is_complete"] is True
        rejected = client.post(
            f"/api/sessions/{session_id}/messages",
            json={"content": "Дополнительный ответ."},
        )
        assert rejected.status_code == 409

        with DatabaseSession(app.state.database_engine) as database:
            interview = database.get(InterviewSession, session_id)
            messages = (
                database.query(Message).filter_by(session_id=session_id).order_by(Message.id).all()
            )

        assert interview is not None
        assert interview.current_question_index == 2
        assert interview.clarification_count == 0
        assert [message.role for message in messages] == [
            "assistant",
            "user",
            "assistant",
            "user",
            "assistant",
            "user",
            "assistant",
        ]
        assert messages[1].content == "Нормально."
        assert len(provider.requests) == 3
        first_answer = json.loads(provider.requests[1][-1]["content"])
        assert first_answer["answer"] == "Нормально."
        assert first_answer["current_question"] == "Что запомнилось?"
        final_answer = json.loads(provider.requests[2][-1]["content"])
        assert final_answer["answer"] == "Нужно добавить больше практических занятий."
        assert final_answer["current_question"] == "Что стоит улучшить?"


def test_interviewer_message_contains_at_most_one_question() -> None:
    provider = FakeProvider(["Как прошли занятия? Что было сложнее?"])
    app = create_app(database_url="sqlite://", llm_provider=provider)

    with TestClient(app) as client:
        with DatabaseSession(app.state.database_engine) as database:
            survey = Survey(
                title="Учёба",
                goal="Узнать мнение",
                questions=["Как прошли занятия?"],
            )
            database.add(survey)
            database.commit()
            survey_id = survey.id

        response = client.post(f"/api/surveys/{survey_id}/sessions")

    assert response.json()["message"] == "Как прошли занятия?"


def test_crisis_answer_finishes_interview_without_calling_llm() -> None:
    provider = FakeProvider(["Первый вопрос?"])
    app = create_app(
        database_url="sqlite://",
        llm_provider=provider,
        crisis_contacts="Контакт психологической службы для теста",
    )

    with TestClient(app) as client:
        with DatabaseSession(app.state.database_engine) as database:
            survey = Survey(
                title="Самочувствие",
                goal="Спросить о самочувствии",
                questions=["Как вы себя чувствуете?", "Что помогает?"],
            )
            database.add(survey)
            database.commit()
            survey_id = survey.id

        started = client.post(f"/api/surveys/{survey_id}/sessions")
        session_id = started.json()["session_id"]
        response = client.post(
            f"/api/sessions/{session_id}/messages",
            json={"content": "Мне сейчас очень тяжело, не хочу жить."},
        )
        rejected = client.post(
            f"/api/sessions/{session_id}/messages",
            json={"content": "Продолжу интервью."},
        )

        with DatabaseSession(app.state.database_engine) as database:
            interview = database.get(InterviewSession, session_id)
            messages = (
                database.query(Message).filter_by(session_id=session_id).order_by(Message.id).all()
            )

    assert response.status_code == 200
    assert response.json()["is_crisis"] is True
    assert response.json()["is_complete"] is True
    assert response.json()["crisis_contacts"] == "Контакт психологической службы для теста"
    assert rejected.status_code == 409
    assert interview is not None
    assert interview.is_crisis
    assert interview.current_question_index == 2
    assert messages[-1].content.endswith("Контакт психологической службы для теста")

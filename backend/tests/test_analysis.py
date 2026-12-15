import asyncio
import json
from collections.abc import Sequence

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session as DatabaseSession

from app.analysis.summary import SummaryDraft
from app.llm.fake import FakeProvider
from app.llm.provider import ChatMessage
from app.main import create_app
from app.models import InterviewSession, Message, Survey


def test_default_fake_provider_returns_valid_empty_summary() -> None:
    provider = FakeProvider()
    messages: list[ChatMessage] = [
        {"role": "system", "content": "Сделай сводку"},
        {
            "role": "user",
            "content": json.dumps({"interviews": [], "response_schema": {}}),
        },
    ]

    summary = asyncio.run(provider.get_json_response(messages, SummaryDraft))

    assert summary.topics == []


class RecordingFakeProvider(FakeProvider):
    def __init__(self) -> None:
        super().__init__([])
        self.requests: list[list[ChatMessage]] = []
        self.response = ""

    async def get_response(self, messages: Sequence[ChatMessage]) -> str:
        self.requests.append(list(messages))
        return self.response


def test_analysis_anonymizes_counts_unique_sessions_and_checks_quotes() -> None:
    draft = {
        "topics": [
            {
                "name": "Практические занятия",
                "respondent_session_ids": [1, 1, 2, 999, 3],
                "strengths": ["Есть полезные примеры"],
                "problems": ["Мало практики"],
                "suggestions": ["Добавить упражнения"],
                "quotes": [
                    {"session_id": 1, "text": "Занятия полезные"},
                    {"session_id": 1, "text": "Цитата, которой нет в ответе"},
                    {"session_id": 2, "text": "практики мало"},
                ],
            }
        ]
    }
    provider = RecordingFakeProvider()
    app = create_app(database_url="sqlite://", llm_provider=provider)

    with TestClient(app) as client:
        with DatabaseSession(app.state.database_engine) as database:
            survey = Survey(
                title="Обратная связь",
                goal="Улучшить занятия",
                questions=["Что понравилось?", "Что изменить?", "Что добавить?"],
            )
            database.add(survey)
            database.flush()
            sessions = []
            for is_crisis, current_question_index, answer in [
                (False, 3, "Занятия полезные. student@example.com"),
                (False, 3, "В группе 4618 практики мало, звоните +7 (900) 123-45-67."),
                (True, 3, "Кризисный ответ"),
                (False, 2, "Незавершённое интервью"),
            ]:
                interview = InterviewSession(
                    survey_id=survey.id,
                    current_question_index=current_question_index,
                    is_crisis=is_crisis,
                )
                database.add(interview)
                database.flush()
                database.add(Message(session_id=interview.id, role="user", content=answer))
                sessions.append(interview)
            database.commit()
            survey_id = survey.id
            crisis_session_id = sessions[2].id
            draft["topics"][0]["respondent_session_ids"] = [
                sessions[0].id,
                sessions[0].id,
                sessions[1].id,
                999,
                crisis_session_id,
            ]
            draft["topics"][0]["quotes"][0]["session_id"] = sessions[0].id
            draft["topics"][0]["quotes"][2]["session_id"] = sessions[1].id
            provider.response = json.dumps(draft, ensure_ascii=False)

        response = client.post(f"/api/surveys/{survey_id}/analysis")

    assert response.status_code == 200, response.text
    summary = response.json()
    assert summary["completed_interviews"] == 2
    assert summary["topics"][0]["respondent_count"] == 2
    assert summary["topics"][0]["quotes"] == ["Занятия полезные", "практики мало"]
    prompt = "\n".join(message["content"] for request in provider.requests for message in request)
    assert "student@example.com" not in prompt
    assert "123-45-67" not in prompt
    assert "4618" not in prompt
    assert "[EMAIL]" in prompt
    assert "[ГРУППА]" in prompt


def test_analysis_requires_at_least_one_completed_interview() -> None:
    app = create_app(database_url="sqlite://", llm_provider=FakeProvider([]))

    with TestClient(app) as client:
        with DatabaseSession(app.state.database_engine) as database:
            survey = Survey(
                title="Опрос",
                goal="Цель",
                questions=["1?", "2?", "3?"],
            )
            database.add(survey)
            database.commit()
            survey_id = survey.id

        response = client.post(f"/api/surveys/{survey_id}/analysis")

    assert response.status_code == 400

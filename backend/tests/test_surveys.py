from fastapi.testclient import TestClient

from app.main import create_app


def test_create_survey_and_fetch_it_for_respondent() -> None:
    app = create_app(database_url="sqlite://")

    with TestClient(app) as client:
        created = client.post(
            "/api/surveys",
            json={
                "title": "  Обратная связь  ",
                "goal": "  Улучшить практические занятия  ",
                "questions": [
                    "  Что было полезно?  ",
                    "  Что стоит изменить?  ",
                    "  Что добавить?  ",
                ],
            },
        )

        assert created.status_code == 201
        survey = created.json()
        assert survey["title"] == "Обратная связь"
        assert survey["goal"] == "Улучшить практические занятия"
        assert survey["questions"] == [
            "Что было полезно?",
            "Что стоит изменить?",
            "Что добавить?",
        ]

        respondent_view = client.get(f"/api/surveys/{survey['id']}")

    assert respondent_view.status_code == 200
    assert respondent_view.json() == survey


def test_create_survey_requires_three_to_five_nonempty_questions() -> None:
    app = create_app(database_url="sqlite://")
    base_payload = {
        "title": "Учебный процесс",
        "goal": "Собрать мнение студентов",
        "questions": ["Вопрос 1?", "Вопрос 2?"],
    }

    with TestClient(app) as client:
        too_few = client.post("/api/surveys", json=base_payload)
        too_many = client.post(
            "/api/surveys",
            json={**base_payload, "questions": [f"Вопрос {index}?" for index in range(6)]},
        )
        blank_question = client.post(
            "/api/surveys",
            json={**base_payload, "questions": ["Вопрос 1?", "  ", "Вопрос 3?"]},
        )
        blank_title = client.post(
            "/api/surveys",
            json={**base_payload, "title": "  "},
        )

    assert too_few.status_code == 422
    assert too_many.status_code == 422
    assert blank_question.status_code == 422
    assert blank_title.status_code == 422

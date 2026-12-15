from fastapi.testclient import TestClient
from sqlalchemy import inspect, text
from sqlalchemy.orm import Session as DatabaseSession

from app.database import create_database_engine, create_tables
from app.main import create_app
from app.models import InterviewSession, Message, Survey


def test_app_startup_creates_tables() -> None:
    application = create_app()

    with TestClient(application):
        table_names = inspect(application.state.database_engine).get_table_names()

    assert {"surveys", "sessions", "messages"} <= set(table_names)


def test_create_and_read_survey_session_and_message() -> None:
    engine = create_database_engine("sqlite://")
    create_tables(engine)

    with DatabaseSession(engine) as database:
        survey = Survey(
            title="Условия обучения",
            goal="Собрать обратную связь",
            questions=["Что улучшить?"],
        )
        database.add(survey)
        database.flush()

        interview = InterviewSession(survey_id=survey.id)
        database.add(interview)
        database.flush()

        message = Message(session_id=interview.id, role="user", content="Больше практики.")
        database.add(message)
        database.commit()

        stored_survey = database.get(Survey, survey.id)
        stored_session = database.get(InterviewSession, interview.id)
        stored_message = database.get(Message, message.id)

        assert stored_survey is not None
        assert stored_survey.title == "Условия обучения"
        assert stored_survey.questions == ["Что улучшить?"]
        assert stored_session is not None
        assert stored_session.survey_id == stored_survey.id
        assert stored_message is not None
        assert stored_message.content == "Больше практики."

    engine.dispose()


def test_create_tables_adds_crisis_flag_to_existing_sessions_table() -> None:
    engine = create_database_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE sessions ("
                "id INTEGER PRIMARY KEY, "
                "survey_id INTEGER NOT NULL, "
                "current_question_index INTEGER NOT NULL DEFAULT 0, "
                "clarification_count INTEGER NOT NULL DEFAULT 0, "
                "created_at DATETIME NOT NULL)"
            )
        )

    create_tables(engine)

    columns = {column["name"] for column in inspect(engine).get_columns("sessions")}
    assert "is_crisis" in columns
    engine.dispose()

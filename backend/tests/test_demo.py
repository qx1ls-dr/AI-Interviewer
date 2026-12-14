from sqlalchemy import func, select
from sqlalchemy.orm import Session as DatabaseSession

from app.database import create_database_engine, create_tables
from app.demo import DEMO_ANSWERS, DEMO_QUESTIONS, seed_demo
from app.models import InterviewSession, Message, Survey


def test_seed_demo_creates_five_complete_interviews_once() -> None:
    engine = create_database_engine("sqlite://")
    create_tables(engine)

    with DatabaseSession(engine) as database:
        survey_id = seed_demo(database)
        assert seed_demo(database) == survey_id

        survey = database.get(Survey, survey_id)
        assert survey is not None
        assert survey.questions == DEMO_QUESTIONS
        assert database.scalar(
            select(func.count())
            .select_from(InterviewSession)
            .where(InterviewSession.survey_id == survey_id)
        ) == len(DEMO_ANSWERS)
        assert (
            database.scalar(
                select(func.count())
                .select_from(Message)
                .join(InterviewSession)
                .where(InterviewSession.survey_id == survey_id)
            )
            == len(DEMO_ANSWERS) * len(DEMO_QUESTIONS) * 2
        )

    engine.dispose()

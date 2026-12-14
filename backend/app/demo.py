"""Подготовка синтетических интервью для локальной демонстрации."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import create_database_engine, create_tables
from app.models import InterviewSession, Message, Survey
from app.records import Participation, Plan

DEMO_TITLE = "Демо: семинарские занятия"
DEMO_QUESTIONS = [
    "Что помогает вам осваивать материал на семинарах?",
    "Что хотелось бы изменить в формате занятий?",
    "Как сделать обсуждения и практику полезнее?",
]
DEMO_ANSWERS = [
    [
        "Разбор практических примеров помогает связать теорию с задачами.",
        "Хотелось бы оставить больше времени на самостоятельные упражнения.",
        "Короткие задания перед обсуждением помогли бы подготовиться.",
    ],
    [
        "Пошаговый разбор решений помогает лучше понять сложные темы.",
        "Иногда на самостоятельную практику остаётся мало времени.",
        "Полезно было бы заранее видеть условия практических задач.",
    ],
    [
        "Примеры из учебных проектов делают материал понятнее.",
        "Хотелось бы чаще пробовать решать задачи самостоятельно.",
        "Обсуждение нескольких вариантов решения помогает разобраться.",
    ],
    [
        "Совместный разбор задач помогает закрепить новую тему.",
        "На семинарах можно добавить ещё несколько практических заданий.",
        "Небольшие задания к каждой теме помогли бы готовиться заранее.",
    ],
    [
        "Наглядные примеры помогают применять теорию.",
        "Не хватает времени на разбор самостоятельных решений.",
        "Хотелось бы решать задачи в парах.",
    ],
]


def seed_demo(database: Session) -> int:
    """Создать демо-опрос и пять завершённых интервью, если их ещё нет."""
    existing_survey = database.scalar(select(Survey).where(Survey.title == DEMO_TITLE))
    if existing_survey is not None:
        return existing_survey.id

    survey = Survey(
        title=DEMO_TITLE,
        goal="Показать сценарий обратной связи о семинарских занятиях.",
        questions=DEMO_QUESTIONS,
    )
    database.add(survey)
    database.flush()

    database.add(
        Plan(survey_id=survey.id, state="published", codebook=["Практические занятия", "Прочее"])
    )
    for answers in DEMO_ANSWERS:
        interview = InterviewSession(
            survey_id=survey.id,
            current_question_index=len(DEMO_QUESTIONS),
        )
        database.add(interview)
        database.flush()

        database.add(Participation(session_id=interview.id, status="confirmed"))
        for question, answer in zip(DEMO_QUESTIONS, answers, strict=True):
            database.add_all(
                [
                    Message(session_id=interview.id, role="assistant", content=question),
                    Message(session_id=interview.id, role="user", content=answer),
                ]
            )

    database.commit()
    return survey.id


def main() -> None:
    settings = get_settings()
    if (
        settings.protected
        or settings.analytics_database_url
        or not settings.database_url.startswith("sqlite")
    ):
        raise SystemExit("Демо доступно только в локальном открытом режиме SQLite")
    engine = create_database_engine(settings.database_url)
    create_tables(engine)
    try:
        with Session(engine) as database:
            survey_id = seed_demo(database)
    finally:
        engine.dispose()

    print(f"Демо-опрос: http://localhost:5173/s/{survey_id}")
    print(f"Результаты: http://localhost:5173/results/{survey_id}")


if __name__ == "__main__":
    main()

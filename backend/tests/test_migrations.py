import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, select
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from app.access import IDENTITY_TABLES, User
from app.config import get_settings
from app.database import create_database_engine
from app.import_legacy import LegacyImportError, import_legacy
from app.models import Base, InterviewSession, Message, Survey
from app.privacy.anonymize import Redactor
from app.records import PRIVATE_TABLES, Invite, Original, Owner, Participation, Plan, Turn

RAW = "Для примера: sample@example.test"
REDACTED = "Для примера: [EMAIL]"


@pytest.fixture
def targets(tmp_path, monkeypatch):
    urls = {
        "IDENTITY_DATABASE_URL": f"sqlite:///{(tmp_path / 'identity.sqlite3').as_posix()}",
        "ANALYTICS_DATABASE_URL": f"sqlite:///{(tmp_path / 'analytics.sqlite3').as_posix()}",
    }
    for key, value in urls.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    settings = get_settings()
    identity = create_database_engine(settings.identity_database_url)
    analytics = create_database_engine(settings.analytics_database_url)
    config = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    try:
        yield settings, identity, analytics, config
    finally:
        identity.dispose()
        analytics.dispose()
        get_settings.cache_clear()


@pytest.fixture
def empty_targets(targets):
    _, identity, _, config = targets
    command.upgrade(config, "head")
    with Session(identity) as database:
        database.add(User(username="organizer", role="organizer", password_hash="synthetic"))
        database.commit()
    return targets[:3]


@pytest.fixture
def old_source(tmp_path):
    source = tmp_path / "source.sqlite3"
    with closing(sqlite3.connect(source)) as database:
        database.executescript(
            """
            CREATE TABLE surveys (
                id INTEGER PRIMARY KEY, title TEXT, goal TEXT, questions JSON, created_at TEXT
            );
            CREATE TABLE sessions (
                id INTEGER PRIMARY KEY, survey_id INTEGER REFERENCES surveys (id),
                current_question_index INTEGER, clarification_count INTEGER, created_at TEXT
            );
            CREATE TABLE messages (
                id INTEGER PRIMARY KEY, session_id INTEGER REFERENCES sessions (id),
                role TEXT, content TEXT, created_at TEXT
            );
            INSERT INTO surveys VALUES (
                51, 'Тестовый опрос', 'Синтетическая цель', '["Что улучшить?"]',
                '2025-01-01 08:00:00'
            );
            INSERT INTO sessions VALUES (31, 51, 1, 0, '2025-01-01 09:00:00');
            INSERT INTO sessions VALUES (41, 51, 0, 0, '2025-01-01 10:00:00');
            INSERT INTO messages VALUES (
                101, 31, 'assistant', 'Что улучшить?', '2025-01-01 09:00:00'
            );
            """
        )
        database.execute(
            "INSERT INTO messages VALUES (102, 31, 'user', ?, '2025-01-01 09:01:00')", (RAW,)
        )
        database.commit()
    return source


def test_upgrade_separates_and_keeps_data(targets):
    _, identity, analytics, config = targets
    command.upgrade(config, "head")
    private = {table.name for table in IDENTITY_TABLES + PRIVATE_TABLES}
    for engine, tables in (
        (identity, private),
        (analytics, set(Base.metadata.tables) - private),
    ):
        assert set(inspect(engine).get_table_names()) == tables | {"alembic_version"}
        for table in tables:
            assert {col["name"] for col in inspect(engine).get_columns(table)} == set(
                Base.metadata.tables[table].columns.keys()
            )
        with engine.connect() as connection:
            assert connection.exec_driver_sql("SELECT version_num FROM alembic_version").scalar()

    with Session(analytics) as database:
        database.add(Survey(title="Проверка", goal="Тест", questions=["Вопрос?"]))
        database.commit()
    command.upgrade(config, "head")
    with Session(analytics) as database:
        assert database.scalar(select(Survey.title)) == "Проверка"


def test_upgrade_rejects_live_legacy_source(targets, old_source, monkeypatch):
    _, _, _, config = targets
    monkeypatch.setenv("ANALYTICS_DATABASE_URL", f"sqlite:///{old_source.as_posix()}")
    get_settings.cache_clear()
    before = old_source.read_bytes()
    with pytest.raises(RuntimeError, match="отдельный импорт"):
        command.upgrade(config, "head")
    assert old_source.read_bytes() == before


def test_import_makes_backup_and_separates_raw_text(empty_targets, old_source, tmp_path):
    settings, identity, analytics = empty_targets
    before = old_source.read_bytes()
    backup = tmp_path / "backup.sqlite3"
    counts = import_legacy(old_source, backup, "Organizer", settings, Redactor())
    assert counts == {"surveys": 1, "sessions": 2, "messages": 2, "answers": 1}
    assert old_source.read_bytes() == before
    with closing(sqlite3.connect(backup)) as database:
        assert database.execute("SELECT content FROM messages WHERE role = 'user'").fetchone() == (
            RAW,
        )
    with Session(analytics) as database:
        assert database.scalar(select(Plan.state)) == "closed"
        ids = set(database.scalars(select(InterviewSession.id)))
        assert len(ids) == 2 and ids.isdisjoint({31, 41})
        assert set(database.scalars(select(Participation.status))) == {"active", "confirmed"}
        message = database.scalar(select(Message).where(Message.role == "user"))
        assert message.content == REDACTED
        turn = database.scalar(select(Turn))
        assert turn.message_id == message.id
        survey_id, sid, key = (
            database.scalar(select(Survey.id)),
            turn.session_id,
            turn.client_message_id,
        )
    with Session(identity) as database:
        original = database.scalar(select(Original))
        assert (original.content, original.session_id, original.client_message_id) == (
            RAW,
            sid,
            key,
        )
        owner = database.get(Owner, survey_id)
        assert database.get(User, owner.user_id).username == "organizer"
        assert database.scalar(select(Invite)) is None

    with pytest.raises(LegacyImportError, match="уже содержит"):
        import_legacy(old_source, tmp_path / "repeat.sqlite3", "organizer", settings, Redactor())
    assert not (tmp_path / "repeat.sqlite3").exists()


def test_rolls_back_both_targets_if_analytics_commit_fails(
    empty_targets, old_source, tmp_path, monkeypatch
):
    (
        settings,
        identity,
        analytics,
    ) = empty_targets
    backup = tmp_path / "backup.sqlite3"
    original_commit = Connection.commit

    def fail_commit(connection):
        if connection.engine.url == analytics.url:
            raise RuntimeError("Синтетическая ошибка записи")
        original_commit(connection)

    monkeypatch.setattr(Connection, "commit", fail_commit)
    with pytest.raises(RuntimeError, match="Синтетическая ошибка"):
        import_legacy(old_source, backup, "organizer", settings, Redactor())
    assert backup.exists()
    with Session(identity) as database:
        assert database.scalar(select(User.username)) == "organizer"
        assert database.scalar(select(Owner)) is None
        assert database.scalar(select(Original)) is None
    with Session(analytics) as database:
        assert database.scalar(select(Survey)) is None
        assert database.scalar(select(Message)) is None

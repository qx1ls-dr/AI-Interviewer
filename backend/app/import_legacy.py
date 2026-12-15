"""Одноразовый импорт SQLite 0.1 в раздельные базы."""

import argparse
import json
import os
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from sys import stderr
from uuid import uuid4

from sqlalchemy import delete, func, inspect, select, text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from app.access import IDENTITY_TABLES, User
from app.config import Settings, get_settings
from app.database import create_database_engine
from app.models import Base, InterviewSession, Message, Survey
from app.privacy.anonymize import Redactor, configure_privacy
from app.records import PRIVATE_TABLES, Event, Original, Owner, Participation, Plan, Turn


class LegacyImportError(RuntimeError):
    """Диагностика, которую можно вывести без исходных данных."""


def _sqlite_path(connection: Connection) -> Path | None:
    if connection.dialect.name == "sqlite":
        for _, name, file in connection.exec_driver_sql("PRAGMA database_list"):
            if name == "main" and file:
                return Path(file).resolve()
    return None


def _same_file(first: Path, second: Path) -> bool:
    return first == second or (first.exists() and second.exists() and first.samefile(second))


@contextmanager
def target_connections(settings: Settings) -> Iterator[dict[str, Connection]]:
    urls = {
        "identity": settings.identity_database_url,
        "analytics": settings.analytics_database_url,
    }
    if not all(urls.values()) or len(set(urls.values())) != 2:
        raise LegacyImportError("Укажите разные IDENTITY_DATABASE_URL и ANALYTICS_DATABASE_URL")
    with ExitStack() as stack:
        connections = {}
        for name, url in urls.items():
            engine = create_database_engine(url)
            stack.callback(engine.dispose)
            connections[name] = stack.enter_context(engine.connect())
        first, second = connections.values()
        if first.dialect.name == second.dialect.name == "postgresql":
            location = "SELECT current_database(), inet_server_addr(), inet_server_port()"
            if first.exec_driver_sql(location).one() == second.exec_driver_sql(location).one():
                raise LegacyImportError("Оба подключения указывают на одну базу PostgreSQL")
        first_path, second_path = _sqlite_path(first), _sqlite_path(second)
        if first_path and second_path and _same_file(first_path, second_path):
            raise LegacyImportError("Оба подключения указывают на один файл SQLite")
        for connection in connections.values():
            connection.rollback()
        yield connections


def _copy_source(source: Path, backup: Path) -> None:
    descriptor = os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(descriptor)
    try:
        with (
            closing(sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)) as old,
            closing(sqlite3.connect(backup)) as copy,
        ):
            old.backup(copy)
            if copy.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise LegacyImportError(
                    "Проверка целостности резервной копии SQLite завершилась ошибкой"
                )
    except BaseException:
        backup.unlink()
        raise


def _count(database: Session, table):
    return database.scalar(select(func.count()).select_from(table))


def _lock(connection: Connection, tables) -> None:
    if connection.dialect.name == "sqlite":
        connection.exec_driver_sql("BEGIN IMMEDIATE")
    elif connection.dialect.name == "postgresql":
        names = ", ".join(sorted(table.name for table in tables))
        connection.execute(text(f"LOCK TABLE {names} IN SHARE ROW EXCLUSIVE MODE"))
    else:
        raise LegacyImportError("Импорт поддерживает только PostgreSQL и SQLite")


def _timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


def _session_ids(ids: set[int]) -> dict[int, int]:
    used = set(ids)
    result = {}
    for old in ids:
        while (new := ((1 << 30) + secrets.randbelow(1 << 30))) in used:
            pass
        used.add(new)
        result[old] = new
    return result


def _import_rows(old, analytics, identity, organizer_id, redact):
    if {
        row[0]
        for row in old.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        if not row[0].startswith("sqlite_")
    } != {"surveys", "sessions", "messages"}:
        raise LegacyImportError("Ожидался файл SQLite 0.1 с таблицами surveys, sessions и messages")
    if old.execute("PRAGMA foreign_key_check").fetchone():
        raise LegacyImportError("В исходной SQLite нарушены связи между таблицами")

    surveys = {}
    for row in old.execute(
        "SELECT id, title, goal, questions, created_at FROM surveys ORDER BY id"
    ):
        questions = json.loads(row["questions"])
        if not isinstance(questions, list) or not all(isinstance(q, str) for q in questions):
            raise LegacyImportError("План опроса в исходной SQLite имеет неверный формат")
        survey = Survey(
            title=redact(row["title"])[:200],
            goal=redact(row["goal"]),
            questions=[redact(question) for question in questions],
            created_at=_timestamp(row["created_at"]),
        )
        analytics.add(survey)
        analytics.flush()
        surveys[row["id"]] = survey
        analytics.add(Plan(survey_id=survey.id, state="closed"))
        identity.add(Owner(survey_id=survey.id, user_id=organizer_id))

    imported_at = datetime.now(UTC)
    sessions = _session_ids({row[0] for row in old.execute("SELECT id FROM sessions")})
    columns = {row[1] for row in old.execute("PRAGMA table_info(sessions)")}
    crisis = "is_crisis" if "is_crisis" in columns else "0 AS is_crisis"
    for row in old.execute(
        f"SELECT id, survey_id, current_question_index, clarification_count, {crisis} FROM sessions"
    ):
        survey = surveys[row["survey_id"]]
        sid = sessions[row["id"]]
        index = row["current_question_index"]
        item = InterviewSession(
            id=sid,
            survey_id=survey.id,
            current_question_index=index,
            clarification_count=row["clarification_count"],
            is_crisis=bool(row["is_crisis"]),
            created_at=imported_at,
        )
        status = "active"
        if item.is_crisis:
            status = "crisis"
        elif survey.questions and index >= len(survey.questions):
            status = "confirmed"
        analytics.add_all((item, Participation(session_id=sid, status=status)))
    analytics.flush()

    for row in old.execute("SELECT session_id, role, content FROM messages ORDER BY id"):
        role, raw = row["role"], row["content"]
        if role not in {"assistant", "user"}:
            raise LegacyImportError("В исходной SQLite обнаружена неизвестная роль сообщения")
        sid = sessions[row["session_id"]]
        message = Message(session_id=sid, role=role, content=redact(raw), created_at=imported_at)
        analytics.add(message)
        if role == "user":
            key = uuid4().hex
            analytics.flush()
            analytics.add(Turn(session_id=sid, client_message_id=key, message_id=message.id))
            identity.add(Original(session_id=sid, client_message_id=key, content=raw))

    identity.flush()
    analytics.flush()
    counts = {
        table: old.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        for table in ("surveys", "sessions", "messages")
    }
    counts["answers"] = old.execute("SELECT count(*) FROM messages WHERE role = 'user'").fetchone()[
        0
    ]
    for database, tables, key in (
        (analytics, (Survey, Plan), "surveys"),
        (analytics, (InterviewSession, Participation), "sessions"),
        (analytics, (Message,), "messages"),
        (analytics, (Turn,), "answers"),
        (identity, (Owner,), "surveys"),
        (identity, (Original,), "answers"),
    ):
        if any(_count(database, table) != counts[key] for table in tables):
            raise LegacyImportError("Количество перенесённых записей не совпало с резервной копией")
    return counts, [survey.id for survey in surveys.values()], list(sessions.values())


def _commit(identity, analytics, survey_ids, session_ids) -> None:
    try:
        identity.commit()
        analytics.commit()
    except BaseException:
        identity.rollback()
        analytics.rollback()
        try:
            # При потере связи после COMMIT проверяем, успела ли аналитика сохраниться.
            with analytics.begin(), identity.begin():
                if session_ids:
                    saved = analytics.scalar(
                        select(InterviewSession.id).where(InterviewSession.id == session_ids[0])
                    )
                elif survey_ids:
                    saved = analytics.scalar(select(Survey.id).where(Survey.id == survey_ids[0]))
                else:
                    saved = None
                if saved is not None:
                    return
                if session_ids:
                    identity.execute(delete(Original).where(Original.session_id.in_(session_ids)))
                if survey_ids:
                    identity.execute(delete(Owner).where(Owner.survey_id.in_(survey_ids)))
        except Exception:
            raise LegacyImportError(
                "Откат не подтверждён. Восстановите обе целевые БД из копий"
            ) from None
        raise


def import_legacy(
    source: Path, backup: Path, organizer: str, settings: Settings, redactor: Redactor
) -> dict[str, int]:
    source = source.resolve(strict=True)
    backup = backup.resolve()
    if not source.is_file() or backup.exists() or _same_file(source, backup):
        raise LegacyImportError("Укажите существующий исходник и новый путь для копии")

    private = IDENTITY_TABLES + PRIVATE_TABLES
    analytics_tables = set(Base.metadata.tables.values()) - set(private)
    with target_connections(settings) as connections:
        identity_conn = connections["identity"]
        analytics_conn = connections["analytics"]
        for connection, expected in ((identity_conn, private), (analytics_conn, analytics_tables)):
            path = _sqlite_path(connection)
            if path and (_same_file(source, path) or _same_file(backup, path)):
                raise LegacyImportError(
                    "SQLite источник, копия и целевые БД должны быть разными файлами"
                )
            names = set(inspect(connection).get_table_names())
            required = {table.name for table in expected}
            if names != required | {"alembic_version"}:
                raise LegacyImportError("Выполните alembic upgrade head для раздельных целевых БД")
            connection.rollback()
            _lock(connection, expected)

        with Session(identity_conn) as identity, Session(analytics_conn) as analytics:
            organizer_id = identity.scalar(
                select(User.id).where(
                    User.username == organizer.strip().lower(),
                    User.role == "organizer",
                    User.active.is_(True),
                )
            )
            if organizer_id is None:
                raise LegacyImportError("В identity нет указанного активного организатора")
            if any(_count(identity, table) for table in PRIVATE_TABLES if table != Event.__table__):
                raise LegacyImportError("Целевая identity уже содержит данные опросов")
            if any(_count(analytics, table) for table in analytics_tables):
                raise LegacyImportError("Целевая analytics уже содержит данные")

            _copy_source(source, backup)
            with closing(sqlite3.connect(f"{backup.as_uri()}?mode=ro", uri=True)) as old:
                old.row_factory = sqlite3.Row
                counts, survey_ids, session_ids = _import_rows(
                    old, analytics, identity, organizer_id, redactor
                )
            _commit(identity_conn, analytics_conn, survey_ids, session_ids)
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--backup", type=Path, required=True)
    parser.add_argument("--organizer", required=True, help="Логин активного организатора")
    args = parser.parse_args()
    try:
        settings = get_settings()
        # Исторические реплики очищаются Natasha независимо от режима запуска приложения.
        redactor = configure_privacy(settings.model_copy(update={"app_env": "pilot"}))
        counts = import_legacy(args.source, args.backup, args.organizer, settings, redactor)
    except LegacyImportError as error:
        print(str(error), file=stderr)
        raise SystemExit(1) from None
    except (Exception, KeyboardInterrupt):
        print("Импорт прерван. Проверьте копию и обе целевые БД перед повтором.", file=stderr)
        raise SystemExit(1) from None
    print(
        f"Перенесено {counts['surveys']} опросов, {counts['sessions']} интервью, "
        f"{counts['messages']} реплик и {counts['answers']} исходных ответов."
    )


if __name__ == "__main__":
    main()

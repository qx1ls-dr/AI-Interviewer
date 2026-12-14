"""Один номер ревизии для двух независимых наборов таблиц."""

from alembic import context
from sqlalchemy import column, inspect, select, table

from app.access import IDENTITY_TABLES
from app.config import get_settings
from app.import_legacy import target_connections
from app.models import Base
from app.records import PRIVATE_TABLES

identity = set(IDENTITY_TABLES + PRIVATE_TABLES)
tables = {
    "identity": identity,
    "analytics": set(Base.metadata.tables.values()) - identity,
}

if context.is_offline_mode():
    raise RuntimeError("Для раздельного обновления БД нужно подключение к обеим базам")

with target_connections(get_settings()) as connections:
    for kind, connection in connections.items():
        existing = set(inspect(connection).get_table_names())
        foreign = {table.name for name, group in tables.items() if name != kind for table in group}
        if existing & foreign:
            raise RuntimeError(f"В БД {kind} обнаружены таблицы другой БД")
        # Формат 0.1 может содержать необезличенный текст. Проверяем до DDL в обеих БД.
        if kind == "analytics" and "survey_plans" not in existing:
            for name in existing & {"surveys", "sessions", "messages"}:
                legacy = table(name, column("id"))
                if connection.scalar(select(legacy.c.id).limit(1)) is not None:
                    raise RuntimeError("Для SQLite 0.1 с данными используйте отдельный импорт")
    for kind, connection in connections.items():
        connection.commit()  # Инспекция выше открывает транзакцию SQLAlchemy.
        context.configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations(kind=kind)

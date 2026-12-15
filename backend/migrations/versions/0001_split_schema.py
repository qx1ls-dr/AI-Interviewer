"""Создать раздельные схемы identity и analytics."""

import sqlalchemy as sa
from alembic import op

revision = "0001_split_schema"
down_revision = None
branch_labels = None
depends_on = None


def _create_table(name, *columns):
    if not sa.inspect(op.get_bind()).has_table(name):
        op.create_table(name, *columns)
        return
    expected = {column.name for column in columns if isinstance(column, sa.Column)}
    actual = {column["name"] for column in sa.inspect(op.get_bind()).get_columns(name)}
    if not expected <= actual:
        raise RuntimeError(f"Существующая таблица {name} не соответствует ревизии")


def _id(name="id"):
    return sa.Column(name, sa.Integer(), primary_key=True)


def _required(name, type_):
    return sa.Column(name, type_, nullable=False)


def _index(table, column):
    name = f"ix_{table}_{column}"
    if not any(index["name"] == name for index in sa.inspect(op.get_bind()).get_indexes(table)):
        op.create_index(name, table, [column])


def _identity():
    dt = sa.DateTime(timezone=True)
    _create_table(
        "users",
        _id(),
        sa.Column("username", sa.String(64), nullable=False, unique=True),
        _required("role", sa.String(16)),
        _required("password_hash", sa.String(255)),
        _required("active", sa.Boolean()),
        _required("version", sa.Integer()),
    )
    _create_table(
        "user_sessions",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        _required("user_version", sa.Integer()),
        _required("expires_at", dt),
    )
    _index("user_sessions", "user_id")
    _index("user_sessions", "expires_at")
    _create_table("survey_owners", _id("survey_id"), _required("user_id", sa.Integer()))
    _index("survey_owners", "user_id")
    _create_table(
        "invitations",
        _id(),
        _required("survey_id", sa.Integer()),
        sa.Column("digest", sa.String(), nullable=False, unique=True),
        _required("revoked", sa.Boolean()),
        sa.Column("browser", sa.String(), unique=True),
        sa.Column("session_id", sa.Integer(), unique=True),
        sa.Column("consent_at", dt),
        sa.Column("consent_version", sa.String()),
    )
    _index("invitations", "survey_id")
    _create_table(
        "original_answers",
        _id(),
        _required("session_id", sa.Integer()),
        _required("client_message_id", sa.String()),
        _required("content", sa.Text()),
        sa.UniqueConstraint("session_id", "client_message_id"),
    )
    _index("original_answers", "session_id")
    _create_table(
        "audit_events",
        _id(),
        _required("actor", sa.Integer()),
        _required("action", sa.String()),
        _required("survey_id", sa.Integer()),
        _required("created_at", dt),
    )


def _analytics():
    bind = op.get_bind()
    existing = set(sa.inspect(bind).get_table_names())
    dt = sa.DateTime(timezone=True)
    _create_table(
        "surveys",
        _id(),
        _required("title", sa.String(200)),
        _required("goal", sa.Text()),
        _required("questions", sa.JSON()),
        _required("created_at", dt),
    )
    if "sessions" in existing and "is_crisis" not in {
        column["name"] for column in sa.inspect(bind).get_columns("sessions")
    }:
        op.add_column(
            "sessions",
            sa.Column("is_crisis", sa.Boolean(), server_default=sa.false(), nullable=False),
        )
    _create_table(
        "sessions",
        _id(),
        sa.Column("survey_id", sa.Integer(), sa.ForeignKey("surveys.id"), nullable=False),
        _required("current_question_index", sa.Integer()),
        _required("clarification_count", sa.Integer()),
        _required("is_crisis", sa.Boolean()),
        _required("created_at", dt),
    )
    _create_table(
        "messages",
        _id(),
        sa.Column("session_id", sa.Integer(), sa.ForeignKey("sessions.id"), nullable=False),
        _required("role", sa.String(20)),
        _required("content", sa.Text()),
        _required("created_at", dt),
    )
    _create_table(
        "survey_plans",
        _id("survey_id"),
        _required("state", sa.String()),
        _required("threshold", sa.Integer()),
        _required("max_clarifications", sa.Integer()),
        _required("course", sa.String()),
        sa.Column("deadline", dt),
        _required("codebook", sa.JSON()),
        sa.Column("report", sa.JSON()),
        sa.Column("analyzed_at", dt),
        sa.Column("job_id", sa.String()),
        _required("token_limit", sa.Integer()),
    )
    _create_table(
        "participations",
        _id("session_id"),
        _required("status", sa.String()),
        _required("summary", sa.Text()),
        sa.Column("rating", sa.Integer()),
        _required("version", sa.Integer()),
        sa.Column("pending", sa.String()),
        sa.Column("result", sa.JSON()),
    )
    _create_table(
        "turns",
        _id("session_id"),
        sa.Column("client_message_id", sa.String(), primary_key=True),
        _required("message_id", sa.Integer()),
        sa.Column("reply", sa.JSON()),
    )
    _create_table(
        "llm_usage",
        _id(),
        _required("survey_id", sa.Integer()),
        _required("input_tokens", sa.Integer()),
        _required("output_tokens", sa.Integer()),
        _required("elapsed_ms", sa.Integer()),
        _required("error", sa.Boolean()),
        _required("retry", sa.Boolean()),
    )
    _index("llm_usage", "survey_id")


def upgrade(kind: str) -> None:
    {"identity": _identity, "analytics": _analytics}[kind]()


def downgrade(kind: str) -> None:
    raise RuntimeError("Начальная ревизия не удаляет таблицы. Восстановите резервную копию.")

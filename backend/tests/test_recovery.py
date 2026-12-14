"""Восстановление после сбоя одной из двух БД без повторной записи ответа."""

from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.main import create_app
from app.records import Original, Turn, Usage
from tests.test_pilot import SURVEY, Failing, pilot, start


@contextmanager
def interrupted(engine, sql):
    def fail(conn, cursor, statement, params, context, many):
        if statement.startswith(sql):
            raise SQLAlchemyError("Синтетическая ошибка")

    event.listen(engine, "before_cursor_execute", fail)
    try:
        yield
    finally:
        event.remove(engine, "before_cursor_execute", fail)


@pytest.mark.parametrize("private_failure", [True, False])
def test_original_insert_is_retryable(private_failure):
    with pilot() as (client, url):
        chat, headers = start(client, url)
        identity = client.app.state.identity_engine
        analytics = client.app.state.database_engine
        assert identity.hide_parameters and analytics.hide_parameters
        body = dict(content="synthetic@example.org", client_message_id="m", version=0)
        failure = (
            (identity, "INSERT INTO original_answers")
            if private_failure
            else (analytics, "INSERT INTO turns")
        )
        with interrupted(*failure):
            response = client.post(chat + "/messages", headers=headers, json=body)
            assert response.status_code == 503
            assert "synthetic" not in response.text
        assert client.get(chat, headers=headers).json()["pending"] is None
        assert client.post(chat + "/messages", headers=headers, json=body).is_success
        with Session(identity) as private, Session(analytics) as db:
            assert private.scalar(select(func.count()).select_from(Original)) == 1
            assert db.scalar(select(func.count()).select_from(Turn)) == 1


@pytest.mark.parametrize("statement", ["DELETE FROM original_answers", "UPDATE invitations"])
def test_withdrawal_survives_identity_failure(statement):
    with pilot() as (client, url):
        chat, headers = start(client, url)
        identity = client.app.state.identity_engine
        body = dict(content="Пример ответа", client_message_id="m", version=0)
        assert client.post(chat + "/messages", headers=headers, json=body).is_success
        with interrupted(identity, statement):
            assert client.delete(chat, headers=headers).status_code == 503
        assert client.delete(chat).status_code == 404
        assert client.delete(chat, headers=headers).is_success
        with Session(identity) as private:
            assert not private.scalar(select(Original))
        assert client.get(chat, headers=headers).status_code == 404


def test_resume_expanded_redaction_by_id():
    app = create_app(database_url="sqlite://", llm_provider=Failing())
    with TestClient(app) as client:
        client.post("/api/surveys", json=dict(SURVEY, max_clarifications=1))
        assert client.post("/api/surveys/1/sessions").is_success
        chat = "/api/sessions/1"
        key = dict(version=0, client_message_id="m")
        assert client.post(chat + "/messages", json=key).status_code == 422
        body = dict(key, content="@u " * 400)
        assert client.post(chat + "/messages", json=body).status_code == 502
        assert len(client.get(chat).json()["messages"][-1]["content"]) > 2000
        assert client.post(chat + "/messages", json=key).is_success
        assert client.get(chat).json()["version"] == 1


def test_stats_include_requests_before_survey_created():
    with pilot() as (client, _):
        with Session(client.app.state.database_engine) as db:
            db.add(
                Usage(
                    survey_id=0,
                    input_tokens=3,
                    output_tokens=2,
                    elapsed_ms=42,
                    error=False,
                    retry=False,
                )
            )
            db.commit()
        rows = client.get("/api/admin/stats").json()["usage"]
        assert {row["survey_id"]: row["tokens"] for row in rows} == {0: 5, 1: 0}

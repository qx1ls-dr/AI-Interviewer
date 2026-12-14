"""Проверки реальных HTTP-контрактов на вымышленных ответах."""

import secrets
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, inspect, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.llm.fake import FakeProvider
from app.llm.gigachat import GigaChatResponseError
from app.main import create_app
from app.models import InterviewSession, Message
from app.records import Original

SURVEY = dict(
    title="Библиотека",
    goal="Улучшить условия",
    questions=["Когда вы приходите?", "Какие книги нужны?", "Что улучшить?"],
    max_clarifications=0,
)


@contextmanager
def pilot():
    password = secrets.token_urlsafe(24)
    cfg = Settings(
        _env_file=None,
        app_env="test",
        admin_password=password,
        identity_database_url="sqlite://",
        llm_provider="fake",
    )
    app = create_app(database_url="sqlite://", settings=cfg)
    with TestClient(app) as c:
        assert c.get("/api/config").json()["auth_required"]
        assert c.get("/api/surveys").status_code == 401
        assert (
            c.post("/api/auth/login", json=dict(username="admin", password=password)).status_code
            == 200
        )
        survey = c.post("/api/surveys", json=SURVEY)
        assert survey.status_code == 201, survey.text
        assert survey.json()["state"] == "draft"
        url = "/api/surveys/" + str(survey.json()["id"])
        assert c.post(url + "/invitations", json={"count": 1}).status_code == 409
        assert c.patch(url, json=SURVEY).status_code == 200
        assert c.post(url + "/publish").status_code == 200
        assert c.patch(url, json=SURVEY).status_code == 409
        yield c, url


def start(c, url):
    token = c.post(url + "/invitations", json={"count": 1}).json()[0]["token"]
    headers = {"X-Interview-Key": secrets.token_hex(32)}
    data = {"token": token, "consent": True}
    assert (
        c.post("/api/invitations/preview", json={"token": token}, headers=headers).status_code
        == 200
    )
    assert c.post(url + "/sessions", json={"token": token}, headers=headers).status_code == 403
    r = c.post(url + "/sessions", json=data, headers=headers)
    assert r.status_code == 201, r.text
    assert c.post(url + "/sessions", json=data, headers=headers).json() == r.json()
    assert (
        c.post(url + "/sessions", json=data, headers={"X-Interview-Key": "x" * 64}).status_code
        == 403
    )
    chat = "/api/sessions/" + str(r.json()["session_id"])
    assert c.get(chat).status_code == 404
    return chat, headers


def test_pilot_resume_confirm_delete():
    with pilot() as (c, url):
        chat, h = start(c, url)
        for version, t in enumerate(
            ["student@example.com после занятий", "Мало новых книг", "Добавьте время по субботам"]
        ):
            form = dict(content=t, version=version, client_message_id=f"msg-{version}")
            result = c.post(chat + "/messages", json=form, headers=h)
            assert result.status_code == 200, result.text
            assert c.post(chat + "/messages", json=form, headers=h).json() == result.json()
            assert (
                c.post(
                    chat + "/messages", json=dict(form, content="Текст изменился"), headers=h
                ).status_code
                == 409
            )
            assert c.get(chat, headers=h).json()["version"] == version + 1
        assert result.json()["status"] == "review"
        recap = c.post(chat + "/finish", headers=h)
        assert "student@example.com" not in recap.text and "[EMAIL]" in recap.text
        assert (
            c.post(
                chat + "/confirm", headers=h, json=dict(summary="Исправленный отзыв", rating=5)
            ).status_code
            == 200
        )
        assert c.get("/api/surveys").json()[0]["completed"] == 1
        assert "original_answers" not in inspect(c.app.state.database_engine).get_table_names()
        assert "messages" not in inspect(c.app.state.identity_engine).get_table_names()
        with Session(c.app.state.identity_engine) as private:
            assert private.scalar(select(func.count()).select_from(Original)) == 3
        assert c.post(url + "/close").status_code == 200
        confirmation = dict(summary="Исправленный отзыв", rating=5)
        assert c.post(chat + "/confirm", headers=h, json=confirmation).status_code == 200
        assert (
            c.post(chat + "/confirm", headers=h, json=dict(confirmation, rating=1)).status_code
            == 409
        )
        assert c.delete(chat, headers=h).status_code == 200
        assert c.get(chat, headers=h).status_code == 404
        with Session(c.app.state.identity_engine) as private:
            assert not private.scalar(select(Original))
        with Session(c.app.state.database_engine) as db:
            assert not db.scalar(select(Message))
        assert c.get("/api/admin/stats").status_code == 200


def test_other_organizer_cannot_read_or_change_survey():
    with pilot() as (c, url):
        login = dict(username="organizer", password=secrets.token_urlsafe(20))
        assert c.post("/api/admin/users", json=login).is_success
        c.post("/api/auth/logout")
        assert c.post("/api/auth/login", json=login).is_success
        assert c.get("/api/surveys").json() == []
        assert c.get(url).status_code == 404
        assert c.post(url + "/close").status_code == 404
        assert c.get("/api/admin/stats").status_code == 403
        assert c.post(url + "/invitations", json={"count": 2}).status_code == 404


class Failing(FakeProvider):
    def __init__(self):
        super().__init__()
        self.calls = 0

    async def get_response(self, messages):
        self.calls += 1
        if self.calls == 2:
            raise GigaChatResponseError("synthetic")
        return await super().get_response(messages)


@pytest.mark.parametrize("with_key", [True, False])
def test_retry_network_error_does_not_duplicate(with_key):
    app = create_app(database_url="sqlite://", llm_provider=Failing())
    with TestClient(app) as c:
        c.post("/api/surveys", json=dict(SURVEY, max_clarifications=1))
        assert c.post("/api/surveys/1/sessions").status_code == 201
        path = "/api/sessions/1/messages"
        form = {"content": "Вечером"}
        if with_key:
            form.update(client_message_id="msg", version=0)
        assert c.post(path, json=form).status_code == 502
        assert c.get("/api/sessions/1").json()["pending"]
        assert c.post(path, json=form).status_code == 200
        with Session(app.state.database_engine) as db:
            assert len(db.scalars(select(Message).where(Message.role == "user")).all()) == 1


def test_start_failure_leaves_no_empty_interview():
    provider = Failing()
    provider.calls = 1
    app = create_app(database_url="sqlite://", llm_provider=provider)
    with TestClient(app) as c:
        c.post("/api/surveys", json=SURVEY)
        assert c.post("/api/surveys/1/sessions").status_code == 502
        with Session(app.state.database_engine) as db:
            assert not db.scalar(select(InterviewSession))


def test_empty_answer_rejected():
    with TestClient(create_app(database_url="sqlite://")) as c:
        r = c.post("/api/sessions/1/messages", json={"content": "    "})
        assert r.status_code == 422 and "input" not in r.text

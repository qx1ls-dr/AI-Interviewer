"""Порог видимости, источники, повторный запуск и отчёты на синтетических данных."""

import json
import secrets
from contextlib import contextmanager
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.analysis import jobs
from app.config import Settings
from app.llm.fake import FakeProvider
from app.llm.provider import LLMResponseError
from app.main import create_app
from app.models import InterviewSession, Message
from app.records import Participation, Plan

URL = "/api/surveys/1"
ANALYSIS = URL + "/analysis"
DATA = {
    "title": "=Демонстрация",
    "goal": "Улучшить занятия",
    "questions": ["Что запомнилось?", "Что мешало?", "Что стоит улучшить?"],
    "codebook": ["Практика", "Расписание", "Темп", "Прочее"],
}


@contextmanager
def client_for(provider, *, secure=True, redis_url=""):
    password = secrets.token_urlsafe(24) if secure else ""
    settings = Settings(
        _env_file=None,
        admin_password=password,
        identity_database_url="sqlite://",
        app_env="test",
        llm_provider="fake",
        redis_url=redis_url,
    )
    app = create_app(database_url="sqlite://", llm_provider=provider, settings=settings)
    with TestClient(app) as client:
        if secure:
            assert client.post(
                "/api/auth/login", json={"username": "admin", "password": password}
            ).is_success
        assert client.post("/api/surveys", json=DATA).status_code == 201
        if secure:
            assert client.post(URL + "/publish").is_success
        yield client


def seed(client, count, *, status="confirmed", crisis=False):
    with Session(client.app.state.database_engine) as db:
        for _ in range(count):
            item = InterviewSession(survey_id=1, current_question_index=3, is_crisis=crisis)
            db.add(item)
            db.flush()
            if status is not None:
                db.add(Participation(session_id=item.id, status=status, summary="Группа 5432"))
            db.add_all(
                [
                    Message(session_id=item.id, role="assistant", content="Что запомнилось?"),
                    Message(
                        session_id=item.id,
                        role="user",
                        content="Практика помогла. Нужно больше примеров. demo@example.org",
                    ),
                ]
            )
        db.commit()


class SyntheticProvider(FakeProvider):
    def __init__(self, *, other_count=5, fail_at=None):
        super().__init__()
        self.other_count = other_count
        self.fail_at = fail_at
        self.requests = []

    async def get_response(self, messages):
        self.requests.append(messages[-1]["content"])
        index = len(self.requests)
        if index == self.fail_at:
            raise LLMResponseError("Синтетический сбой")
        good = {
            "message_id": 2,
            "topic": "Практика",
            "category": "strengths",
            "sentiment": "positive",
            "description": "Практические задания полезны",
            "quote": "Практика помогла",
        }
        findings = [
            good,
            good,
            dict(good, topic="Темп", message_id=1, quote="Что запомнилось?"),
            dict(good, topic="Темп", message_id=9),
            dict(good, topic="Темп", quote="Отсутствующая фраза"),
            dict(good, quote="[EMAIL]", description="Пишите на info@example.org"),
        ]
        if index <= self.other_count:
            findings.append(
                dict(
                    good,
                    topic="Расписание" if index <= 2 else "Темп",
                    quote="Нужно больше примеров",
                    description="Редкое описание",
                )
            )
        return json.dumps({"findings": findings}, ensure_ascii=False)


@pytest.mark.parametrize("other_count", [4, 5])
def test_visibility_evidence_and_exports(other_count):
    provider = SyntheticProvider(other_count=other_count)
    with client_for(provider) as client:
        seed(client, 4)
        seed(client, 1, status="review")
        seed(client, 1, status=None)
        seed(client, 1, crisis=True)
        assert client.post(ANALYSIS).status_code == 409
        assert client.post(URL + "/close").is_success
        assert client.post(ANALYSIS).status_code == 400
        assert client.get(ANALYSIS).json()["topics"] == []
        assert client.get(URL + "/export?format=xlsx").status_code == 409
        assert not provider.requests

        seed(client, 1)
        response = client.post(ANALYSIS)
        assert response.status_code == 200, response.text
        report = response.json()
        assert report["state"] == "ready"
        assert report["completed_interviews"] == report["threshold"] == 5
        assert report["analyzed_at"] and report["codebook_version"] == 1
        assert report["llm_used"] is False
        assert len(provider.requests) == 5
        for request in provider.requests:
            payload = json.loads(request)
            assert len(payload["messages"]) == 2
            assert payload["confirmed_summary"] == "[ГРУППА]"
            assert "demo@example.org" not in request and "[EMAIL]" in request
            assert "session_id" not in request
        first = report["topics"][0]
        assert first["name"] == "Практика"
        assert first["respondent_count"] == 5
        assert first["share"] == 1.0 and first["sentiment"]["positive"] == 5
        assert first["quotes"] == ["Практика помогла"]
        assert first["strengths"] == ["Практические задания полезны"]
        assert "Редкое описание" not in response.text and "info@example.org" not in response.text
        if other_count == 4:
            assert len(report["topics"]) == 1
        else:
            assert len(report["topics"]) == 2
            other = report["topics"][1]
            assert other["name"] == "Прочее" and other["respondent_count"] == 5
            assert other["quotes"] == [] and other["strengths"] == []

        assert client.get(ANALYSIS).json() == report
        assert client.post(ANALYSIS).json() == report
        assert len(provider.requests) == 5
        pdf = client.get(URL + "/export?format=pdf")
        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF-")
        xlsx = client.get(URL + "/export?format=xlsx")
        assert xlsx.status_code == 200
        worksheet = load_workbook(BytesIO(xlsx.content)).active
        assert worksheet["A1"].value == DATA["title"] and worksheet["A1"].data_type == "s"
        assert worksheet["A7"].value == "Практика" and worksheet["C7"].value == 1.0
        text = str(list(worksheet.values))
        assert "Практика помогла" in text
        assert all(
            item not in text for item in ("Нужно больше примеров", "Редкое описание", "[EMAIL]")
        )
        assert client.post(URL + "/archive").is_success
        assert client.get(ANALYSIS).json()["state"] == "archived"
        assert client.get(URL + "/export?format=xlsx").is_success
        client.post("/api/auth/logout")
        assert client.get(ANALYSIS).status_code == 401
        assert client.get(URL + "/export?format=pdf").status_code == 401


def test_error_retry_reuses_completed_extractions():
    provider = SyntheticProvider(fail_at=3)
    with client_for(provider) as client:
        seed(client, 5)
        assert client.post(URL + "/close").is_success
        assert client.post(ANALYSIS).status_code == 502
        assert client.get(ANALYSIS).json()["state"] == "error"
        with Session(client.app.state.database_engine) as db:
            cached = [item.result for item in db.scalars(select(Participation)) if item.result]
            assert len(cached) == 2 and "info@example.org" not in str(cached)
            assert db.get(Plan, 1).report is None
        assert client.post(ANALYSIS).json()["state"] == "ready"
        assert len(provider.requests) == 6


def test_demo_preview_is_not_cached_and_does_not_close_survey():
    with client_for(FakeProvider(), secure=False) as client:
        seed(client, 1)
        response = client.post(ANALYSIS)
        assert response.status_code == 200, response.text
        assert response.json()["completed_interviews"] == 1
        seed(client, 1)
        assert client.post(ANALYSIS).json()["completed_interviews"] == 2
        with Session(client.app.state.database_engine) as db:
            plan = db.get(Plan, 1)
            assert plan.state == "published" and plan.report is None
            assert all(item.result is None for item in db.scalars(select(Participation)))


def test_queue_reservation_and_worker_without_redis_or_external_model(monkeypatch):
    captured = []
    monkeypatch.setattr("app.api.analysis.enqueue", lambda *args: captured.append(args))
    with client_for(FakeProvider([]), redis_url="redis://example.invalid") as client:
        seed(client, 5)
        assert client.post(URL + "/close").is_success
        assert client.post(ANALYSIS).json()["state"] == "analyzing"
        assert client.post(ANALYSIS).json()["state"] == "analyzing"
        assert len(captured) == 1
        _, sid, job_id, protected = captured[0]
        assert sid == 1 and protected
        engine = client.app.state.database_engine
        monkeypatch.setattr(jobs, "get_settings", lambda: client.app.state.settings)
        monkeypatch.setattr(jobs, "create_database_engine", lambda _: engine)
        monkeypatch.setattr(engine, "dispose", lambda: None)
        jobs.run_analysis_job(sid, job_id, protected)
        assert client.get(ANALYSIS).json()["state"] == "ready"
        with pytest.raises(RuntimeError, match="не завершён"):
            jobs.run_analysis_job(sid, job_id, protected)
        assert client.get(ANALYSIS).json()["state"] == "ready"


def test_empty_skipped_session_cannot_unlock_report():
    with client_for(FakeProvider()) as client:
        seed(client, 5)
        with Session(client.app.state.database_engine) as db:
            db.scalar(
                select(Message).where(Message.role == "user").order_by(Message.id)
            ).content = "Пропустить вопрос"
            db.commit()
        assert client.get("/api/surveys").json()[0]["completed"] == 4
        assert client.post(URL + "/close").is_success
        assert client.get(ANALYSIS).json()["completed_interviews"] == 4
        assert client.post(ANALYSIS).status_code == 400


@pytest.mark.parametrize("failure", ["audit", "enqueue"])
def test_failed_dispatch_is_retryable(monkeypatch, failure):
    def unavailable(*args):
        raise RuntimeError("Синтетический сбой")

    with client_for(FakeProvider(), redis_url="redis://example.invalid") as client:
        seed(client, 5)
        assert client.post(URL + "/close").is_success
        monkeypatch.setattr("app.api.analysis.enqueue", lambda *args: None)
        with monkeypatch.context() as patch:
            patch.setattr("app.api.analysis." + failure, unavailable)
            assert client.post(ANALYSIS).status_code == 503
        assert client.get(ANALYSIS).json()["state"] == "closed"
        assert client.post(ANALYSIS).json()["state"] == "analyzing"
        monkeypatch.setattr("app.api.analysis.job_lost", lambda *_: True)
        assert client.get(ANALYSIS).json()["state"] == "error"
        assert client.post(ANALYSIS).json()["state"] == "analyzing"

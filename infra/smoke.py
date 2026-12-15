"""Проверка из контейнера API в изолированном тестовом проекте Compose."""

import os
import secrets
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

if os.getenv("APP_ENV") != "test" or os.getenv("LLM_PROVIDER") != "fake":
    raise SystemExit("Нужны APP_ENV=test и LLM_PROVIDER=fake на тестовом стенде")

with httpx.Client(base_url="http://web/api", timeout=20) as client:

    def send(path, body=None, headers=None):
        response = client.post(path, json=body, headers=headers or {})
        response.raise_for_status()
        return response.json()

    config = client.get("/config").json()
    assert config["provider"] == "fake" and config["auth_required"]
    send(
        "/auth/login",
        {
            "username": os.getenv("ADMIN_USERNAME", "admin"),
            "password": os.environ["ADMIN_PASSWORD"],
        },
    )
    survey = send(
        "/surveys",
        {
            "title": "Синтетическая проверка",
            "goal": "Обсудить семинары",
            "questions": [
                "Что запомнилось?",
                "Что стоит улучшить?",
                "Что понравилось?",
            ],
            "codebook": ["Практические занятия"],
            "max_clarifications": 0,
        },
    )
    base = "/surveys/" + str(survey["id"])
    send(base + "/publish")
    invites = send(base + "/invitations", {"count": 5})
    for invite in invites:
        headers = {"X-Interview-Key": secrets.token_urlsafe(32)}
        session = send(
            base + "/sessions", {"token": invite["token"], "consent": True}, headers
        )
        chat = "/sessions/" + str(session["session_id"])
        answers = [
            "Запомнилась практика в парах.",
            "Добавить задачи на дом.",
            "Помогли примеры.",
        ]
        for i, contents in enumerate(answers):
            body = {
                "client_message_id": secrets.token_hex(16),
                "version": i,
                "content": contents,
            }
            assert send(chat + "/messages", body, headers) == send(
                chat + "/messages", body, headers
            )
        recap = send(chat + "/finish", None, headers)
        send(chat + "/confirm", recap, headers)

    send(base + "/close")
    with ThreadPoolExecutor(max_workers=2) as pool:
        states = list(pool.map(lambda _: send(base + "/analysis")["state"], range(2)))
        assert all(state in {"analyzing", "ready"} for state in states)
    for _ in range(45):
        report = client.get(base + "/analysis").json()
        if report["state"] != "analyzing":
            break
        time.sleep(1)
    assert report["state"] == "ready" and report["completed_interviews"] == 5
    assert report["topics"][0]["respondent_count"] == 5
    for fmt, signature in [("pdf", b"%PDF"), ("xlsx", b"PK")]:
        result = client.get(base + "/export?format=" + fmt)
        assert result.is_success and result.content.startswith(signature)
    events = client.get("/admin/stats").json()["events"]
    assert (
        sum(
            e["action"] == "analysis_started" and e["survey_id"] == survey["id"]
            for e in events
        )
        == 1
    )
    print("Проверены пять интервью, повторы, одна задача анализа, PDF и XLSX.")

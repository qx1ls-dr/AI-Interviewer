"""Проверки на синтетических наблюдениях без ключей, сети и постоянных БД."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from gigachat.exceptions import ResponseError
from sqlalchemy.orm import Session

from app.database import create_database_engine, create_tables
from app.discovery import (
    EmbeddingsProvider,
    EmbeddingsUnavailableError,
    Label,
    clusters,
    observations,
    proposals,
    review,
)
from app.llm.gigachat import GigaChatResponseError
from app.models import InterviewSession, Survey
from app.records import Participation, Plan


def fixture_plan():
    return Plan(
        survey_id=1,
        state="ready",
        report={"llm_used": True, "threshold": 5},
        threshold=5,
        codebook=["Материалы курса"],
    )


def test_only_verified_other_confirmed_and_non_crisis():
    engine = create_database_engine("sqlite://")
    create_tables(engine)
    with Session(engine) as db:
        db.add(fixture_plan())
        db.add(Survey(id=1, title="Демо", goal="Тест"))
        sample = dict(
            message_id=1,
            category="mention",
            topic="Прочее",
            sentiment="neutral",
            quote="Пример синтетики",
            description="Места для отдыха",
        )
        for sid in range(1, 6):
            db.add(InterviewSession(id=sid, survey_id=2 if sid == 3 else 1, is_crisis=sid == 2))
            db.add(
                Participation(
                    session_id=sid,
                    status="active" if sid == 4 else "confirmed",
                    result={
                        "key": "a" * 64 if sid != 5 else "",
                        "findings": [
                            sample,
                            sample,
                            dict(sample, topic="Учёба", description="Другая тема"),
                            dict(sample, description="Группа 1234"),
                            dict(sample, description=""),
                            dict(sample, description=sample["quote"]),
                        ],
                    },
                )
            )
        db.commit()
        support, _, plan = observations(db, 1)
        assert support == {"Места для отдыха": {1}}
        plan.state = "analyzing"
        with pytest.raises(ValueError):
            observations(db, 1)


def test_k_per_cluster_and_per_word():
    support = {
        "Места для отдыха рядом": {1, 2, 3, 4},
        "Места для отдыха далеко": {4, 5},
        "Буфеты часто закрыты": {6, 7, 8, 9},
    }
    chat = AsyncMock()
    chat.get_json_response.return_value = Label(name="Доступность зон отдыха")
    plan = fixture_plan()
    result = asyncio.run(proposals(support, set(), plan, [0, 0, 1], chat))
    assert result == [{"name": "Доступность зон отдыха", "respondents": 5}]
    chat.get_json_response.assert_awaited_once()
    messages, _ = chat.get_json_response.call_args.args
    assert json.loads(messages[1]["content"])["words"] == ["места", "отдыха"]
    plan.threshold = 6
    assert asyncio.run(proposals(support, set(), plan, [0, 0, 1], chat)) == []
    chat.get_json_response.assert_awaited_once()


@pytest.mark.parametrize("name", ["Материалы курса", "Слова из цитаты", "Места для отдыха", None])
def test_prevent_duplicate_or_verbatim_label(name):
    chat = AsyncMock()
    chat.get_json_response.return_value = Label(name=name)
    support = {"Места для отдыха": {1, 2, 3, 4, 5}}
    assert not asyncio.run(
        proposals(support, {"слова из цитаты респондента"}, fixture_plan(), [0], chat)
    )


def test_review_only_explicit_yes(monkeypatch):
    answers = iter(["нет", "", "да"])
    monkeypatch.setattr("builtins.input", lambda: next(answers))
    items = [{"name": title, "respondents": 5} for title in ("А", "Б", "В")]
    assert review(items) == [items[-1]]


def test_embeddings_order_usage_and_dimensions():
    cfg = SimpleNamespace(
        gigachat_credentials=SimpleNamespace(get_secret_value=lambda: "synthetic"),
        gigachat_ca_bundle_file=None,
        redis_url="",
    )
    client = EmbeddingsProvider(cfg, "Embeddings", 2)
    client._client = AsyncMock()
    client._client.aembeddings.return_value = SimpleNamespace(
        model="Embeddings",
        data=[
            SimpleNamespace(index=i, embedding=v, usage=SimpleNamespace(prompt_tokens=3))
            for i, v in [(1, [1, 0]), (0, [0, 1])]
        ],
    )
    batch = ["Свободные столы", "Учебные материалы"]
    assert asyncio.run(client.embed(batch)) == [[0, 1], [1, 0]]
    assert client.tokens == 6
    client.dimensions = 3
    with pytest.raises(GigaChatResponseError):
        asyncio.run(client.embed(batch))
    with pytest.raises(ValueError):
        asyncio.run(client.embed(["группа 1234"]))
    assert client._client.aembeddings.await_count == 2
    client._client.aembeddings.side_effect = ResponseError(
        "https://api.giga.chat/v1/embeddings", 402, b"private-body", None
    )
    with pytest.raises(EmbeddingsUnavailableError, match="HTTP 402") as error:
        asyncio.run(client.embed(batch))
    assert "private-body" not in str(error.value)
    assert client._client.aembeddings.await_count == 3


def test_clustering_with_optional_dependency():
    pytest.importorskip("sklearn")
    a, b, c = clusters([[0, 0.1, 0.7], [0.1, 0, 0.65], [0.7, 0.65, 0]])
    assert a == b != c
    assert clusters([[0]]) == [0]

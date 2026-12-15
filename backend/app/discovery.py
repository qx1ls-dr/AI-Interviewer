"""Поиск тем вне кодбука в готовом отчёте. Доступ только администратору БД."""

import argparse
import asyncio
import json
import logging
import math
import re
import sys
from collections import defaultdict
from importlib import import_module
from pathlib import Path

from gigachat import GigaChat
from gigachat.exceptions import ResponseError
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.analysis.summary import OTHER, Extraction, _safe
from app.config import get_settings
from app.database import create_database_engine
from app.llm.gigachat import GigaChatProvider, survey_context
from app.llm.queue import background_calls
from app.models import InterviewSession
from app.privacy.anonymize import configure_privacy, privacy_scope
from app.records import Participation, Plan

PROMPT = Path(__file__).parent / "llm/prompts/discovery.md"
MAX_TEXTS = 1000


class Label(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(max_length=60, pattern=r"^[а-яёА-ЯЁ]+( [а-яёА-ЯЁ]+){1,5}$")


class EmbeddingsUnavailableError(RuntimeError):
    """Отдельная диагностика отказа Embeddings без вывода заголовков SDK."""


class EmbeddingsProvider(GigaChatProvider):
    """Используем тот же слот, бюджет, таймаут и журнал Usage, что и для чата."""

    def __init__(self, settings, model: str, dimensions: int):
        super().__init__(settings)
        self.model = model
        self.dimensions = dimensions
        self.tokens = 0

    async def _request(self, messages):
        if self._client is None:
            self._client = GigaChat(
                credentials=self._credentials,
                scope=self._settings.gigachat_scope,
                base_url=self._settings.gigachat_base_url,
                auth_url=self._settings.gigachat_auth_url,
                verify_ssl_certs=True,
                ca_bundle_file=self._cert,
                max_retries=0,
                timeout=18,
            )
        try:
            response = await self._client.aembeddings([m["content"] for m in messages], self.model)
        except ResponseError as error:
            if error.status_code == 402:
                raise EmbeddingsUnavailableError(
                    "GigaChat Embeddings вернул HTTP 402. Проверьте доступ к модели "
                    "и остаток токенов для векторизации в кабинете проекта."
                ) from None
            raise
        items = sorted(response.data, key=lambda x: x.index)
        self._usage = (sum(x.usage.prompt_tokens for x in items), 0)
        self.tokens += self._usage[0]
        if response.model and response.model != self.model:
            raise ValueError
        if [x.index for x in items] != list(range(len(messages))):
            raise ValueError
        for item in items:
            if len(item.embedding) != self.dimensions or not any(item.embedding):
                raise ValueError
        return json.dumps([x.embedding for x in items], allow_nan=False)

    async def embed(self, descriptions):
        vectors = []
        for start in range(0, len(descriptions), 10):
            batch = descriptions[start : start + 10]
            if not all(_safe(d) for d in batch):
                raise ValueError
            response = await self.get_response([{"role": "user", "content": d} for d in batch])
            vectors.extend(json.loads(response))
        return vectors


def observations(db, survey_id):
    plan = db.get(Plan, survey_id)
    if not plan or plan.state != "ready" or not (plan.report or {}).get("llm_used"):
        raise ValueError
    query = (
        select(Participation.session_id, Participation.result)
        .join(InterviewSession, InterviewSession.id == Participation.session_id)
        .where(
            InterviewSession.survey_id == survey_id,
            InterviewSession.is_crisis.is_(False),
            Participation.status == "confirmed",
        )
        .order_by(Participation.session_id)
    )
    support = defaultdict(set)
    quotes = set()
    for sid, cached in db.execute(query):
        if not isinstance(cached, dict) or not re.fullmatch("[a-f0-9]{64}", str(cached.get("key"))):
            continue
        try:
            extracted = Extraction.model_validate({"findings": cached.get("findings")})
        except ValidationError:
            continue
        for item in extracted.findings:
            quotes.add(" ".join(item.quote.casefold().split()))
            description = " ".join(item.description.split())
            if item.topic == OTHER and _safe(description):
                support[description].add(sid)
    for description in list(support):
        if description.casefold() in quotes:
            del support[description]
    if len(support) > MAX_TEXTS:
        raise ValueError
    return support, quotes, plan


def distances(engine, vectors):
    """Временная таблица pgvector содержит только индексы и векторы."""
    import numpy as np

    matrix = np.zeros((len(vectors), len(vectors)))
    with engine.begin() as conn:
        dim = len(vectors[0])
        conn.execute(
            text(
                f"CREATE TEMP TABLE discovery_vectors "
                f"(i integer PRIMARY KEY, v vector({dim})) ON COMMIT DROP"
            )
        )
        conn.execute(
            text("INSERT INTO pg_temp.discovery_vectors VALUES (:i, CAST(:v AS vector))"),
            [{"i": i, "v": json.dumps(v, allow_nan=False)} for i, v in enumerate(vectors)],
        )
        pairs = text(
            "SELECT a.i, b.i, a.v <=> b.v FROM pg_temp.discovery_vectors a "
            "JOIN pg_temp.discovery_vectors b ON a.i < b.i"
        )
        for i, j, distance in conn.execute(pairs):
            if not math.isfinite(distance):
                raise ValueError
            matrix[i, j] = matrix[j, i] = max(0, distance)
    return matrix


def clusters(matrix):
    from sklearn.cluster import AgglomerativeClustering

    if len(matrix) == 1:
        return [0]
    return AgglomerativeClustering(
        n_clusters=None, distance_threshold=0.25, metric="precomputed", linkage="complete"
    ).fit_predict(matrix)


async def proposals(support, quotes, plan, labels, provider):
    groups = defaultdict(list)
    for description, label in zip(support, labels, strict=True):
        groups[label].append(description)
    seen = {name.casefold() for name in [*plan.codebook, OTHER]}
    results = []
    k = max(5, plan.threshold, plan.report.get("threshold", 5))
    for group in groups.values():
        members = set().union(*(support[d] for d in group))
        if len(members) < k:
            continue
        # Название строится лишь по словам, подтверждённым k разными сессиями.
        words = defaultdict(set)
        for description in group:
            for word in re.findall(r"[а-яё]{4,}", description.casefold()):
                words[word].update(support[description])
        common = sorted(w for w, ids in words.items() if len(ids) >= k and _safe(w))
        if len(common) < 2:
            continue
        payload = {"words": common[:50], "response_schema": Label.model_json_schema()}
        label = await provider.get_json_response(
            [
                {"role": "system", "content": PROMPT.read_text(encoding="utf-8")},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
            Label,
        )
        name = label.name
        if not name or not _safe(name) or name.casefold() in seen:
            continue
        if any(name.casefold() in phrase for phrase in quotes) or any(
            name.casefold() == d.casefold() for d in support
        ):
            continue
        seen.add(name.casefold())
        results.append({"name": name, "respondents": len(members)})
    return results


def review(items):
    accepted = []
    for item in items:
        print(item["name"], "— участников:", item["respondents"], file=sys.stderr)
        print("Подтвердить тему для следующего кодбука? [да/нет]", file=sys.stderr)
        if input().strip().casefold() == "да":
            accepted.append(item)
    return accepted


@background_calls()
async def run(args):
    # Ошибка загрузки нативных библиотек не должна расходовать квоту API.
    import_module("sklearn.cluster")
    settings = get_settings()
    if settings.llm_provider != "gigachat" or not settings.analytics_database_url:
        raise ValueError
    engine = create_database_engine(settings.analytics_database_url)
    token = survey_context.set(args.survey)
    try:
        if engine.dialect.name != "postgresql" or not 1 <= args.dimensions <= 16000:
            raise ValueError
        with Session(engine) as db:
            if not db.scalar(
                text("SELECT EXISTS (SELECT FROM pg_extension WHERE extname='vector')")
            ):
                raise ValueError
            support, quotes, plan = observations(db, args.survey)
        items = []
        embedder = EmbeddingsProvider(settings, args.model, args.dimensions)
        chat = GigaChatProvider(settings)
        embedder.engine = chat.engine = engine
        try:
            k = max(5, plan.threshold, plan.report.get("threshold", 5))
            if len(set().union(*support.values())) >= k:
                vectors = await embedder.embed(list(support))
                labels = clusters(distances(engine, vectors))
                items = await proposals(support, quotes, plan, labels, chat)
        finally:
            await embedder.aclose()
            await chat.aclose()
        return {
            "survey_id": args.survey,
            "embedding_model": args.model,
            "dimensions": args.dimensions,
            "embedding_tokens": embedder.tokens,
            "generation_model": settings.gigachat_model,
            "codebook_version": plan.report["codebook_version"],
            "discovery_prompt_version": 1,
            "confirmed" if args.review else "proposed": review(items) if args.review else items,
        }
    finally:
        survey_context.reset(token)
        engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--survey", type=int, required=True, help="Номер опроса")
    parser.add_argument("--model", default="Embeddings", help="Модель векторизации GigaChat")
    parser.add_argument("--dimensions", type=int, required=True, help="Размерность модели")
    parser.add_argument("--review", action="store_true", help="Запросить решение организатора")
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    try:
        with privacy_scope(configure_privacy(get_settings())):
            print(json.dumps(asyncio.run(run(args)), ensure_ascii=False, indent=2))
    except EmbeddingsUnavailableError as error:
        raise SystemExit(str(error)) from None
    except Exception:
        raise SystemExit(
            "Поиск прерван. Проверьте готовность отчёта, настройки GigaChat, "
            "размерность, зависимости и доступ к PostgreSQL с pgvector."
        ) from None


if __name__ == "__main__":
    main()

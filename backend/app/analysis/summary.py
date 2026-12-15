"""Классификация по одному диалогу, проверка источников и сводка для организатора."""

import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.llm.fake import FakeProvider
from app.llm.provider import ChatMessage, LLMProvider
from app.llm.queue import background_calls
from app.models import InterviewSession, Message, Survey
from app.privacy.anonymize import anonymize_text
from app.records import Participation, Plan, now

SUMMARY_PROMPT = Path(__file__).parents[1] / "llm" / "prompts" / "summary.md"
OTHER = "Прочее"
SENTIMENTS = ("positive", "neutral", "negative", "mixed")
RISK = re.compile(
    r"[\[\]@\d№]|меня зовут|мо[ияё] (?:фамилия|имя)|единственн\w* (?:в|на|из)\b|"
    r"\b(?:старост\w*|общежити\w*|студбилет\w*|паспорт\w*)\b",
    re.IGNORECASE,
)


class QuoteCandidate(BaseModel):
    session_id: int
    text: str = Field(min_length=1)


class TopicDraft(BaseModel):
    """Формат демонстрационных опросов версии 0.1 без кодбука."""

    name: str = Field(min_length=1)
    respondent_session_ids: list[int] = Field(min_length=1)
    strengths: list[str] = Field(default_factory=list)
    problems: list[str] = Field(default_factory=list)
    suggestions: list[str] = Field(default_factory=list)
    quotes: list[QuoteCandidate] = Field(default_factory=list, max_length=3)


class SummaryDraft(BaseModel):
    topics: list[TopicDraft] = Field(default_factory=list)


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    message_id: int = Field(ge=1)
    topic: str = Field(min_length=1, max_length=100)
    category: Literal["strengths", "problems", "suggestions", "mention"]
    sentiment: Literal["positive", "neutral", "negative", "mixed"]
    description: str = Field(max_length=180)
    quote: str = Field(min_length=1, max_length=250)


class Extraction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    findings: list[Finding] = Field(max_length=60)


class TopicSummary(BaseModel):
    name: str
    respondent_count: int
    share: float
    sentiment: dict[str, int]
    strengths: list[str] = Field(default_factory=list)
    problems: list[str] = Field(default_factory=list)
    suggestions: list[str] = Field(default_factory=list)
    quotes: list[str] = Field(default_factory=list)


class SurveySummary(BaseModel):
    survey_id: int
    title: str
    state: str = "ready"
    completed_interviews: int
    threshold: int = 1
    analyzed_at: datetime | None = None
    codebook_version: int = 1
    prompt_version: int = 1
    model_version: str = ""
    llm_used: bool = False
    topics: list[TopicSummary] = Field(default_factory=list)


class NoCompletedInterviewsError(ValueError):
    """Нельзя публиковать результаты при недостаточном числе интервью."""


SKIP_ANSWER = "Пропустить вопрос"


def has_answer():
    """Пропуск из интерфейса сам по себе не даёт права открыть отчёт."""
    return InterviewSession.messages.any(
        (Message.role == "user") & (func.trim(Message.content).not_in(["", SKIP_ANSWER]))
    )


def eligible_sessions(database: Session, survey: Survey, protected: bool) -> list[int]:
    confirmed = Participation.status == "confirmed"
    if not protected:
        confirmed = or_(
            confirmed,
            Participation.session_id.is_(None)
            & (InterviewSession.current_question_index >= len(survey.questions)),
        )
    query = (
        select(InterviewSession.id)
        .outerjoin(Participation, Participation.session_id == InterviewSession.id)
        .where(
            InterviewSession.survey_id == survey.id,
            InterviewSession.is_crisis.is_(False),
            confirmed,
            has_answer(),
        )
        .order_by(InterviewSession.id)
    )
    return list(database.scalars(query))


def _safe(text: str) -> bool:
    return bool(text.strip()) and not RISK.search(text) and anonymize_text(text) == text


def _verify(draft: Extraction, sources: dict[int, str], codebook: list[str]) -> list[Finding]:
    result = []
    for finding in draft.findings:
        source = sources.get(finding.message_id, "")
        if not finding.quote.strip() or finding.quote not in source:
            continue
        if finding.topic not in codebook:
            finding.topic = OTHER
        # Не сохраняем идентификаторы даже в промежуточный кэш.
        finding.quote = anonymize_text(finding.quote)
        if not _safe(finding.description) or finding.description in source:
            finding.description = ""
        result.append(finding)
    return result


def _legacy_findings(draft: SummaryDraft, sid: int, sources: dict[int, str]) -> list[Finding]:
    """В старом демо учитываем только цитаты запрошенной сессии из её же ответов."""
    result = []
    for topic in draft.topics:
        if sid not in topic.respondent_session_ids:
            continue
        for quote in topic.quotes:
            if quote.session_id != sid or len(quote.text) > 250:
                continue
            for index, content in sources.items():
                if quote.text in content:
                    result.append(
                        Finding(
                            message_id=index,
                            topic=anonymize_text(topic.name)[:100],
                            category="mention",
                            sentiment="neutral",
                            description="",
                            quote=quote.text,
                        )
                    )
                    break
    return result


async def _extract(
    database: Session,
    provider: LLMProvider,
    sid: int,
    codebook: list[str] | None,
    model: str,
    cache: bool,
) -> list[Finding]:
    participant = database.get(Participation, sid)
    messages = [
        {"role": message.role, "content": anonymize_text(message.content)}
        for message in database.scalars(
            select(Message).where(Message.session_id == sid).order_by(Message.id)
        )
        if message.role in ("assistant", "user")
        and not (message.role == "user" and message.content == SKIP_ANSWER)
    ]
    # Номера действуют только внутри запроса. Внешней модели не нужны ключи БД.
    sources = {
        index: message["content"]
        for index, message in enumerate(messages, 1)
        if message["role"] == "user"
    }
    prompt = SUMMARY_PROMPT.read_text(encoding="utf-8")
    if codebook is None:
        payload = {
            "interviews": [{"session_id": sid, "messages": messages}],
            "response_schema": SummaryDraft.model_json_schema(),
        }
    else:
        payload = {
            "messages": [dict(message, id=i) for i, message in enumerate(messages, 1)],
            "confirmed_summary": anonymize_text(participant.summary) if participant else "",
            "codebook": codebook,
            "response_schema": Extraction.model_json_schema(),
        }
    content = json.dumps(payload, ensure_ascii=False)
    key = hashlib.sha256((model + prompt + content).encode()).hexdigest()
    cached = participant.result if participant and cache else None
    if cached and cached.get("key") == key:
        return [Finding.model_validate(item) for item in cached["findings"]]
    llm_messages: list[ChatMessage] = [
        {"role": "system", "content": prompt},
        {"role": "user", "content": content},
    ]
    database.commit()  # Не держим транзакцию открытой во время запроса к модели.
    if codebook is None:
        legacy = await provider.get_json_response(llm_messages, SummaryDraft)
        findings = _legacy_findings(legacy, sid, sources)
    else:
        draft = await provider.get_json_response(llm_messages, Extraction)
        findings = _verify(draft, sources, codebook)
    if participant is not None and cache:
        participant.result = {
            "key": key,
            "findings": [item.model_dump() for item in findings],
        }
        database.commit()
    return findings


def _topic(name: str, respondents: dict[int, list[Finding]], total: int) -> TopicSummary:
    sentiments: Counter[str] = Counter()
    summary = TopicSummary(
        name=name,
        respondent_count=len(respondents),
        share=len(respondents) / total,
        sentiment={},
    )
    for findings in respondents.values():
        labels = {finding.sentiment for finding in findings}
        sentiments[next(iter(labels)) if len(labels) == 1 else "mixed"] += 1
        if name == OTHER:
            continue
        for finding in findings:
            if finding.category != "mention" and finding.description:
                field = getattr(summary, finding.category)
                if len(field) < 5 and finding.description not in field:
                    field.append(finding.description)
            if (
                len(summary.quotes) < 3
                and finding.quote not in summary.quotes
                and _safe(finding.quote)
            ):
                summary.quotes.append(finding.quote)
    summary.sentiment = {label: sentiments[label] for label in SENTIMENTS}
    return summary


@background_calls()
async def analyze_survey(
    database: Session,
    provider: LLMProvider,
    survey: Survey,
    *,
    protected: bool = False,
    model: str = "",
) -> SurveySummary:
    plan = database.get(Plan, survey.id)
    threshold = max(5, plan.threshold) if protected and plan else 1
    cache = bool(plan and plan.state == "analyzing")
    sessions = eligible_sessions(database, survey, protected)
    if len(sessions) < threshold or (protected and not plan):
        raise NoCompletedInterviewsError("Недостаточно завершённых интервью для анализа")
    codebook = [anonymize_text(name) for name in plan.codebook] if plan else None
    model = "fake" if isinstance(provider, FakeProvider) else model
    groups: dict[str, dict[int, list[Finding]]] = defaultdict(lambda: defaultdict(list))
    for sid in sessions:
        for finding in await _extract(database, provider, sid, codebook, model, cache):
            groups[finding.topic][sid].append(finding)

    # У объединённой группы собственный порог по уникальным респондентам.
    other: dict[int, list[Finding]] = defaultdict(list)
    topics = []
    for name, respondents in groups.items():
        if name == OTHER or len(respondents) < threshold:
            for sid, findings in respondents.items():
                other[sid].extend(findings)
        else:
            topics.append(_topic(name, respondents, len(sessions)))
    if len(other) >= threshold:
        topics.append(_topic(OTHER, other, len(sessions)))
    return SurveySummary(
        survey_id=survey.id,
        title=anonymize_text(survey.title),
        completed_interviews=len(sessions),
        threshold=threshold,
        analyzed_at=now(),
        model_version=model,
        llm_used=model != "fake",
        topics=topics,
    )

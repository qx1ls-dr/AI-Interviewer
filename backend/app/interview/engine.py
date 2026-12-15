"""Переходы по плану интервью и проверка предложенных моделью уточнений."""

import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.interview.rules import (
    acknowledge,
    adds_unwanted_detail,
    fallback_clarification,
    is_refusal,
    is_unclear_answer,
    question_key,
)
from app.llm.provider import ChatMessage, LLMProvider, LLMResponseError
from app.privacy.anonymize import anonymize_text

PROMPTS_DIR = Path(__file__).parents[1] / "llm" / "prompts"
THANK_YOU_MESSAGE = "Спасибо за ответы! Интервью завершено."
HISTORY_PAIRS = 3


class InterviewResponseError(RuntimeError):
    """Нет доступного текста вопроса."""


class AnswerAssessment(BaseModel):
    """Рекомендация модели. Номер вопроса и счётчик может менять только сервер."""

    model_config = ConfigDict(extra="forbid", strict=True)

    answer_type: Literal["clear", "vague", "off_topic", "refusal"]
    action: Literal["clarify", "next"]
    question: str | None = Field(max_length=400)
    covered_topics: list[str] = Field(max_length=5)
    reason_code: Literal["sufficient", "needs_detail", "useful_gap", "off_topic", "refusal"]


def _messages(prompt_name: str, payload: dict[str, object]) -> list[ChatMessage]:
    return [
        {"role": "system", "content": (PROMPTS_DIR / prompt_name).read_text(encoding="utf-8")},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


def _one_question(text: str) -> str | None:
    first, mark, _ = anonymize_text(text).partition("?")
    first = " ".join(first.split()).strip('«»" ')
    if not mark or not re.search(r"\w", first) or first.startswith(("{", "`")):
        return None
    return first + "?"


def _planned_question(question: str) -> str:
    text = anonymize_text(question).strip().rstrip(".!")
    result = _one_question(text + "?")
    if not result:
        raise InterviewResponseError("Основной вопрос не задан")
    return result


async def formulate_question(
    provider: LLMProvider,
    question: str,
    *,
    clarification: bool = False,
    goal: str = "",
) -> str:
    planned = _planned_question(question)
    messages = _messages(
        "interviewer_question.md",
        {"goal": anonymize_text(goal), "question": planned, "clarification": clarification},
    )
    response = await provider.get_response(messages)
    candidate = _one_question(response)
    if candidate and not adds_unwanted_detail(candidate, planned, goal):
        return candidate
    return fallback_clarification(0) if clarification else planned


async def _suggest_clarification(
    provider: LLMProvider,
    question: str,
    answer: str,
    goal: str,
    history: list[ChatMessage],
    clarification_count: int,
    limit: int,
) -> str | None:
    # Последняя реплика интервьюера ещё не входит в завершённые пары.
    asked = question
    if history and history[-1]["role"] == "assistant":
        asked = history[-1]["content"]
        history = history[:-1]
    recent = [
        {"role": message["role"], "content": anonymize_text(message["content"])}
        for message in history[-2 * HISTORY_PAIRS :]
        if message["role"] in ("assistant", "user")
    ]
    messages = _messages(
        "clarification.md",
        {
            "goal": anonymize_text(goal),
            "current_question": anonymize_text(question),
            "asked_question": anonymize_text(asked),
            "answer": anonymize_text(answer),
            "history": recent,
            "clarification_count": clarification_count,
            "max_clarifications": limit,
            "response_schema": AnswerAssessment.model_json_schema(),
        },
    )
    try:
        assessment = await provider.get_json_response(messages, AnswerAssessment)
    except LLMResponseError:
        return (
            fallback_clarification(0)
            if not clarification_count and is_unclear_answer(answer)
            else None
        )

    if assessment.action != "clarify" or (assessment.answer_type, assessment.reason_code) not in {
        ("vague", "needs_detail"),
        ("off_topic", "off_topic"),
        ("clear", "useful_gap"),
    }:
        return None
    candidate = _one_question(assessment.question or "")
    if not candidate or adds_unwanted_detail(candidate, question, goal):
        return None
    return candidate


async def get_next_interviewer_message(
    provider: LLMProvider,
    questions: Sequence[str],
    current_question_index: int,
    clarification_count: int,
    answer: str,
    *,
    goal: str = "",
    history: list[ChatMessage] | None = None,
    max_clarifications: int = 1,
) -> tuple[str, int, int, bool]:
    """Принимает историю до текущего ответа, возвращает реплику и новое состояние."""
    limit = min(2, max(0, max_clarifications))
    history = history or []
    asked = (
        history[-1]["content"]
        if history and history[-1]["role"] == "assistant"
        else questions[current_question_index]
    )
    acknowledgement = acknowledge(answer, asked)
    if not acknowledgement and clarification_count < limit and not is_refusal(answer):
        clarification = await _suggest_clarification(
            provider,
            questions[current_question_index],
            answer,
            goal,
            history,
            clarification_count,
            limit,
        )
        if clarification:
            # Модель не должна повторить ни заданный вопрос, ни вопрос из плана.
            blocked = {question_key(anonymize_text(question)) for question in questions}
            blocked.update(
                question_key(message["content"])
                for message in history
                if message["role"] == "assistant"
            )
            if question_key(clarification) not in blocked:
                return clarification, current_question_index, clarification_count + 1, False

    next_index = current_question_index + 1
    if next_index >= len(questions):
        return (acknowledgement + " " + THANK_YOU_MESSAGE).strip(), next_index, 0, True
    next_question = _planned_question(questions[next_index])
    return (acknowledgement + " " + next_question).strip(), next_index, 0, False

"""Детерминированный провайдер для тестирования и локального демо."""

import json
from collections import deque
from collections.abc import Sequence

from app.interview.rules import fallback_clarification, is_unclear_answer
from app.llm.provider import ChatMessage, LLMProvider


def _demo_assessment(answer: str, clarification_count: int) -> dict:
    clarify = is_unclear_answer(answer)
    return {
        "answer_type": "vague" if clarify else "clear",
        "action": "clarify" if clarify else "next",
        "question": fallback_clarification(clarification_count) if clarify else None,
        "covered_topics": [],
        "reason_code": "needs_detail" if clarify else "sufficient",
    }


def _demo_summary(interviews: list[dict]) -> dict:
    """Примеры из переданных реплик без вымышленных цитат или идентификаторов."""
    ids = []
    quotes = []
    strengths, problems, suggestions = [], [], []
    for interview in interviews:
        answers = [
            message["content"].strip()
            for message in interview["messages"]
            if message["role"] == "user" and message["content"].strip()
        ]
        if not answers:
            continue
        session_id = interview["session_id"]
        ids.append(session_id)
        if len(quotes) < 3:
            quotes.append({"session_id": session_id, "text": answers[0][:200]})
        for answer in answers:
            text = answer.lower()
            if "мало" in text or "не хватает" in text:
                problems.append(answer)
            elif "хотелось" in text or "добав" in text or "бы " in text:
                suggestions.append(answer)
            elif "помога" in text or "понравил" in text:
                strengths.append(answer)
    if not ids:
        return {"topics": []}
    topic = {
        "name": "Обратная связь (демо)",
        "respondent_session_ids": ids,
        "strengths": strengths[:3],
        "problems": problems[:3],
        "suggestions": suggestions[:3],
        "quotes": quotes,
    }
    return {"topics": [topic]}


def _demo_findings(messages: list[dict], codebook: list[str]) -> dict:
    findings = []
    for message in messages:
        if message["role"] != "user":
            continue
        quote = message["content"].strip()[:200]
        if not quote:
            continue
        text = quote.casefold()
        topic = next(
            (
                name
                for name in codebook
                if any(word[:5] in text for word in name.lower().split() if len(word) >= 5)
            ),
            "Прочее",
        )
        if "Практические занятия" in codebook and any(
            fragment in text for fragment in ("задач", "пример", "упражнен", "практик")
        ):
            topic = "Практические занятия"
        category, sentiment, description = "mention", "neutral", ""
        if "не хватает" in text or "мало" in text:
            category, sentiment, description = "problems", "negative", "Отмечена нехватка ресурсов"
        elif "добав" in text or "хотелось" in text or "бы " in text:
            category, description = "suggestions", "Есть предложение по улучшению"
        elif "помога" in text or "понравил" in text:
            category, sentiment, description = "strengths", "positive", "Отмечена польза занятий"
        findings.append(
            {
                "message_id": message["id"],
                "topic": topic,
                "category": category,
                "sentiment": sentiment,
                "description": description,
                "quote": quote,
            }
        )
    return {"findings": findings}


class FakeProvider(LLMProvider):
    def __init__(self, responses: Sequence[str] | None = None) -> None:
        self._responses = deque(responses) if responses is not None else None

    async def get_response(self, messages: Sequence[ChatMessage]) -> str:
        # Явная очередь всегда имеет приоритет, в том числе для проверки ошибок JSON.
        if self._responses is not None:
            if not self._responses:
                raise RuntimeError("У FakeProvider закончились заготовленные ответы")
            return self._responses.popleft()

        if messages and messages[-1]["role"] == "user":
            try:
                payload = json.loads(messages[-1]["content"])
            except json.JSONDecodeError:
                payload = None
            if isinstance(payload, dict):
                if "interviews" in payload and "response_schema" in payload:
                    return json.dumps(_demo_summary(payload["interviews"]), ensure_ascii=False)
                if "messages" in payload and "codebook" in payload:
                    result = _demo_findings(payload["messages"], payload["codebook"])
                    return json.dumps(result, ensure_ascii=False)
                if "answer" in payload and "current_question" in payload:
                    result = _demo_assessment(payload["answer"], payload["clarification_count"])
                    return json.dumps(result, ensure_ascii=False)
                if "question" in payload and not payload.get("clarification"):
                    return payload["question"]
        return fallback_clarification(0)

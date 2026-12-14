"""Локальные правила отказа и запасной сценарий без ответа модели."""

import re

VAGUE_ANSWERS = {
    "не знаю",
    "не уверен",
    "не уверена",
    "нормально",
    "всё нормально",
    "все нормально",
    "хорошо",
    "плохо",
    "без изменений",
}
MIN_ANSWER_WORDS = 4
REFUSAL = re.compile(
    r"\b(?:"
    r"(?:не (?:хочу|буду|готов[аы]?|желаю|могу)|предпочитаю не|отказываюсь) "
    r"(?:(?:на (?:этот )?вопрос|об этом|это|сейчас) )?"
    r"(?:отвечать|ответить|обсуждать|говорить|рассказывать|уточнять|делиться)|"
    r"без комментариев|пропуст(?:им|ите) (?:этот )?вопрос|пропускаю вопрос"
    r")\b"
)
SKIP = re.compile(
    r"(?:я |можно |давайте |пожалуйста,? )?"
    r"(?:пропуск|пропуст(?:ить|им|ите)|пропускаю|следующий вопрос|дальше|"
    r"не хочу|не буду|не скажу|отказываюсь|без ответа)"
    r"(?: (?:этот )?вопрос)?(?:,? пожалуйста)?"
)


def is_refusal(answer: str) -> bool:
    normalized = " ".join(answer.lower().split()).strip(" .!?")
    return bool(REFUSAL.search(normalized) or SKIP.fullmatch(normalized))


def is_unclear_answer(answer: str) -> bool:
    normalized = answer.strip().lower().rstrip(".!?")
    return normalized in VAGUE_ANSWERS or len(answer.split()) < MIN_ANSWER_WORDS


def fallback_clarification(clarification_count: int) -> str:
    if clarification_count:
        return "Какой конкретный пример вы можете привести?"
    return "Что именно вы имеете в виду?"
